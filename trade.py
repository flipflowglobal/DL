#!/usr/bin/env python3
# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
AUREON Trading Bot — main entry point
──────────────────────────────────────
Modes
  --paper   Simulated trading (default) — no real transactions sent
  --live    Live mainnet trading — real ETH spent
  --flash   Live flash loan arbitrage via NexusFlashReceiver (requires deployment)

Quick start:
  python setup_wallet.py       # one-time wallet setup
  python trade.py              # paper-trade (safe, no real funds)
  python trade.py --live       # live mainnet trading (SwapExecutor)
  python trade.py --flash      # live flash loan arbitrage (NexusFlashReceiver)
"""

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone

# ── uvloop: faster event loop for any async calls invoked from trade.py ───────
try:
    import uvloop
    asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
except ImportError:
    pass  # uvloop not available — fallback to asyncio

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("aureon.trade")

from config import cfg

TRADE_INTERVAL  = int(os.getenv("SCAN_INTERVAL", "30"))   # seconds between cycles
MIN_PROFIT_USD  = cfg.MIN_PROFIT_USD
GAS_BUDGET_USD  = cfg.GAS_BUDGET_USD
TRADE_SIZE_ETH  = cfg.TRADE_SIZE_ETH
FLASH_LOAN_AMOUNT_ETH  = cfg.FLASH_LOAN_AMOUNT_ETH
DRY_RUN         = os.getenv("DRY_RUN", "true").lower() in ("1", "true", "yes")

# ── imports ───────────────────────────────────────────────────────────────────

from engine.market_data            import MarketData
from engine.portfolio              import Portfolio
from engine.risk_manager           import RiskManager
from engine.strategies.mean_reversion import MeanReversionStrategy
from engine.arbitrage.arbitrage_scanner import ArbitrageScanner
from engine.dex.liquidity_monitor  import LiquidityMonitor
from engine.execution.executor     import Executor


# ── helpers ───────────────────────────────────────────────────────────────────

# ── ANSI colour helpers (matches flashloan_terminal.py / termux-run.sh) ──────

_BOLD    = "\033[1m"
_GREEN   = "\033[92m"
_RED     = "\033[91m"
_YELLOW  = "\033[93m"
_DIM     = "\033[2m"
_RESET   = "\033[0m"


def _c(text: str, colour: str) -> str:
    return f"{colour}{text}{_RESET}"


def _load_wallet_address() -> str:
    vault = os.path.join(os.path.dirname(__file__), "vault", "wallet.json")
    if os.path.exists(vault):
        with open(vault) as f:
            return json.load(f)["address"]
    return os.getenv("WALLET_ADDRESS", "NOT CONFIGURED")


def _banner(live: bool, flash: bool = False) -> None:
    if flash:
        mode = "FLASH LOAN ARB"
    elif live:
        mode = "LIVE MAINNET"
    else:
        mode = "PAPER TRADING"
    print()
    print(_c("  ╔══════════════════════════════════════════════════════════════╗", _RED))
    print(_c(f"  ║   D.L Platform Trading Bot  —  {mode:<30}║", _RED))
    print(_c("  ╚══════════════════════════════════════════════════════════════╝", _RED))
    print()
    print(f"  {_c('Wallet', _BOLD)}   : {_load_wallet_address()}")
    print(f"  {_c('Interval', _BOLD)} : {TRADE_INTERVAL}s  |  Trade size: {TRADE_SIZE_ETH} ETH")
    print(f"  {_c('Min P&L', _BOLD)}  : ${MIN_PROFIT_USD}  |  Gas budget: ${GAS_BUDGET_USD}")
    if flash:
        print(f"  {_c('Borrow', _BOLD)}   : {FLASH_LOAN_AMOUNT_ETH} ETH")
    print(f"  {_c('DRY_RUN', _BOLD)}  : {_c('ON — no transactions broadcast', _GREEN) if DRY_RUN else _c('OFF — LIVE MODE', _RED)}")
    print()
    if live or flash:
        print(_c("  *** LIVE MODE — real funds will be used ***", _YELLOW))
        confirm = input("  Type YES to confirm: ").strip()
        if confirm != "YES":
            print("  Aborted.")
            sys.exit(0)
    print()


# ── cycle helpers (pure / injectable — unit-tested offline) ─────────────────

# Gas used by a two-swap round trip (two Uniswap/Sushi swaps ≈ 2 × 150k).
ARB_GAS_UNITS = int(os.getenv("ARB_GAS_UNITS", "300000"))
# Assumed all-in cost of a paper fill vs. the CoinGecko mid price (pool fee +
# slippage).  Paper fills at the bare mid would overstate paper P&L.
PAPER_FEE = float(os.getenv("PAPER_FEE", "0.003"))
# Slippage tolerance for live swaps (amountOutMinimum = expected × (1 − x)).
LIVE_SLIPPAGE = float(os.getenv("LIVE_SLIPPAGE", "0.005"))
# Venues the flash executor (nexus_arb.flash_loan_executor) can actually
# route: it only builds Uniswap V3 steps.  A cycle that needs any other venue
# would be executed on the wrong pool and revert, burning gas.
FLASH_ROUTABLE_VENUES = frozenset({"uniswap_v3"})
# Aave V3 flash-loan premium (bps of the borrowed amount).  The receiver
# contract measures profit after repaying amount + premium, so the off-chain
# estimate and the on-chain floor must both net it out.
FLASH_PREMIUM_BPS = float(os.getenv("FLASH_PREMIUM_BPS", "5"))


def gas_cost_usd(gas_price_wei: int, gas_units: int, eth_price: float) -> float:
    """USD cost of ``gas_units`` at ``gas_price_wei``."""
    return int(gas_price_wei) * int(gas_units) / 1e18 * float(eth_price)


def arb_gross_profit_usd(opp: dict, size_eth: float) -> float:
    """
    Fee-inclusive (pre-gas) USD profit of a scanner opportunity quoted for
    ``size_eth``: est_profit_pct is weth_back / weth_in − 1 from on-chain
    quotes, valued at the on-chain buy-back price.
    """
    return float(opp["est_profit_pct"]) / 100.0 * float(size_eth) * float(opp["buy_price"])


def execute_paper_arb(sim_executor, portfolio, opp: dict, size_eth: float, gas_usd: float) -> bool:
    """
    Paper round trip at the quoted on-chain prices: buy ``size_eth`` at the
    venue's buy-back price (gas folded into the effective price), then sell it
    at the other venue's sell price.  Returns False (and leaves the portfolio
    unchanged) if the paper USD balance cannot fund the buy leg.
    """
    buy_px = float(opp["buy_price"]) + gas_usd / size_eth
    if not sim_executor.execute_buy(portfolio, buy_px, size_eth):
        return False
    if not sim_executor.execute_sell(portfolio, float(opp["sell_price"]), size_eth):
        # Unreachable in practice (the ETH was just bought) — but never leave
        # a half-recorded round trip silently.
        logger.error("paper arb sell leg failed after buy leg filled")
        return False
    return True


def flash_route_supported(opp: dict) -> bool:
    """True if every venue of the opportunity can be routed by the flash executor."""
    return opp.get("buy_on") in FLASH_ROUTABLE_VENUES and opp.get("sell_on") in FLASH_ROUTABLE_VENUES


def flash_min_profit_wei(profit_ratio: float, borrow_eth: float, gas_cost_wei: int,
                         premium_bps: float = 0.0) -> int:
    """
    On-chain profit floor (WETH wei) for NexusFlashReceiver.initiate().

    At least half the off-chain gross estimate (so an edge eroded by MEV
    between detection and inclusion reverts instead of filling for ~0), and
    never below the gas the transaction costs (a fill that does not cover its
    own gas is a net loss).
    """
    borrow_wei = int(round(float(borrow_eth) * 10 ** 18))
    # The contract's profit is measured after repaying amount + premium.
    gross_wei = int((float(profit_ratio) - 1.0 - float(premium_bps) / 1e4) * borrow_wei)
    return max(gross_wei // 2, int(gas_cost_wei), 0)


def paper_signal_trade(sim_executor, portfolio, signal_val: str, eth_price: float, size_eth: float) -> bool:
    """Paper BUY/SELL at the live price adjusted by PAPER_FEE.  True if filled."""
    if signal_val == "BUY":
        return sim_executor.execute_buy(portfolio, eth_price * (1 + PAPER_FEE), size_eth)
    if signal_val == "SELL":
        return sim_executor.execute_sell(portfolio, eth_price * (1 - PAPER_FEE), size_eth)
    return False


def live_signal_trade(executor, signal_val: str, eth_price: float, size_eth: float,
                      dry_run: bool, gas_budget_usd: float):
    """
    Execute a live mean-reversion trade with the SwapExecutor.

    BUY  ETH = swap USDC → ETH;  SELL ETH = swap ETH → USDC.  Balances are
    read on-chain (the paper Portfolio balances say nothing about the wallet).

    Returns (status, tx_hash):
      ("sent", hash)       — confirmed on-chain swap
      ("dry_run", None)    — DRY_RUN: nothing was broadcast
      ("skipped", reason)  — gas over budget / insufficient balance / HOLD
    Raises on RPC / quote / gas-oracle failure (caller reports and holds).
    """
    from engine.execution.swap_executor import is_dry_run_hash

    if signal_val not in ("BUY", "SELL"):
        return ("skipped", "no signal")
    gas_cost = executor.estimate_gas_usd()
    if gas_cost > gas_budget_usd:
        return ("skipped", f"gas ${gas_cost:.2f} > budget ${gas_budget_usd:.2f}")

    notional_usdc = eth_price * size_eth
    if signal_val == "BUY":
        usdc_bal = executor.get_usdc_balance()
        if usdc_bal < notional_usdc:
            return ("skipped", f"USDC balance {usdc_bal:.2f} < {notional_usdc:.2f}")
        tx = executor.swap_usdc_to_eth(
            amount_usdc=notional_usdc,
            slippage=LIVE_SLIPPAGE,
            expected_eth=size_eth,
            dry_run=dry_run,
        )
    else:
        eth_bal = executor.get_eth_balance()
        # keep enough ETH for this swap's gas on top of the amount sold
        gas_reserve_eth = gas_cost / eth_price if eth_price > 0 else 0.0
        if eth_bal < size_eth + gas_reserve_eth:
            return ("skipped", f"ETH balance {eth_bal:.6f} < {size_eth + gas_reserve_eth:.6f}")
        tx = executor.swap_eth_to_usdc(
            amount_eth=size_eth,
            slippage=LIVE_SLIPPAGE,
            expected_usdc=notional_usdc,
            dry_run=dry_run,
        )
    if is_dry_run_hash(tx):
        return ("dry_run", None)
    return ("sent", tx)


# ── main loop ─────────────────────────────────────────────────────────────────

def run(live: bool = False, flash: bool = False) -> None:
    _banner(live, flash)

    rpc_url = os.getenv("RPC_URL") or os.getenv("ETH_RPC")

    size_eth = FLASH_LOAN_AMOUNT_ETH if flash else TRADE_SIZE_ETH
    if size_eth <= 0:
        # A zero cap is a deliberate safety setting: honour it, don't trade.
        name = "FLASH_LOAN_AMOUNT_ETH" if flash else "TRADE_SIZE_ETH"
        print(f"  {name} is {size_eth} — trading is disabled by configuration.")
        sys.exit(1)

    # Initialise engine modules
    market    = MarketData()
    portfolio = Portfolio(initial_usd=float(os.getenv("INITIAL_USD", "10000")))
    risk      = RiskManager(
        max_daily_trades=int(os.getenv("MAX_DAILY_TRADES", "20")),
        max_position_usd=float(os.getenv("MAX_POSITION_USD", "2000")),
        max_drawdown_pct=float(os.getenv("MAX_DRAWDOWN_PCT", "0.20")),
    )
    strategy  = MeanReversionStrategy(
        window=int(os.getenv("STRATEGY_WINDOW", "12")),
        threshold=float(os.getenv("STRATEGY_THRESHOLD", "0.015")),
        require_mean_reversion=os.getenv("STRATEGY_REQUIRE_MEAN_REVERSION", "true").lower()
        in ("1", "true", "yes"),
    )
    # Quotes are taken at the size that would actually be traded, so the
    # fee + price-impact-inclusive edge matches the real trade.
    arb       = ArbitrageScanner(rpc_url=rpc_url, quote_size_eth=size_eth)
    liquidity = LiquidityMonitor()

    # ── Executor setup ────────────────────────────────────────────────────────
    flash_executor = None
    executor       = None
    sim_executor   = None

    if flash or live:
        from vault.wallet_config import WalletConfig
        if not rpc_url:
            print("  ERROR: RPC_URL not set in .env")
            sys.exit(1)
        private_key = os.getenv("PRIVATE_KEY")
        if not private_key:
            print("  ERROR: PRIVATE_KEY not set — run setup_wallet.py first")
            sys.exit(1)
        from config import is_placeholder_key
        if is_placeholder_key(private_key):
            print(
                "  ERROR: PRIVATE_KEY is a publicly-known test key "
                "(Hardhat/Anvil default or all-zero/all-f placeholder). "
                "Anything sent to this wallet is instantly stealable. "
                "Run setup_wallet.py to generate a real wallet."
            )
            sys.exit(1)
        wallet = WalletConfig(private_key, rpc_url)
        print(f"  [LIVE] Wallet connected: {wallet.address}")

    if flash:
        # Flash loan mode — uses NexusFlashReceiver + Bellman-Ford
        from engine.mainnet.alchemy_client import AlchemyClient
        from engine.mainnet.transaction_manager import TransactionManager
        from nexus_arb.flash_loan_executor import FlashLoanExecutor
        from nexus_arb.algorithms.bellman_ford import BellmanFordArb

        alchemy_client  = AlchemyClient(rpc_url)
        w3_flash        = alchemy_client.w3
        tx_manager      = TransactionManager(
            client=alchemy_client,
            private_key=wallet.private_key,
            chain_id=int(os.getenv("CHAIN_ID", "1")),
        )
        flash_executor  = FlashLoanExecutor.from_env(w3_flash, tx_manager)
        bellman_ford    = BellmanFordArb()
        print(f"  [FLASH] NexusFlashReceiver at {os.getenv('FLASH_RECEIVER_ADDRESS', 'NOT SET')}")
        print(f"  [FLASH] DRY_RUN={DRY_RUN}  borrow={FLASH_LOAN_AMOUNT_ETH} ETH")

    elif live:
        from engine.execution.swap_executor import SwapExecutor
        executor = SwapExecutor(wallet, rpc_url)

    else:
        sim_executor = Executor()
        print("  [PAPER] Simulated fills at live prices — no transactions are sent.")

    if not arb.available:
        print("  [WARN] No reachable RPC — DEX arbitrage scanning disabled (no on-chain quotes).")

    cycle = 0
    running = True
    eth_price = None

    def _shutdown(sig, frame):
        nonlocal running
        print("\n  Shutting down …")
        running = False

    signal.signal(signal.SIGINT,  _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print("  Starting trading loop. Press Ctrl+C to stop.\n")

    while running:
        cycle += 1
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        print(f"  ── Cycle {cycle:>4}  [{ts} UTC] {'─' * 34}")

        # 1. Fetch ETH price (real or nothing)
        eth_price = market.get_price()
        if eth_price is None:
            print("  [WARN] Market data unavailable — skipping cycle")
            time.sleep(TRADE_INTERVAL)
            continue
        print(f"  ETH/USD  : ${eth_price:,.2f}")
        portfolio.record_equity_point(eth_price)
        equity = portfolio.equity_values()

        # Feed the strategy every cycle so its rolling window has no gaps.
        signal_val = strategy.signal(eth_price)

        # 2. DEX / aggregate price (informational; labelled by its real source)
        dex_price = liquidity.get_price()
        if dex_price is not None:
            print(f"  DEX px   : ${dex_price:,.2f}  (source: {liquidity.last_source})")

        # 3. Cross-DEX opportunity from on-chain quotes (None when unavailable)
        opps = arb.scan(eth_price) or []
        opp = opps[0] if opps else None
        gas_price = arb.gas_price_wei() if opp is not None else None

        if flash and flash_executor:
            # 3a. Flash loan arbitrage (Bellman-Ford + NexusFlashReceiver).
            # Only executable on-chain quotes enter the graph — a CEX/median
            # price edge would create cycles that cannot actually be traded.
            if opp is None:
                print("  FLASH ARB: no fee-inclusive opportunity in on-chain quotes")
            else:
                bellman_ford.clear()
                bellman_ford.add_edge("WETH", "USDC", float(opp["sell_price"]), opp["sell_on"])
                bellman_ford.add_edge("USDC", "WETH", 1.0 / float(opp["buy_price"]), opp["buy_on"])
                nexus_result = bellman_ford.find_best_arbitrage()
                if not (nexus_result.has_cycle and nexus_result.profit_ratio > 1.0):
                    print("  FLASH ARB: no profitable cycle detected this cycle")
                elif gas_price is None:
                    print("  FLASH ARB: gas price unavailable — holding")
                else:
                    hops = max(len(nexus_result.cycle) - 1, 1)
                    gas_units = flash_executor.BASE_GAS + flash_executor.GAS_PER_STEP * hops
                    gas_usd = gas_cost_usd(gas_price, gas_units, eth_price)
                    edge = nexus_result.profit_ratio - 1.0
                    gross_usd = edge * FLASH_LOAN_AMOUNT_ETH * eth_price
                    premium_usd = FLASH_PREMIUM_BPS / 1e4 * FLASH_LOAN_AMOUNT_ETH * eth_price
                    net_usd = gross_usd - premium_usd - gas_usd
                    print(f"  FLASH ARB: cycle={nexus_result.cycle} edge={edge * 100:.3f}%  "
                          f"gross ${gross_usd:.2f}  premium ${premium_usd:.2f}  gas ${gas_usd:.2f}  "
                          f"net ${net_usd:.2f}")
                    if not flash_route_supported(opp):
                        print(f"  [SKIP] FlashLoanExecutor routes {sorted(FLASH_ROUTABLE_VENUES)} only; "
                              f"this cycle needs {opp['sell_on']} + {opp['buy_on']}")
                    elif net_usd < MIN_PROFIT_USD:
                        print(f"  [SKIP] net ${net_usd:.2f} < min ${MIN_PROFIT_USD:.2f}")
                    elif not risk.can_trade(equity_curve=equity):
                        print(f"  [RISK] holding ({risk.status()['halted_reason']})")
                    else:
                        try:
                            receipt = flash_executor.execute_from_result(
                                nexus_result,
                                borrow_amount_eth=FLASH_LOAN_AMOUNT_ETH,
                                dry_run=DRY_RUN,
                                min_profit_wei=flash_min_profit_wei(
                                    nexus_result.profit_ratio, FLASH_LOAN_AMOUNT_ETH,
                                    gas_price * gas_units,
                                    premium_bps=FLASH_PREMIUM_BPS,
                                ),
                            )
                            if receipt is not None and getattr(receipt, "tx_hash", None):
                                portfolio.log_trade("FLASH_ARB", eth_price, FLASH_LOAN_AMOUNT_ETH, receipt.tx_hash)
                                risk.record_trade()
                                print(f"  [FLASH] tx={receipt.tx_hash[:18]}…  block={receipt.block_number}")
                            elif DRY_RUN:
                                print("  [FLASH] dry_run — tx not broadcast")
                            else:
                                print("  [FLASH] not executed (contract paused or no usable cycle)")
                        except Exception as e:
                            print(f"  [ERROR] Flash loan failed: {e}")

        else:
            # 3b. Simple cross-DEX arbitrage (paper) / mean-reversion (paper+live)
            arb_done = False
            if opp is not None:
                gross = arb_gross_profit_usd(opp, size_eth)
                print(f"  ARB OPP  : sell {opp['sell_on']} @ ${opp['sell_price']:.2f} "
                      f"→ buy back {opp['buy_on']} @ ${opp['buy_price']:.2f} "
                      f"| edge {opp['est_profit_pct']:.3f}% | gross ${gross:.2f}")
                if gas_price is None:
                    print("  [HOLD] gas price unavailable — cannot net gas out of the arb")
                else:
                    gas_usd = gas_cost_usd(gas_price, ARB_GAS_UNITS, eth_price)
                    net = gross - gas_usd
                    print(f"  ARB NET  : ${net:.2f} after ${gas_usd:.2f} gas")
                    if net < MIN_PROFIT_USD:
                        pass
                    elif live:
                        # A two-venue round trip is only safe atomically; the
                        # SwapExecutor trades a single Uniswap V3 pool, so one
                        # leg would be an unhedged directional swap.
                        print("  [SKIP] live cross-DEX arb needs an atomic two-venue route "
                              "(use --flash with a router that supports both venues)")
                    elif not risk.can_trade(position_value_usd=size_eth * eth_price, equity_curve=equity):
                        print(f"  [RISK] holding ({risk.status()['halted_reason']})")
                    elif execute_paper_arb(sim_executor, portfolio, opp, size_eth, gas_usd):
                        risk.record_trade()
                        arb_done = True
                        print("  [PAPER] arb round trip filled")
                    else:
                        print("  [PAPER] arb skipped — insufficient paper USD balance")

            if not arb_done:
                # 4. Strategy signal (mean-reversion)
                half_life = strategy.half_life()
                hl_display = f"{half_life:.1f} ticks" if half_life else "n/a"
                print(f"  SIGNAL   : {signal_val}  (OU half-life: {hl_display})")

                if signal_val in ("BUY", "SELL"):
                    if not risk.can_trade(position_value_usd=size_eth * eth_price, equity_curve=equity):
                        print(f"  [RISK] holding ({risk.status()['halted_reason']})")
                    elif live:
                        try:
                            status, info = live_signal_trade(
                                executor, signal_val, eth_price, size_eth, DRY_RUN, GAS_BUDGET_USD,
                            )
                        except Exception as e:
                            print(f"  [ERROR] {signal_val} failed: {e}")
                        else:
                            if status == "sent":
                                portfolio.log_trade(signal_val, eth_price, size_eth, info)
                                risk.record_trade()
                            elif status == "dry_run":
                                print(f"  [DRY_RUN] {signal_val} {size_eth} ETH — not broadcast, not recorded")
                            else:
                                print(f"  [SKIP] {signal_val}: {info}")
                    elif paper_signal_trade(sim_executor, portfolio, signal_val, eth_price, size_eth):
                        risk.record_trade()
                    else:
                        print(f"  [PAPER] {signal_val} skipped — insufficient paper balance")

        # 5. Portfolio summary
        summary = portfolio.summary(eth_price)
        if live:
            try:
                print(f"  WALLET   : {executor.get_eth_balance():.6f} ETH  "
                      f"{executor.get_usdc_balance():,.2f} USDC  (on-chain)")
            except Exception as e:
                print(f"  WALLET   : balance unavailable ({e})")
        else:
            label = "PORTFOLIO" if flash else "PAPER    "
            print(f"  {label}: ${summary['balance_usd']:,.2f} USD  "
                  f"{summary['balance_eth']:.4f} ETH  "
                  f"P&L: ${summary['pnl_usd']:+.2f}")
        print()
        time.sleep(TRADE_INTERVAL)

    # Final report
    print()
    print("  ── Final Portfolio ─────────────────────────────────")
    final = portfolio.summary(eth_price)
    print(f"  USD balance : ${final['balance_usd']:,.2f}")
    print(f"  ETH balance : {final['balance_eth']:.6f}")
    print(f"  Total P&L   : ${final['pnl_usd']:+.2f}")
    print(f"  Trades      : {final['trade_count']}")

    # Annualize assuming one equity sample per scan cycle (periods_per_year =
    # seconds/year ÷ SCAN_INTERVAL). Metrics are only meaningful with several
    # equity samples — reported anyway so partial runs still show something.
    periods_per_year = (365.25 * 24 * 3600) / max(TRADE_INTERVAL, 1)
    perf = portfolio.performance_metrics(periods_per_year=periods_per_year)
    print(f"  Samples      : {perf['sample_size']}")
    print(f"  Sharpe ratio : {perf['sharpe_ratio']:.3f}")
    print(f"  Sortino ratio: {perf['sortino_ratio']:.3f}")
    print(f"  Max drawdown : {perf['max_drawdown_pct']:.2f}%")
    print(f"  Win rate     : {perf['win_rate_pct']:.1f}%")
    print()
    portfolio.save_trade_log()
    print("  Trade log saved → vault/trade_log.json")
    print()


# ── entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AUREON Trading Bot")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run in live mainnet mode (real funds). Default is paper trading.",
    )
    parser.add_argument(
        "--flash",
        action="store_true",
        help="Run in flash loan arbitrage mode via NexusFlashReceiver (requires FLASH_RECEIVER_ADDRESS).",
    )
    args = parser.parse_args()
    run(live=args.live, flash=args.flash)
