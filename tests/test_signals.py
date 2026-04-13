import pandas as pd

from oi_tracker.signals import SignalThresholds, evaluate_signals


def _series(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def test_evaluate_resistance_buildup() -> None:
    s = _series(
        [
            {"ltp": 100.0, "total_ce_oi": 10000, "total_pe_oi": 8000, "pcr_oi": 0.8},
            {"ltp": 101.5, "total_ce_oi": 12000, "total_pe_oi": 8200, "pcr_oi": 8200 / 12000},
        ]
    )
    th = SignalThresholds(min_lt_pct=0.01, oi_change_pct_of_band=0.01, min_oi_absolute=100.0, lookback_polls=2)
    r = evaluate_signals(s, tags=[101.0], thresholds=th)
    assert "resistance" in r.headline.lower()


def test_evaluate_unclear_flat() -> None:
    s = _series(
        [
            {"ltp": 100.0, "total_ce_oi": 10000, "total_pe_oi": 8000, "pcr_oi": 0.8},
            {"ltp": 100.05, "total_ce_oi": 10050, "total_pe_oi": 8010, "pcr_oi": 8010 / 10050},
        ]
    )
    th = SignalThresholds(min_lt_pct=0.02, lookback_polls=2)
    r = evaluate_signals(s, tags=[100.0], thresholds=th)
    assert r.lean == "unclear"
