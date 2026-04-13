from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

from oi_tracker.models import InstrumentType, OptionChainSnapshot, StrikeRow

logger = logging.getLogger(__name__)

NSE_HOME = "https://www.nseindia.com"
OPTION_CHAIN_V3 = f"{NSE_HOME}/api/option-chain-v3"
OPTION_CHAIN_EQUITY = f"{NSE_HOME}/api/option-chain-equities"
OPTION_CHAIN_INDICES = f"{NSE_HOME}/api/option-chain-indices"
OPTION_CHAIN_CONTRACT_INFO = f"{NSE_HOME}/api/option-chain-contract-info"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Referer": f"{NSE_HOME}/option-chain",
}


def _safe_int(v: Any) -> int:
    if v is None:
        return 0
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _safe_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _parse_strike_row(row: dict[str, Any]) -> StrikeRow | None:
    sp = row.get("strikePrice")
    if sp is None:
        return None
    try:
        strike = float(sp)
    except (TypeError, ValueError):
        return None
    ce = row.get("CE") or {}
    pe = row.get("PE") or {}
    return StrikeRow(
        strike=strike,
        ce_oi=_safe_int(ce.get("openInterest")),
        pe_oi=_safe_int(pe.get("openInterest")),
        ce_volume=_safe_int(ce.get("totalTradedVolume")),
        pe_volume=_safe_int(pe.get("totalTradedVolume")),
        ce_iv=_safe_float(ce.get("impliedVolatility")),
        pe_iv=_safe_float(pe.get("impliedVolatility")),
    )


def parse_option_chain_json(
    payload: dict[str, Any],
    *,
    symbol: str,
    instrument_type: InstrumentType,
    expiry: str | None = None,
) -> OptionChainSnapshot:
    records = payload.get("records") or {}
    data = records.get("data") or []
    expiry_dates = list(records.get("expiryDates") or [])
    underlying = _safe_float(records.get("underlyingValue"))

    rows: list[StrikeRow] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        parsed = _parse_strike_row(item)
        if parsed is not None:
            rows.append(parsed)

    chosen_expiry = expiry or (expiry_dates[0] if expiry_dates else "")
    return OptionChainSnapshot(
        symbol=symbol.upper(),
        instrument_type=instrument_type,
        expiry=chosen_expiry,
        underlying_value=underlying,
        rows=sorted(rows, key=lambda r: r.strike),
        expiry_dates=expiry_dates,
    )


def _payload_has_records(payload: dict[str, Any]) -> bool:
    records = payload.get("records")
    if not isinstance(records, dict):
        return False
    data = records.get("data")
    return isinstance(data, list) and len(data) > 0


def _json_from_response(resp: requests.Response) -> dict[str, Any]:
    """Parse JSON defensively against occasional NSE prefix/noise."""
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            return payload
    except ValueError:
        pass
    text = resp.text.strip()
    # Some endpoints occasionally prepend anti-XSSI guards.
    for prefix in (")]}',", "while(1);", "for(;;);"):
        if text.startswith(prefix):
            text = text[len(prefix) :].lstrip()
            break
    try:
        import json

        payload = json.loads(text)
    except ValueError as e:
        snippet = text[:120].replace("\n", "\\n")
        raise ValueError(f"Invalid JSON payload head={snippet!r}") from e
    if not isinstance(payload, dict):
        raise ValueError("JSON payload is not an object")
    return payload


class NSESession:
    """Session with cookie priming and retries for NSE option chain."""

    def __init__(
        self,
        *,
        max_retries: int = 4,
        base_backoff_sec: float = 1.5,
    ) -> None:
        self._session = requests.Session()
        self._session.headers.update(DEFAULT_HEADERS)
        self._max_retries = max_retries
        self._base_backoff = base_backoff_sec
        self._primed = False
        self._prime_urls = (
            f"{NSE_HOME}/option-chain",
            NSE_HOME,
            f"{NSE_HOME}/api/marketStatus",
        )

    def prime(self) -> None:
        if self._primed:
            return
        last_status: int | None = None
        last_exc: Exception | None = None
        for url in self._prime_urls:
            try:
                r = self._session.get(url, timeout=30)
                last_status = r.status_code
                if r.status_code < 400:
                    self._primed = True
                    return
            except requests.RequestException as e:
                last_exc = e
        if last_exc:
            raise RuntimeError(f"NSE prime failed ({last_exc})") from last_exc
        raise RuntimeError(f"NSE prime failed with status {last_status}")

    def refresh_session(self) -> None:
        self._session = requests.Session()
        self._session.headers.update(DEFAULT_HEADERS)
        self._primed = False

    def _fetch_expiry_dates(self, symbol: str) -> list[str]:
        resp = self._session.get(
            OPTION_CHAIN_CONTRACT_INFO,
            params={"symbol": symbol},
            timeout=30,
        )
        resp.raise_for_status()
        payload = _json_from_response(resp)
        expiries = payload.get("expiryDates")
        if isinstance(expiries, list):
            return [str(x) for x in expiries if x]
        return []

    def fetch_option_chain(
        self,
        symbol: str,
        *,
        instrument_type: InstrumentType = "Equity",
        expiry: str | None = None,
    ) -> OptionChainSnapshot:
        sym = symbol.upper().strip()
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                if not self._primed:
                    try:
                        self.prime()
                    except Exception as e:
                        # In some environments NSE blocks warmup pages but API can still succeed.
                        logger.warning("NSE prime attempt failed: %s", e)
                expiry_dates = self._fetch_expiry_dates(sym)
                chosen_expiry = expiry
                if expiry_dates:
                    if not chosen_expiry or chosen_expiry not in expiry_dates:
                        chosen_expiry = expiry_dates[0]
                params: dict[str, str] = {"symbol": sym}
                if instrument_type:
                    params["type"] = instrument_type
                if chosen_expiry:
                    params["expiry"] = chosen_expiry
                fallback_urls: list[tuple[str, dict[str, str]]] = [(OPTION_CHAIN_V3, params)]
                if instrument_type == "Indices":
                    fallback_urls.append((OPTION_CHAIN_INDICES, {"symbol": sym}))
                else:
                    fallback_urls.append((OPTION_CHAIN_EQUITY, {"symbol": sym}))
                for url, qparams in fallback_urls:
                    resp = self._session.get(url, params=qparams, timeout=45)
                    if resp.status_code in (401, 403, 502, 503):
                        logger.warning(
                            "NSE status %s on %s, refreshing session (attempt %s)",
                            resp.status_code,
                            url,
                            attempt,
                        )
                        self.refresh_session()
                        break
                    resp.raise_for_status()
                    payload = _json_from_response(resp)
                    if not _payload_has_records(payload):
                        logger.warning("NSE payload empty on %s for symbol=%s", url, sym)
                        continue
                    snap = parse_option_chain_json(
                        payload,
                        symbol=sym,
                        instrument_type=instrument_type,
                        expiry=chosen_expiry,
                    )
                    if chosen_expiry and snap.expiry and chosen_expiry not in snap.expiry_dates and snap.expiry_dates:
                        # API may still return data; keep requested expiry label for storage
                        snap = snap.model_copy(update={"expiry": chosen_expiry})
                    elif chosen_expiry:
                        snap = snap.model_copy(update={"expiry": chosen_expiry})
                    return snap
                else:
                    # Loop exhausted with non-fatal empty payloads.
                    raise RuntimeError(f"NSE returned empty option-chain payload for symbol={sym}")
                sleep_s = self._base_backoff * (2**attempt) + random.uniform(0, 0.5)
                time.sleep(sleep_s)
                continue
            except (requests.RequestException, ValueError, KeyError) as e:
                last_exc = e
                logger.warning("NSE fetch failed attempt %s: %s", attempt, e)
                self.refresh_session()
                sleep_s = self._base_backoff * (2**attempt) + random.uniform(0, 0.5)
                time.sleep(sleep_s)
            except RuntimeError as e:
                last_exc = e
                logger.warning("NSE fetch runtime failure attempt %s: %s", attempt, e)
                self.refresh_session()
                sleep_s = self._base_backoff * (2**attempt) + random.uniform(0, 0.5)
                time.sleep(sleep_s)

        raise RuntimeError(f"NSE option chain fetch failed after {self._max_retries} attempts") from last_exc
