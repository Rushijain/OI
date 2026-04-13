import json
import tempfile
from pathlib import Path

from oi_tracker.aggregation import aggregate_band_totals, rows_to_dataframe, strikes_in_band
from oi_tracker.models import StrikeRow
from oi_tracker.nse_client import parse_option_chain_json
from oi_tracker.storage import SnapshotStore


def test_write_and_read_series() -> None:
    raw = json.loads(
        (Path(__file__).parent / "fixtures" / "minimal_chain.json").read_text(encoding="utf-8")
    )
    snap = parse_option_chain_json(raw, symbol="TEST", instrument_type="Equity", expiry="24-Apr-2024")
    df = rows_to_dataframe(snap.rows)
    band = strikes_in_band(df, [2500.0], 10.0)
    totals = aggregate_band_totals(band)
    rows = [StrikeRow.model_validate(r) for r in band.to_dict("records")]

    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "t.db"
        store = SnapshotStore(db)
        store.write_snapshot(snap, rows, band_pct=10.0, tags=[2500.0], band_totals=totals)
        ser = store.fetch_polls_series("TEST", "24-Apr-2024")
        assert len(ser) == 1
        sd = store.strikes_with_deltas("TEST", "24-Apr-2024")
        assert not sd.empty


def test_multi_symbol_deltas_are_independent() -> None:
    raw = json.loads(
        (Path(__file__).parent / "fixtures" / "minimal_chain.json").read_text(encoding="utf-8")
    )
    base = parse_option_chain_json(raw, symbol="AAA", instrument_type="Equity", expiry="24-Apr-2024")
    df = rows_to_dataframe(base.rows)
    band = strikes_in_band(df, [2500.0], 10.0)
    rows1 = [StrikeRow.model_validate(r) for r in band.to_dict("records")]
    totals1 = aggregate_band_totals(band)

    # Build a second snapshot for AAA with higher CE/PE OI.
    df2 = band.copy()
    df2["ce_oi"] = df2["ce_oi"] + 100
    df2["pe_oi"] = df2["pe_oi"] + 50
    rows2 = [StrikeRow.model_validate(r) for r in df2.to_dict("records")]
    totals2 = aggregate_band_totals(df2)

    # Independent symbol BBB.
    bbb = base.model_copy(update={"symbol": "BBB"})
    rows_b = [StrikeRow.model_validate(r) for r in band.to_dict("records")]
    totals_b = aggregate_band_totals(band)

    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "t.db"
        store = SnapshotStore(db)
        store.write_snapshot(base, rows1, band_pct=10.0, tags=[2500.0], band_totals=totals1)
        store.write_snapshot(bbb, rows_b, band_pct=10.0, tags=[2500.0], band_totals=totals_b)
        store.write_snapshot(base, rows2, band_pct=10.0, tags=[2500.0], band_totals=totals2)

        a_delta = store.strikes_with_deltas("AAA", "24-Apr-2024")
        b_delta = store.strikes_with_deltas("BBB", "24-Apr-2024")
        assert not a_delta.empty
        assert int(a_delta["dce_oi"].sum()) > 0
        assert int(a_delta["dpe_oi"].sum()) > 0
        # BBB has only one poll so there should be no delta movement.
        assert int(b_delta["dce_oi"].sum()) == 0
        assert int(b_delta["dpe_oi"].sum()) == 0
