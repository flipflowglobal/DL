"""
engine.performance_metrics — Risk-adjusted return statistics.

All functions take a plain sequence of period returns (or an equity/NAV
curve) and are pure stdlib / dependency-free (no numpy), so they can be
unit-tested in isolation and used by both live risk management
(engine.risk_manager) and offline reporting (engine.portfolio) without
pulling in the nexus_arb algorithm suite — the engine/ live-trading path
stays lightweight per its own design invariant (see nexus_arb/__init__.py).

Sharpe Ratio (Sharpe 1966/1994)
  S = (mean(r) - r_f) / std(r) · sqrt(k)      k = periods per year

Sortino Ratio (Sortino & van der Meer 1991)
  So = (mean(r) - r_f) / downside_std(r) · sqrt(k)
  downside_std = sqrt(mean(min(r - r_f, 0)^2))     (semi-deviation)

Maximum Drawdown
  MDD = max_t (peak_t - equity_t) / peak_t,   peak_t = max(equity[0..t])

Calmar Ratio
  Calmar = annualized_return / MDD

Historical Value-at-Risk / Conditional VaR (Expected Shortfall)
  VaR_c  = the c-th percentile loss (non-parametric, from the empirical
           return distribution)
  CVaR_c = mean loss among losses >= VaR_c  (tail expectation)
"""

from __future__ import annotations

import math
from typing import Sequence


def returns_from_equity(equity: Sequence[float]) -> list[float]:
    """Simple (arithmetic) period returns from an equity/NAV curve."""
    out = []
    for prev, curr in zip(equity, equity[1:]):
        if prev > 0:
            out.append((curr - prev) / prev)
    return out


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _sample_std(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))


def sharpe_ratio(
    returns: Sequence[float],
    risk_free: float = 0.0,
    periods_per_year: float = 1.0,
) -> float:
    """Annualized Sharpe ratio. Returns 0.0 for degenerate (flat/empty) series."""
    if len(returns) < 2:
        return 0.0
    excess = [r - risk_free for r in returns]
    std = _sample_std(excess)
    if std == 0:
        return 0.0
    return (_mean(excess) / std) * math.sqrt(periods_per_year)


def sortino_ratio(
    returns: Sequence[float],
    risk_free: float = 0.0,
    periods_per_year: float = 1.0,
) -> float:
    """Annualized Sortino ratio — penalizes downside volatility only."""
    if len(returns) < 2:
        return 0.0
    excess = [r - risk_free for r in returns]
    downside_var = _mean([min(r, 0.0) ** 2 for r in excess])
    downside_std = math.sqrt(downside_var)
    if downside_std == 0:
        return 0.0
    return (_mean(excess) / downside_std) * math.sqrt(periods_per_year)


def max_drawdown(equity: Sequence[float]) -> float:
    """Maximum peak-to-trough decline as a positive fraction (0.2 == -20%)."""
    if not equity:
        return 0.0
    peak = equity[0]
    worst = 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, (peak - v) / peak)
    return worst


def win_rate(returns: Sequence[float]) -> float:
    """Fraction of periods with a strictly positive return."""
    if not returns:
        return 0.0
    return sum(1 for r in returns if r > 0) / len(returns)


def profit_factor(returns: Sequence[float]) -> float:
    """Gross gains / gross losses. inf if there are gains and no losses."""
    gains = sum(r for r in returns if r > 0)
    losses = -sum(r for r in returns if r < 0)
    if losses == 0:
        return float("inf") if gains > 0 else 0.0
    return gains / losses


def calmar_ratio(
    returns: Sequence[float],
    equity: Sequence[float],
    periods_per_year: float = 1.0,
) -> float:
    """Annualized return / max drawdown. inf if drawdown is zero and return > 0."""
    if not returns:
        return 0.0
    annualized_return = _mean(returns) * periods_per_year
    mdd = max_drawdown(equity)
    if mdd == 0:
        return float("inf") if annualized_return > 0 else 0.0
    return annualized_return / mdd


def historical_var(returns: Sequence[float], confidence: float = 0.95) -> float:
    """
    Non-parametric historical VaR: the loss at the given confidence level.

    Returns a positive number (fraction of capital at risk). E.g. VaR_95%
    of 0.03 means a 5% chance of losing 3% or more of capital in a period.
    """
    if not returns:
        return 0.0
    losses = sorted(-r for r in returns)
    idx = min(max(math.ceil(confidence * len(losses)) - 1, 0), len(losses) - 1)
    return max(losses[idx], 0.0)


def historical_cvar(returns: Sequence[float], confidence: float = 0.95) -> float:
    """Expected Shortfall: mean loss among the tail beyond the VaR threshold."""
    if not returns:
        return 0.0
    var = historical_var(returns, confidence)
    tail = [-r for r in returns if -r >= var]
    return sum(tail) / len(tail) if tail else var


def performance_summary(
    equity: Sequence[float],
    periods_per_year: float = 1.0,
    var_confidence: float = 0.95,
) -> dict:
    """Convenience bundle of every metric above, computed once from an equity curve."""
    returns = returns_from_equity(equity)
    pf = profit_factor(returns)
    cal = calmar_ratio(returns, equity, periods_per_year)
    return {
        "sample_size":      len(returns),
        "sharpe_ratio":     sharpe_ratio(returns, periods_per_year=periods_per_year),
        "sortino_ratio":    sortino_ratio(returns, periods_per_year=periods_per_year),
        "max_drawdown_pct": max_drawdown(equity) * 100.0,
        "win_rate_pct":     win_rate(returns) * 100.0,
        "profit_factor":    pf if math.isfinite(pf) else None,
        "calmar_ratio":     cal if math.isfinite(cal) else None,
        "var_95_pct":       historical_var(returns, var_confidence) * 100.0,
        "cvar_95_pct":      historical_cvar(returns, var_confidence) * 100.0,
    }
