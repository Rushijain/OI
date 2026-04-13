from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh

from oi_tracker.aggregation import (
    aggregate_band_totals,
    parse_price_tags,
    snapshot_band_dataframe,
)
from oi_tracker.models import InstrumentType, StrikeRow
from oi_tracker.nse_client import NSESession
from oi_tracker.signals import SignalResult, SignalThresholds, evaluate_signals
from oi_tracker.storage import SnapshotStore
from oi_tracker.watchlist_store import load_watchlist, save_watchlist

logger = logging.getLogger(__name__)

DEFAULT_DB = Path("data") / "snapshots.db"
WATCHLIST_PATH = Path("data") / "watchlist.json"
MAX_WATCHES = 5


@dataclass
class WatchConfig:
    id: str
    symbol: str = ""
    instrument_type: InstrumentType = "Equity"
    tags_text: str = ""
    band_pct: float = 3.5
    expiry: str = ""
    enabled: bool = True


def _new_watch() -> WatchConfig:
    return WatchConfig(id=uuid4().hex[:8], symbol="")


def _coerce_watch(data: dict) -> WatchConfig:
    return WatchConfig(
        id=str(data.get("id") or uuid4().hex[:8]),
        symbol=str(data.get("symbol") or "").upper(),
        instrument_type="Indices" if str(data.get("instrument_type")) == "Indices" else "Equity",
        tags_text=str(data.get("tags_text") or ""),
        band_pct=float(data.get("band_pct") or 3.5),
        expiry=str(data.get("expiry") or ""),
        enabled=bool(data.get("enabled", True)),
    )


def _watch_to_dict(w: WatchConfig) -> dict:
    return asdict(w)


def _get_store() -> SnapshotStore:
    path = Path(st.session_state.get("db_path", str(DEFAULT_DB)))
    return SnapshotStore(path)


def _get_nse() -> NSESession:
    if "nse" not in st.session_state:
        st.session_state.nse = NSESession()
    return st.session_state.nse


def _df_to_strike_rows(df: pd.DataFrame) -> list[StrikeRow]:
    if df.empty:
        return []
    rows: list[StrikeRow] = []
    for rec in df.to_dict("records"):
        rows.append(StrikeRow.model_validate(rec))
    return rows


def _ensure_state() -> None:
    if "watchlist_loaded" not in st.session_state:
        loaded = [_coerce_watch(x) for x in load_watchlist(WATCHLIST_PATH)]
        st.session_state.watches = loaded[:MAX_WATCHES] if loaded else [_new_watch()]
        st.session_state.watch_runtime = {}
        st.session_state.watchlist_loaded = True
    if "auto_poll" not in st.session_state:
        st.session_state.auto_poll = False
    if "poll_iv" not in st.session_state:
        st.session_state.poll_iv = 60
    if "poll_gap_sec" not in st.session_state:
        st.session_state.poll_gap_sec = 2.0
    if "db_path" not in st.session_state:
        st.session_state.db_path = str(DEFAULT_DB)
    if "global_error" not in st.session_state:
        st.session_state.global_error = ""
    if "pending_delete_watch_id" not in st.session_state:
        st.session_state.pending_delete_watch_id = None


def _poll_watch(watch: WatchConfig, store: SnapshotStore, nse: NSESession) -> None:
    symbol = watch.symbol.strip().upper()
    if not symbol or not watch.enabled:
        return
    try:
        expiry = watch.expiry.strip() or None
        snap = nse.fetch_option_chain(symbol, instrument_type=watch.instrument_type, expiry=expiry)
        tags = parse_price_tags(watch.tags_text)
        note = ""
        if not tags and snap.underlying_value:
            tags = [float(snap.underlying_value)]
            note = "No tags provided; using LTP as band anchor."
        if not tags:
            raise RuntimeError("Missing tags and underlying value; cannot build strike band.")
        band_df = snapshot_band_dataframe(snap, tags, float(watch.band_pct))
        totals = aggregate_band_totals(band_df)
        rows = _df_to_strike_rows(band_df)
        store.write_snapshot(
            snap,
            rows,
            band_pct=float(watch.band_pct),
            tags=tags,
            band_totals=totals,
        )
        runtime = st.session_state.watch_runtime.setdefault(watch.id, {})
        runtime["error"] = ""
        runtime["note"] = note
        runtime["symbol"] = snap.symbol
        runtime["expiry"] = snap.expiry
        runtime["ltp"] = snap.underlying_value
        runtime["fetched_at"] = snap.fetched_at.isoformat()
        runtime["expiry_options"] = snap.expiry_dates
        if not watch.expiry and snap.expiry:
            watch.expiry = snap.expiry
    except Exception as e:
        logger.exception("Poll failed for %s", symbol)
        runtime = st.session_state.watch_runtime.setdefault(watch.id, {})
        runtime["error"] = str(e)


def _poll_all_watches() -> None:
    store = _get_store()
    nse = _get_nse()
    active = [w for w in st.session_state.watches if w.enabled and w.symbol.strip()]
    if not active:
        st.session_state.global_error = "Add at least one enabled stock."
        return
    st.session_state.global_error = ""
    for idx, watch in enumerate(active):
        _poll_watch(watch, store, nse)
        if idx < len(active) - 1:
            time.sleep(float(st.session_state.poll_gap_sec))


def _render_signal(sig: SignalResult) -> None:
    st.subheader("Scenario (heuristic)")
    st.write(f"**{sig.headline}**")
    st.caption(f"Lean: `{sig.lean}` — not a forecast; see Methodology below.")
    for line in sig.evidence:
        st.markdown(f"- {line}")
    if sig.metrics:
        with st.expander("Window metrics"):
            st.json({k: round(v, 6) if isinstance(v, float) else v for k, v in sig.metrics.items()})


def _writer_flow_text(delta: float, side: str) -> str:
    if delta > 0:
        return f"{side} writers coming (+{int(delta)})"
    if delta < 0:
        return f"{side} writers leaving ({int(delta)})"
    return f"{side} writers flat (0)"


def _top_strike_move(df: pd.DataFrame, col: str, largest: bool) -> str:
    if df.empty or col not in df.columns:
        return "—"
    row = df.nlargest(1, col).iloc[0] if largest else df.nsmallest(1, col).iloc[0]
    val = int(row[col])
    if largest and val <= 0:
        return "—"
    if not largest and val >= 0:
        return "—"
    return f"{row['strike']:.1f} ({val:+d})"


def _build_writer_flow_table(sd: pd.DataFrame) -> pd.DataFrame:
    flow = sd.copy()
    flow["call_writer_flow"] = flow["dce_oi"].apply(lambda x: _writer_flow_text(x, "Call"))
    flow["put_writer_flow"] = flow["dpe_oi"].apply(lambda x: _writer_flow_text(x, "Put"))
    flow["total_writer_change"] = flow["dce_oi"] + flow["dpe_oi"]
    flow["abs_total_change"] = flow["total_writer_change"].abs()
    flow = flow.sort_values(["abs_total_change", "strike"], ascending=[False, True]).drop(columns=["abs_total_change"])
    return flow[
        [
            "strike",
            "dce_oi",
            "call_writer_flow",
            "ce_oi",
            "dpe_oi",
            "put_writer_flow",
            "pe_oi",
            "total_writer_change",
            "ce_volume",
            "pe_volume",
        ]
    ]


@st.dialog("Remove stock?")
def _delete_watch_dialog() -> None:
    wid = st.session_state.get("pending_delete_watch_id")
    if not wid:
        return
    watches: list[WatchConfig] = st.session_state.get("watches") or []
    watch = next((w for w in watches if w.id == wid), None)
    sym = (watch.symbol.strip() if watch else "") or "(unsaved)"
    st.markdown(f"Remove **{sym}** from your watchlist?")
    st.caption(
        "This removes the saved watch settings only. Existing rows in your SQLite file for this symbol are not deleted."
    )
    c1, c2 = st.columns(2)
    if c1.button("Delete", type="primary", key="dlg_delete_watch_confirm"):
        st.session_state.watches = [w for w in watches if w.id != wid]
        rt = st.session_state.get("watch_runtime")
        if isinstance(rt, dict) and wid in rt:
            del rt[wid]
        st.session_state.pending_delete_watch_id = None
        save_watchlist(WATCHLIST_PATH, [_watch_to_dict(w) for w in st.session_state.watches])
        st.rerun()
    if c2.button("Cancel", key="dlg_delete_watch_cancel"):
        st.session_state.pending_delete_watch_id = None
        st.rerun()


def main() -> None:
    st.set_page_config(page_title="Bitti-Jainu OI", layout="wide")
    st.title("Bitti-Jainu OI")

    _ensure_state()
    watches: list[WatchConfig] = st.session_state.watches

    with st.sidebar:
        st.header("Watchlist (max 5)")
        for idx, watch in enumerate(watches):
            sym_key = f"sym_{watch.id}"
            raw_sym = st.session_state.get(sym_key, watch.symbol or "")
            if isinstance(raw_sym, str):
                sym_display = raw_sym.strip().upper() or "New"
            else:
                sym_display = (watch.symbol or "").strip().upper() or "New"
            h1, h2 = st.columns([5, 2], gap="small")
            h1.markdown(f"**Stock {idx + 1}: {sym_display}**")
            with h2:
                if st.button(
                    "",
                    key=f"rm_{watch.id}",
                    help="Remove this stock (confirm in dialog)",
                    use_container_width=True,
                    type="secondary",
                    icon=":material/delete:",
                    width="stretch",
                ):
                    st.session_state.pending_delete_watch_id = watch.id
            with st.expander("Settings", expanded=idx == 0):
                watch.symbol = st.text_input("Symbol", value=watch.symbol, key=f"sym_{watch.id}").strip().upper()
                watch.enabled = st.toggle("Enabled", value=watch.enabled, key=f"en_{watch.id}")
                it_ix = 1 if watch.instrument_type == "Indices" else 0
                watch.instrument_type = st.selectbox(
                    "Instrument",
                    ("Equity", "Indices"),
                    index=it_ix,
                    key=f"it_{watch.id}",
                )
                watch.tags_text = st.text_area(
                    "Base strike / tags (comma or newline)",
                    value=watch.tags_text,
                    height=70,
                    key=f"tags_{watch.id}",
                )
                watch.band_pct = float(
                    st.number_input("Band ± %", 0.5, 20.0, float(watch.band_pct), 0.5, key=f"band_{watch.id}")
                )
                runtime = st.session_state.watch_runtime.get(watch.id, {})
                exp_opts = runtime.get("expiry_options") or []
                if exp_opts:
                    opts = list(exp_opts)
                    default_ix = opts.index(watch.expiry) if watch.expiry in opts else 0
                    watch.expiry = st.selectbox("Expiry", opts, index=default_ix, key=f"exp_sel_{watch.id}")
                else:
                    watch.expiry = st.text_input(
                        "Expiry (optional)",
                        value=watch.expiry,
                        key=f"exp_{watch.id}",
                    ).strip()
        if st.session_state.get("pending_delete_watch_id"):
            _delete_watch_dialog()

        if st.button("Add stock", disabled=len(watches) >= MAX_WATCHES):
            st.session_state.watches.append(_new_watch())
            st.rerun()

        st.divider()
        st.header("Polling")
        st.session_state.poll_iv = st.number_input("Auto-poll interval (seconds)", 30, 300, int(st.session_state.poll_iv), 10)
        st.session_state.poll_gap_sec = st.number_input("Gap between stocks (seconds)", 0.5, 5.0, float(st.session_state.poll_gap_sec), 0.5)
        st.session_state.auto_poll = st.toggle("Auto-poll", value=st.session_state.auto_poll)
        st.session_state.db_path = st.text_input("SQLite path", value=st.session_state.db_path)

        if st.button("Fetch all now"):
            _poll_all_watches()
            save_watchlist(WATCHLIST_PATH, [_watch_to_dict(w) for w in st.session_state.watches])
            st.rerun()

        if st.button("Reset NSE session (on 403 / cookie issues)"):
            st.session_state.pop("nse", None)
            st.success("Session cleared; next fetch will re-prime cookies.")

        with st.expander("Signal thresholds"):
            st.caption("Tune heuristics (stored for this browser session).")
            if "th_min_lt" not in st.session_state:
                st.session_state.th_min_lt = 0.02
            if "th_oi_pct" not in st.session_state:
                st.session_state.th_oi_pct = 0.005
            if "th_oi_abs" not in st.session_state:
                st.session_state.th_oi_abs = 500.0
            if "th_lb" not in st.session_state:
                st.session_state.th_lb = 4
            if "th_tag" not in st.session_state:
                st.session_state.th_tag = 0.004
            st.session_state.th_min_lt = st.number_input("min_lt_pct", 0.001, 0.1, st.session_state.th_min_lt, 0.001)
            st.session_state.th_oi_pct = st.number_input("oi_change_pct_of_band", 0.0001, 0.05, st.session_state.th_oi_pct, 0.0001)
            st.session_state.th_oi_abs = st.number_input("min_oi_absolute", 0.0, 1e6, st.session_state.th_oi_abs, 50.0)
            st.session_state.th_lb = st.number_input("lookback_polls", 2, 20, int(st.session_state.th_lb), 1)
            st.session_state.th_tag = st.number_input("tag_proximity_pct", 0.0001, 0.02, st.session_state.th_tag, 0.0005)

        with st.expander("Methodology"):
            st.markdown(
                """
**Band metrics:** For each stock, each poll sums CE/PE OI for strikes within ±band% of any tag (union).

**Scenario rules (optional panel):** Compare first vs last row in a lookback window:
- **Resistance buildup:** price up + materially higher call OI in the band.
- **Support buildup:** price down + materially higher put OI in the band.
- **Weak / false resistance (watch):** price up near a tag while call OI does not build or falls.
- **Weak / false support (watch):** price down near a tag while put OI does not build or falls.
- Otherwise **unclear**.

Writers coming/leaving = shorthand from OI delta; exchange does not label participant side in this feed.
"""
            )

    save_watchlist(WATCHLIST_PATH, [_watch_to_dict(w) for w in st.session_state.watches])

    if st.session_state.auto_poll:
        count = st_autorefresh(interval=int(st.session_state.poll_iv) * 1000, key="oi_autorefresh")
        last = st.session_state.get("last_auto_count")
        if last is None or count != last:
            st.session_state.last_auto_count = count
            _poll_all_watches()

    if st.session_state.global_error:
        st.error(st.session_state.global_error)

    enabled_watches = [w for w in st.session_state.watches if w.enabled and w.symbol.strip()]
    if not enabled_watches:
        st.info("Add and enable at least one stock in the sidebar.")
        return

    for watch in enabled_watches:
        runtime = st.session_state.watch_runtime.get(watch.id, {})
        symbol = runtime.get("symbol") or watch.symbol
        expiry = runtime.get("expiry") or watch.expiry
        ltp = runtime.get("ltp")
        err = runtime.get("error") or ""
        note = runtime.get("note") or ""
        st.subheader(f"{symbol} ({watch.instrument_type})")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Symbol", symbol or "—")
        c2.metric("Expiry", expiry or "—")
        c3.metric("Underlying", f"{ltp:.2f}" if isinstance(ltp, (int, float)) else "—")
        c4.metric("Status", "Error" if err else "OK", delta=err[:80] if err else None)
        if note:
            st.info(note)
        if err and not st.session_state.auto_poll:
            st.error(err)
        if not symbol or not expiry:
            st.caption("Waiting for first successful fetch for this stock.")
            st.divider()
            continue

        store = _get_store()
        series = store.fetch_polls_series(symbol, expiry, limit=500)
        if not series.empty:
            sd = store.strikes_with_deltas(symbol, expiry)
            st.caption("Writer flow by strike (latest change vs previous poll)")
            if not sd.empty:
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Call writers coming most", _top_strike_move(sd, "dce_oi", largest=True))
                m2.metric("Call writers leaving most", _top_strike_move(sd, "dce_oi", largest=False))
                m3.metric("Put writers coming most", _top_strike_move(sd, "dpe_oi", largest=True))
                m4.metric("Put writers leaving most", _top_strike_move(sd, "dpe_oi", largest=False))
                st.dataframe(_build_writer_flow_table(sd), use_container_width=True)
            else:
                st.caption("No strike rows for latest poll.")

            tags = parse_price_tags(watch.tags_text)
            if not tags and isinstance(ltp, (int, float)):
                tags = [float(ltp)]
            th = SignalThresholds(
                min_lt_pct=float(st.session_state.th_min_lt),
                oi_change_pct_of_band=float(st.session_state.th_oi_pct),
                min_oi_absolute=float(st.session_state.th_oi_abs),
                lookback_polls=int(st.session_state.th_lb),
                tag_proximity_pct=float(st.session_state.th_tag),
            )
            sig = evaluate_signals(series, tags, th)
            with st.expander("Scenario (optional heuristic)", expanded=False):
                _render_signal(sig)

            exp_path = Path("exports") / f"{symbol}_{expiry.replace(' ', '_')}_polls.csv"
            if st.button(f"Export last 1h polls ({symbol})", key=f"exp_{watch.id}"):
                n = store.export_recent_csv(symbol, expiry, 1.0, exp_path)
                st.success(f"Wrote {n} rows to {exp_path.resolve()}")
        else:
            st.caption("No polls in DB yet for this symbol/expiry — click **Fetch all now**.")
        st.divider()

    st.caption("Repository layout: `src/oi_tracker/` — run with `streamlit run src/oi_tracker/app.py` from project root.")


if __name__ == "__main__":
    main()
