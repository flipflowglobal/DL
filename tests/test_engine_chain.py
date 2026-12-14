"""
tests/test_engine_chain.py — transaction manager, swap math, calldata encoding.

Everything runs offline: chain access goes through in-memory fakes and the
signing key is generated fresh for each test (never a real/known key).
"""

from __future__ import annotations

import pytest

web3 = pytest.importorskip("web3")
eth_abi = pytest.importorskip("eth_abi")
from eth_account import Account  # noqa: E402
from web3 import Web3  # noqa: E402

from engine.compiler.calldata_builder import (  # noqa: E402
    DEX,
    FlashLoanArbitrageCalldata,
    NexusFlashCalldataBuilder,
    SwapStep,
    encode_steps,
    validate_route,
)
from engine.compiler import contract_registry  # noqa: E402
from engine.execution import swap_executor as sx  # noqa: E402
from engine.mainnet import transaction_manager as tm_mod  # noqa: E402
from engine.mainnet.transaction_manager import (  # noqa: E402
    GasLimitExceeded,
    TransactionManager,
    TransactionReverted,
)

WETH = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
ROUTER = "0xE592427A0AEce92De3Edee1F18E0157C05861564"
CONTRACT = "0x000000000000000000000000000000000000dEaD"


# ── fakes ────────────────────────────────────────────────────────────────────

class _FakeEth:
    def __init__(self):
        self.account = Account
        self.receipts = {}
        self.sent = []
        self.block_number = 100

    def get_transaction_receipt(self, h):
        if h not in self.receipts:
            raise RuntimeError("TransactionNotFound")
        return self.receipts[h]

    def send_raw_transaction(self, raw):
        self.sent.append(raw)
        return Web3.keccak(raw)


class _FakeW3:
    def __init__(self):
        self.eth = _FakeEth()


class _FakeClient:
    def __init__(self, gas=100_000):
        self.w3 = _FakeW3()
        self.chain_id = 1
        self._gas = gas

    def get_eip1559_fees(self):
        return (10 * 10 ** 9, 2 * 10 ** 9, 13 * 10 ** 9)

    def estimate_gas(self, params):
        return self._gas

    def get_nonce(self, address, pending=True):
        return 7


@pytest.fixture
def key():
    return Account.create().key.hex()


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    monkeypatch.setattr(tm_mod.time, "sleep", lambda s: None)


# ── TransactionManager ───────────────────────────────────────────────────────

def test_build_tx_eip1559_fields_and_monotone_nonce(key):
    tm = TransactionManager(_FakeClient(), key)
    tx1 = tm.build_tx(to=ROUTER, value_wei=5, data=b"\x01")
    tx2 = tm.build_tx(to=ROUTER)
    assert tx1["type"] == "0x2" and tx1["chainId"] == 1
    assert tx1["maxFeePerGas"] == 13 * 10 ** 9 and tx1["maxPriorityFeePerGas"] == 2 * 10 ** 9
    assert "gasPrice" not in tx1
    assert (tx1["nonce"], tx2["nonce"]) == (7, 8)


def test_build_tx_refuses_gas_over_cap_without_consuming_nonce(key):
    tm = TransactionManager(_FakeClient(gas=900_000), key, max_gas_limit=500_000)
    with pytest.raises(GasLimitExceeded):
        tm.build_tx(to=ROUTER)
    assert tm._nonce is None
    assert tm.build_tx(to=ROUTER, gas_limit=21_000)["nonce"] == 7


def test_wait_for_receipt_raises_revert_immediately(key):
    client = _FakeClient()
    tm = TransactionManager(client, key, confirm_timeout=5)
    h = "0x" + "11" * 32
    client.w3.eth.receipts[h] = {"status": 0, "gasUsed": 50_000, "blockNumber": 99}
    with pytest.raises(TransactionReverted):
        tm.wait_for_receipt(h)


def test_wait_for_receipt_success(key):
    client = _FakeClient()
    tm = TransactionManager(client, key)
    h = "0x" + "22" * 32
    client.w3.eth.receipts[h] = {
        "status": 1, "gasUsed": 21_000, "blockNumber": 99, "effectiveGasPrice": 3 * 10 ** 9,
    }
    r = tm.wait_for_receipt(h)
    assert r.status == 1 and r.gas_used == 21_000 and r.effective_gas_price_gwei == 3.0


def test_send_and_confirm_signs_and_returns_receipt(key):
    client = _FakeClient()
    tm = TransactionManager(client, key)
    tx = tm.build_tx(to=ROUTER, gas_limit=21_000)
    signed = Account.sign_transaction(tx, key)
    h = tm_mod._hash_hex(Web3.keccak(signed.raw_transaction))
    client.w3.eth.receipts[h] = {"status": 1, "gasUsed": 21_000, "blockNumber": 100}
    r = tm.send_and_confirm(tx)
    assert r.tx_hash == h and len(client.w3.eth.sent) == 1


def test_sign_and_send_failure_resets_nonce(key):
    client = _FakeClient()
    tm = TransactionManager(client, key)
    tx = tm.build_tx(to=ROUTER, gas_limit=21_000)

    def boom(raw):
        raise ConnectionError("dropped")
    client.w3.eth.send_raw_transaction = boom
    with pytest.raises(ConnectionError):
        tm.sign_and_send(tx)
    assert tm._nonce is None


def test_manager_follows_client_failover(key):
    client = _FakeClient()
    tm = TransactionManager(client, key)
    new_w3 = _FakeW3()
    client.w3 = new_w3                      # AlchemyClient._rotate_rpc replaces w3
    assert tm._w3 is new_w3


def test_hash_hex_normalises():
    assert tm_mod._hash_hex(b"\x01\x02") == "0x0102"
    assert tm_mod._hash_hex("abcd") == "0xabcd"
    assert tm_mod._hash_hex("0xabcd") == "0xabcd"


# ── swap executor math ───────────────────────────────────────────────────────

def test_usdc_and_min_out_math():
    assert sx.usdc_to_raw(1.2345678) == 1_234_567          # rounds down at 6 dp
    assert sx.usdc_to_raw(0.1) == 100_000                  # no float artefacts
    assert sx.min_out_from_expected(1_000_000, 0.005) == 995_000
    assert sx.min_out_from_expected(1, 0.5) == 1           # never 0
    with pytest.raises(ValueError):
        sx.min_out_from_expected(100, 1.0)
    assert sx.gas_cost_usd(20 * 10 ** 9, 200_000, 3000.0) == pytest.approx(12.0)
    assert sx.is_dry_run_hash("0x" + "0" * 64) and sx.is_dry_run_hash(None)
    assert not sx.is_dry_run_hash("0x" + "1" * 64)


def test_swap_min_out_uses_quoter_when_no_expectation():
    ex = sx.SwapExecutor.__new__(sx.SwapExecutor)
    ex.quote_exact_input = lambda a, b, n: 2_000_000
    assert ex._min_out(WETH, USDC, 10, None, 0.01) == 1_980_000
    assert ex._min_out(WETH, USDC, 10, 1_000_000, 0.01) == 990_000


def test_swap_dry_run_broadcasts_nothing():
    ex = sx.SwapExecutor.__new__(sx.SwapExecutor)
    assert sx.is_dry_run_hash(ex.swap_eth_to_usdc(0.1, dry_run=True))
    assert sx.is_dry_run_hash(ex.swap_usdc_to_eth(100.0, dry_run=True))


def test_estimate_gas_usd_raises_without_price(monkeypatch):
    import engine.market_data as md
    monkeypatch.setattr(md.MarketData, "get_price", lambda self: None)
    ex = sx.SwapExecutor.__new__(sx.SwapExecutor)
    with pytest.raises(sx.GasCostUnavailable):
        ex.estimate_gas_usd()


# ── calldata builder ─────────────────────────────────────────────────────────

def _steps():
    return [
        SwapStep(dex=DEX.UNI_V3, router=ROUTER, token_in=WETH, token_out=USDC, fee=500, deadline=1),
        SwapStep(dex=DEX.SUSHI_V2, router=ROUTER, token_in=USDC, token_out=WETH, fee=0, deadline=1),
    ]


def test_encode_steps_round_trips_through_abi_decode():
    raw = encode_steps(_steps())
    step_t = "(uint8,address,address,address,uint256,uint24,bytes32,int128,int128,uint256)"
    (decoded,) = eth_abi.decode([f"{step_t}[]"], raw)
    assert len(decoded) == 2
    assert decoded[0][0] == 0 and decoded[1][0] == 1
    assert decoded[0][2].lower() == WETH.lower() and decoded[0][3].lower() == USDC.lower()
    assert decoded[0][5] == 500 and decoded[0][6] == b"\x00" * 32


def test_validate_route_mirrors_contract_checks():
    validate_route(WETH, _steps())
    with pytest.raises(ValueError):
        validate_route(WETH, [])
    with pytest.raises(ValueError):
        validate_route(USDC, _steps())                          # wrong start
    broken = _steps()
    broken[1] = SwapStep(dex=DEX.SUSHI_V2, router=ROUTER, token_in=WETH, token_out=WETH)
    with pytest.raises(ValueError):
        validate_route(WETH, broken)
    with pytest.raises(ValueError):
        validate_route(WETH, [_steps()[0], _steps()[1]] * 5)    # 10 > 8 steps


def test_calldata_builders_encode_offline():
    w3 = Web3()
    nexus = NexusFlashCalldataBuilder(CONTRACT, contract_registry.get("NexusFlashReceiver").abi, w3)
    data = nexus.encode_params(WETH, 10 ** 18, _steps(), 1234)
    sel = Web3.keccak(text="initiate(address,uint256,bytes,uint256)")[:4]
    assert isinstance(data, bytes) and data[:4] == sel

    fla = FlashLoanArbitrageCalldata(CONTRACT, contract_registry.get("FlashLoanArbitrage").abi, w3)
    data2 = fla.encode_params(10 ** 18, 1, 0, deadline=123)
    assert data2[:4] == Web3.keccak(text="initiate(uint256,uint8,uint256,uint256)")[:4]
    with pytest.raises(ValueError):
        fla.encode_params(10 ** 18, 2, 0)


def test_registry_constructor_args_by_chain():
    assert contract_registry.get("NexusFlashReceiver").constructor_args(1) == [
        "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"
    ]
    with pytest.raises(ValueError):
        contract_registry.get("FlashLoanArbitrage").constructor_args(11155111)
    with pytest.raises(ValueError):
        contract_registry.get("NexusFlashReceiver").constructor_args(999)
    with pytest.raises(KeyError):
        contract_registry.get("Nope")


# ── solidity engine (no compiler needed) ─────────────────────────────────────

def test_solidity_cache_round_trip_and_integrity(tmp_path):
    from engine.compiler.solidity_engine import (
        CompileResult, NexusSolidityEngine, _keccak256, _parse_combined_json,
    )
    eng = NexusSolidityEngine(build_dir=tmp_path)
    bc = "6080604052"
    res = CompileResult(
        contract_name="NexusFlashReceiver", chain_id=1, solc_version="0.8.20",
        bytecode_hex=bc, abi=[], source_hash="0xabc",
        bytecode_hash=_keccak256(bytes.fromhex(bc)), layer=2, optimize_runs=200,
    )
    eng._save_cache(res)
    loaded = eng._load_cache("NexusFlashReceiver", 1, "0xabc", "0.8.20", 200)
    assert loaded is not None and loaded.bytecode_hex == bc and eng.verify(loaded)
    assert eng._load_cache("NexusFlashReceiver", 1, "0xother", "0.8.20", 200) is None
    assert eng._load_cache("NexusFlashReceiver", 1, "0xabc", "0.8.21", 200) is None
    assert eng.load_artifacts("NexusFlashReceiver", 1).bytecode_hex == bc
    tampered = CompileResult(**{**loaded.__dict__, "bytecode_hex": "00"})
    assert eng.verify(tampered) is False

    out = '{"contracts": {"x.sol:IPool": {"bin": "", "abi": []},' \
          ' "x.sol:NexusFlashReceiver": {"bin": "6080", "abi": "[]"}}}'
    assert _parse_combined_json(out, "NexusFlashReceiver") == ("6080", [])
    assert _parse_combined_json(out, "Receiver") is None
