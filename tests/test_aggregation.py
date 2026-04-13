import json
from pathlib import Path

from oi_tracker.aggregation import (
    aggregate_band_totals,
    parse_price_tags,
    rows_to_dataframe,
    strikes_in_band,
)
from oi_tracker.nse_client import parse_option_chain_json


def _fixture_snap():
    raw = json.loads((Path(__file__).parent / "fixtures" / "minimal_chain.json").read_text(encoding="utf-8"))
    return parse_option_chain_json(raw, symbol="TEST", instrument_type="Equity", expiry=None)


def test_strikes_in_band_union() -> None:
    snap = _fixture_snap()
    df = rows_to_dataframe(snap.rows)
    band = strikes_in_band(df, tags=[2500.0], band_pct=3.5)
    assert list(band["strike"]) == [2500.0]


def test_parse_price_tags() -> None:
    assert parse_price_tags(" 2400, 2500\n2600 ") == [2400.0, 2500.0, 2600.0]


def test_aggregate_band_totals() -> None:
    snap = _fixture_snap()
    df = rows_to_dataframe(snap.rows)
    band = strikes_in_band(df, tags=[2500.0], band_pct=10.0)
    t = aggregate_band_totals(band)
    assert t["total_ce_oi"] > 0
    assert t["total_pe_oi"] > 0
    assert t["pcr_oi"] == t["total_pe_oi"] / t["total_ce_oi"]
