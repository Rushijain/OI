from __future__ import annotations

import argparse
import json
import logging
import sys

from oi_tracker.aggregation import (
    aggregate_band_totals,
    parse_price_tags,
    rows_to_dataframe,
    snapshot_band_dataframe,
)
from oi_tracker.models import InstrumentType
from oi_tracker.nse_client import NSESession

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def main() -> None:
    p = argparse.ArgumentParser(description="Smoke-test NSE option chain fetch for Indian OI tracker.")
    p.add_argument("symbol", help="NSE symbol, e.g. RELIANCE or NIFTY")
    p.add_argument(
        "--type",
        choices=("Equity", "Indices"),
        default="Equity",
        help="Underlying type for option-chain-v3",
    )
    p.add_argument("--expiry", default=None, help="Expiry label as returned by NSE (optional)")
    p.add_argument("--tags", default="", help="Comma-separated price tags for band filter (optional)")
    p.add_argument("--band-pct", type=float, default=3.5, help="Band half-width in percent around each tag")
    p.add_argument("--json", action="store_true", help="Print normalized snapshot summary as JSON")
    args = p.parse_args()

    session = NSESession()
    it: InstrumentType = args.type  # type: ignore[assignment]
    try:
        snap = session.fetch_option_chain(args.symbol, instrument_type=it, expiry=args.expiry)
    except Exception as e:
        logger.error("Fetch failed: %s", e)
        sys.exit(1)

    tags = parse_price_tags(args.tags) if args.tags else []
    if tags:
        band_df = snapshot_band_dataframe(snap, tags, args.band_pct)
    else:
        band_df = rows_to_dataframe(snap.rows)

    totals = aggregate_band_totals(band_df)
    out = {
        "symbol": snap.symbol,
        "instrument_type": snap.instrument_type,
        "expiry": snap.expiry,
        "underlying_value": snap.underlying_value,
        "strikes_in_chain": len(snap.rows),
        "strikes_in_band": len(band_df),
        "expiry_dates_head": snap.expiry_dates[:5],
        "band_totals": totals,
    }
    if args.json:
        print(json.dumps(out, indent=2, default=str))
    else:
        print(f"Symbol={snap.symbol} expiry={snap.expiry} LTP={snap.underlying_value}")
        print(f"Strikes in chain: {len(snap.rows)}  in band: {len(band_df)}")
        print(f"Band totals: CE_OI={totals['total_ce_oi']:.0f} PE_OI={totals['total_pe_oi']:.0f} PCR={totals['pcr_oi']}")


if __name__ == "__main__":
    main()
