from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
from pydantic import BaseModel, Field


class SignalThresholds(BaseModel):
    """Tunable thresholds for band-level OI + LTP heuristics."""

    min_lt_pct: float = Field(
        default=0.02,
        description="Minimum absolute underlying move (as fraction of LTP) to treat direction as meaningful.",
    )
    oi_change_pct_of_band: float = Field(
        default=0.005,
        description="Minimum |ΔOI| as fraction of current band OI to count as 'strong' OI move.",
    )
    min_oi_absolute: float = Field(
        default=500.0,
        description="Floor for OI change magnitude (contracts) to reduce noise.",
    )
    lookback_polls: int = Field(
        default=4,
        ge=2,
        description="Number of polls to compare for window deltas (smoothing).",
    )
    tag_proximity_pct: float = Field(
        default=0.004,
        description="How close LTP must be to a tag (fraction) for 'at level' false-break context.",
    )


@dataclass
class SignalResult:
    headline: str
    lean: str
    evidence: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)


def _nan_safe(v: float) -> float:
    if v != v:  # NaN
        return 0.0
    return float(v)


def compute_window_metrics(
    series: pd.DataFrame,
    *,
    lookback: int,
    tags: list[float],
) -> dict[str, float]:
    """Compute dLTP, dCE, dPE, dPCR over last `lookback` rows."""
    if series.empty or len(series) < 2:
        return {}
    s = series.tail(max(lookback, 2)).copy()
    ltp0 = s["ltp"].iloc[0]
    ltp1 = s["ltp"].iloc[-1]
    ce0 = float(s["total_ce_oi"].iloc[0])
    ce1 = float(s["total_ce_oi"].iloc[-1])
    pe0 = float(s["total_pe_oi"].iloc[0])
    pe1 = float(s["total_pe_oi"].iloc[-1])
    pcr0 = s["pcr_oi"].iloc[0]
    pcr1 = s["pcr_oi"].iloc[-1]

    dltp = float(ltp1 - ltp0) if ltp0 == ltp0 and ltp1 == ltp1 else 0.0
    lt_mid = float(ltp1) if ltp1 == ltp1 else 0.0
    lt_pct = abs(dltp / lt_mid) if lt_mid else 0.0

    dce = ce1 - ce0
    dpe = pe1 - pe0

    dpcr = 0.0
    if pcr0 == pcr0 and pcr1 == pcr1:
        dpcr = float(pcr1 - pcr0)

    near_tag = 0.0
    if tags and lt_mid > 0:
        near_tag = min(abs(lt_mid - t) / lt_mid for t in tags)

    return {
        "ltp": lt_mid,
        "dltp": dltp,
        "lt_pct_move": lt_pct,
        "dce_oi": dce,
        "dpe_oi": dpe,
        "pcr": float(pcr1) if pcr1 == pcr1 else float("nan"),
        "dpcr": dpcr,
        "total_ce_oi": ce1,
        "total_pe_oi": pe1,
        "nearest_tag_rel_dist": near_tag,
    }


def evaluate_signals(
    series: pd.DataFrame,
    tags: list[float],
    thresholds: SignalThresholds | None = None,
) -> SignalResult:
    th = thresholds or SignalThresholds()
    s = series.copy()
    if "ltp" in s.columns:
        s["ltp"] = pd.to_numeric(s["ltp"], errors="coerce").ffill()
    metrics = compute_window_metrics(s, lookback=th.lookback_polls, tags=tags)
    if not metrics:
        return SignalResult(
            headline="Insufficient data",
            lean="unclear",
            evidence=["Need at least two polls in this session to compute changes."],
        )

    lt_pct = metrics["lt_pct_move"]
    dltp = metrics["dltp"]
    dce = metrics["dce_oi"]
    dpe = metrics["dpe_oi"]
    ce_base = max(metrics["total_ce_oi"], 1.0)
    pe_base = max(metrics["total_pe_oi"], 1.0)

    strong_ce = abs(dce) >= max(th.min_oi_absolute, th.oi_change_pct_of_band * ce_base)
    strong_pe = abs(dpe) >= max(th.min_oi_absolute, th.oi_change_pct_of_band * pe_base)
    meaningful_lt = lt_pct >= th.min_lt_pct

    near_any_tag = metrics["nearest_tag_rel_dist"] <= th.tag_proximity_pct

    evidence: list[str] = []
    headline = "Mixed / unclear positioning"
    lean = "unclear"

    # False / weak resistance: up move without call buildup (or calls falling)
    if meaningful_lt and dltp > 0 and dce <= 0 and near_any_tag:
        headline = "Possible weak / false resistance (watch)"
        lean = "lean_bullish_continuation"
        evidence.append("Price moved up while band call OI did not build (or fell).")
        evidence.append("Near a tagged level — sometimes associated with short covering or lack of new call writing.")
    # False / weak support: down move without put buildup
    elif meaningful_lt and dltp < 0 and dpe <= 0 and near_any_tag:
        headline = "Possible weak / false support (watch)"
        lean = "lean_bearish_continuation"
        evidence.append("Price moved down while band put OI did not build (or fell).")
        evidence.append("Near a tagged level — may indicate put unwinding or weak defense.")
    # Resistance context: rising + call OI up
    elif meaningful_lt and dltp > 0 and dce > 0 and strong_ce:
        headline = "Possible resistance buildup in band"
        lean = "watch_resistance"
        evidence.append("Price rising with increasing call OI in the band (overhead inventory narrative).")
    # Support context: falling + put OI up
    elif meaningful_lt and dltp < 0 and dpe > 0 and strong_pe:
        headline = "Possible support buildup in band"
        lean = "watch_support"
        evidence.append("Price falling with increasing put OI in the band (floor inventory narrative).")
    else:
        if not meaningful_lt:
            evidence.append("Underlying move in the window is small vs threshold — directional read is weak.")
        if not strong_ce and not strong_pe:
            evidence.append("OI changes in the band are small vs thresholds — positioning shift not pronounced.")
        evidence.append("No single dominant band-level OI + price story; treat as unclear.")

    metrics_out = {k: _nan_safe(v) if isinstance(v, float) else float(v) for k, v in metrics.items()}
    return SignalResult(headline=headline, lean=lean, evidence=evidence, metrics=metrics_out)
