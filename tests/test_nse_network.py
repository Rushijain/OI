import pytest

from oi_tracker.nse_client import NSESession


@pytest.mark.skip(reason="Network + NSE availability; enable locally when debugging.")
def test_live_nse_fetch() -> None:
    s = NSESession(max_retries=2)
    snap = s.fetch_option_chain("RELIANCE", instrument_type="Equity", expiry=None)
    assert snap.rows
