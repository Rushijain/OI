from __future__ import annotations

import pandas as pd

from oi_tracker.models import OptionChainSnapshot, StrikeRow


def rows_to_dataframe(rows: list[StrikeRow]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(
            columns=[
                "strike",
                "ce_oi",
                "pe_oi",
                "ce_volume",
                "pe_volume",
                "ce_iv",
                "pe_iv",
            ]
        )
    return pd.DataFrame([r.model_dump() for r in rows])


def strikes_in_band(
    df: pd.DataFrame,
    tags: list[float],
    band_pct: float,
) -> pd.DataFrame:
    """Return rows whose strike falls within band_pct (e.g. 3.5 = 3.5%) of any tag."""
    if df.empty or not tags:
        return df.iloc[0:0].copy()
    band = band_pct / 100.0
    mask = pd.Series(False, index=df.index)
    for tag in tags:
        if tag == 0:
            continue
        low = abs(tag) * (1.0 - band)
        high = abs(tag) * (1.0 + band)
        mask = mask | ((df["strike"] >= low) & (df["strike"] <= high))
    return df.loc[mask].copy()


def aggregate_band_totals(df: pd.DataFrame) -> dict[str, float]:
    if df.empty:
        return {
            "total_ce_oi": 0.0,
            "total_pe_oi": 0.0,
            "total_ce_volume": 0.0,
            "total_pe_volume": 0.0,
            "pcr_oi": float("nan"),
        }
    tce = float(df["ce_oi"].sum())
    tpe = float(df["pe_oi"].sum())
    pcr = tpe / tce if tce > 0 else float("nan")
    return {
        "total_ce_oi": tce,
        "total_pe_oi": tpe,
        "total_ce_volume": float(df["ce_volume"].sum()),
        "total_pe_volume": float(df["pe_volume"].sum()),
        "pcr_oi": pcr,
    }


def snapshot_band_dataframe(
    snap: OptionChainSnapshot,
    tags: list[float],
    band_pct: float,
) -> pd.DataFrame:
    df = rows_to_dataframe(snap.rows)
    return strikes_in_band(df, tags, band_pct)


def parse_price_tags(text: str) -> list[float]:
    """Parse comma or newline separated price tags."""
    out: list[float] = []
    for part in text.replace("\n", ",").split(","):
        p = part.strip()
        if not p:
            continue
        try:
            out.append(float(p))
        except ValueError:
            continue
    return out
