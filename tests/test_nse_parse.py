import json
from pathlib import Path

from oi_tracker.nse_client import parse_option_chain_json


def test_parse_minimal_fixture() -> None:
    raw = json.loads((Path(__file__).parent / "fixtures" / "minimal_chain.json").read_text(encoding="utf-8"))
    snap = parse_option_chain_json(raw, symbol="TEST", instrument_type="Equity", expiry=None)
    assert snap.symbol == "TEST"
    assert snap.underlying_value == 2500.5
    assert snap.expiry == "24-Apr-2024"
    assert len(snap.rows) == 3
    mid = [r for r in snap.rows if r.strike == 2500.0][0]
    assert mid.ce_oi == 1000
    assert mid.pe_oi == 500
