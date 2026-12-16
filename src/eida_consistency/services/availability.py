"""EIDA availability (text spans).

Supports payload in text format, multiple variants:
- 8 fields: Net Sta Loc Cha Qual SampleRate Start End
- 7 fields: Net Sta Loc Cha SampleRate Start End
- 6 fields: Net Sta Cha SampleRate Start End
- 5 fields: Net Sta Cha Start End

Example:
#Network Station Location Channel Quality SampleRate Earliest Latest
HL       ACHA    --      HHZ     D       100.0      2011-01-18T00:00:00Z 2011-01-19T00:00:00Z

Requests are sent with User-Agent = "eida-consistency" to help node operators identify traffic.

Functions:
- check_availability_query() → check if a specific [start,end] is covered.
- get_availability_spans() → fetch all spans for a channel in one request.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import requests

from eida_consistency.core.consistency import is_unanswered
from eida_consistency.utils.constants import USER_AGENT

logger = logging.getLogger(__name__)


def _parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _parse_text_availability(text: str) -> list[dict[str, Any]]:
    """Parse text format availability response into spans with schema detection."""
    spans: list[dict[str, Any]] = []
    lines = [ln for ln in text.strip().splitlines() if ln and not ln.startswith("#")]
    if not lines:
        return spans

    # Detect schema from first valid line
    schema_len = len(lines[0].split())
    logger.debug(f"[availability] Detected schema with {schema_len} fields")

    for line in lines:
        parts = line.split()
        if len(parts) != schema_len:
            logger.debug(f"[availability] Skipping inconsistent line: {line}")
            continue

        try:
            net, sta = parts[0], parts[1]
            start, end = parts[-2], parts[-1]

            # Validate timestamps
            _ = _parse_iso(start)
            _ = _parse_iso(end)

            loc, cha, qual, sr = "", None, None, None
            if schema_len == 8:
                # Net Sta Loc Cha Qual SR Start End
                loc, cha, qual, sr = parts[2], parts[3], parts[4], parts[5]
            elif schema_len == 7:
                # Net Sta Loc Cha SR Start End
                loc, cha, sr = parts[2], parts[3], parts[4]
            elif schema_len == 6:
                # Net Sta Cha SR Start End
                cha, sr = parts[2], parts[3]
            elif schema_len == 5:
                # Net Sta Cha Start End
                cha = parts[2]

            spans.append({
                "network": net,
                "station": sta,
                "location": "" if loc in ("--", "*") else loc,
                "channel": cha,
                "quality": qual,
                "samplerate": sr,
                "start": start,
                "end": end,
            })
        except (ValueError, IndexError) as e:
            logger.debug(f"[availability] Failed to parse line: {line} ({e})")
            continue

    return spans


def _availability_request(
    base_url: str,
    network: str,
    station: str,
    channel: str,
    starttime: str,
    endtime: str,
    location: str,
):
    """GET availability with includerestricted=FALSE; retry without it on HTTP 400.

    Restricted data is hidden by default so it isn't falsely flagged as
    inconsistent. Some nodes reject the parameter (HTTP 400) or require a
    specific casing; if the first request 400s we drop the parameter and retry
    once so those nodes still work. Returns (response, url).
    """
    base = (
        f"{base_url}availability/1/query?"
        f"network={network}&station={station}&location={location}&channel={channel}"
        f"&start={starttime}&end={endtime}&format=text&merge=quality,overlap"
    )
    url = base + "&includerestricted=FALSE"
    resp = requests.get(url, timeout=300, headers={"User-Agent": USER_AGENT})
    if resp.status_code == 400:
        logger.debug("[availability] includerestricted rejected (HTTP 400); retrying without it")
        url = base
        resp = requests.get(url, timeout=300, headers={"User-Agent": USER_AGENT})
    return resp, url


def _failure_status(exc: Exception) -> int:
    """HTTP status behind a failed request, or 0 when no response arrived."""
    response = getattr(exc, "response", None)
    return response.status_code if response is not None else 0


def check_availability_query(
    base_url: str,
    network: str,
    station: str,
    channel: str,
    starttime: str,
    endtime: str,
    location: str = "*",
) -> dict[str, Any]:
    """Query availability for a specific [start,end] and check coverage."""
    url = ""
    try:
        resp, url = _availability_request(
            base_url, network, station, channel, starttime, endtime, location
        )
        logger.debug(f"Availability (query) URL: {url}")
        if resp.status_code == 204:
            return {"ok": False, "matched_span": None, "spans": [], "status": 204, "url": url}

        resp.raise_for_status()
        spans = _parse_text_availability(resp.text)
    except (requests.RequestException, ValueError) as e:
        logger.error(f"Failed to parse availability TXT ({url}): {e}")
        return {"ok": False, "matched_span": None, "spans": [], "status": _failure_status(e), "url": url}

    matched_span: dict[str, Any] | None = None
    ok = False

    try:
        e_start, e_end = _parse_iso(starttime), _parse_iso(endtime)
        for s in spans:
            try:
                s_start, s_end = _parse_iso(s["start"]), _parse_iso(s["end"])
            except (KeyError, ValueError) as e:
                logger.debug(f"[availability] Skipping malformed span {s}: {e}")
                continue
            if s_start <= e_start and s_end >= e_end:
                ok, matched_span = True, s
                break
    except ValueError as e:
        logger.warning(f"Failed to check coverage: {e}")

    return {"ok": ok, "matched_span": matched_span, "spans": spans, "status": resp.status_code, "url": url}


def get_availability_spans(
    base_url: str,
    network: str,
    station: str,
    channel: str,
    starttime: str,
    endtime: str,
    location: str = "*",
) -> list[dict[str, Any]] | None:
    """Fetch all spans for a channel in one request.

    Returns None, not [], when the service did not answer (timeout, 5xx, 429).
    """
    url = ""
    try:
        resp, url = _availability_request(
            base_url, network, station, channel, starttime, endtime, location
        )
        logger.debug(f"Availability (spans) URL: {url}")
        if resp.status_code == 204:
            return []

        resp.raise_for_status()
        spans = _parse_text_availability(resp.text)
        logger.debug(f"Fetched {len(spans)} spans for {network}.{station}.{channel}")
        return spans
    except (requests.RequestException, ValueError) as e:
        logger.error(f"Failed to parse availability TXT ({url}): {e}")
        return None if is_unanswered(_failure_status(e)) else []


def day_has_spans(
    base_url: str,
    network: str,
    station: str,
    channel: str,
    start: str,
    end: str,
    location: str = "*",
) -> dict[str, Any]:
    """Does availability report any span in [start, end)? Probe for orphan PSD.

    Unlike `get_availability_spans()`, a failed request is reported as such
    (`ok=False`) instead of collapsing to "no spans" — an orphan-PSD finding
    hinges on the difference between "the archive has nothing that day" and
    "we could not ask".
    """
    url = ""
    try:
        resp, url = _availability_request(
            base_url, network, station, channel, start, end, location
        )
        if resp.status_code == 204:
            return {"ok": True, "has_spans": False, "url": url}
        if resp.status_code >= 400:
            logger.warning(f"[availability] day probe HTTP {resp.status_code} ({url})")
            return {"ok": False, "has_spans": False, "url": url}
        resp.raise_for_status()
        return {"ok": True, "has_spans": bool(_parse_text_availability(resp.text)), "url": url}
    except (requests.RequestException, ValueError) as e:
        logger.warning(f"[availability] day probe failed ({url}): {e}")
        return {"ok": False, "has_spans": False, "url": url}


def check_availability(
    base_url: str,
    network: str,
    station: str,
    channel: str,
    starttime: str,
    endtime: str,
    return_url: bool = False,
) -> str | tuple[str, bool] | bool:
    result = check_availability_query(
        base_url, network, station, channel, starttime, endtime, location="*"
    )
    if return_url:
        return result["url"], bool(result["ok"])
    return bool(result["ok"])
