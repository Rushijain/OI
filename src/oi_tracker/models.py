from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


InstrumentType = Literal["Equity", "Indices"]


class StrikeRow(BaseModel):
    strike: float
    ce_oi: int = 0
    pe_oi: int = 0
    ce_volume: int = 0
    pe_volume: int = 0
    ce_iv: float | None = None
    pe_iv: float | None = None


class OptionChainSnapshot(BaseModel):
    symbol: str
    instrument_type: InstrumentType
    expiry: str
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    underlying_value: float | None = None
    rows: list[StrikeRow] = Field(default_factory=list)
    expiry_dates: list[str] = Field(default_factory=list)
    raw_symbol: str | None = None
