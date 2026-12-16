"""Pick random epochs and check availability coverage (returns location and matched span).

This module selects up to `epochs` unique (network, station, channel) items from the
candidate pool. For each channel, it queries /availability/1/query?format=json once for
the entire epoch-span (from StationXML). Then, within that span, it picks random test
epochs of length `duration` seconds.

Return value:
    results, stats

results = [
      (
        availability_url,    # the availability request URL (full epoch-span)
        availability_ok,     # True/False depending on slice coverage
        epoch_start_iso,     # slice start
        epoch_end_iso,       # slice end
        location_exact,      # location code (from matched span or StationXML)
        matched_span,        # the span dict that covered the slice (or None)
        spans,               # all availability spans returned for the slice
        availability_status, # HTTP status from the availability query
        channel_epoch_end    # the sampled epoch's own end, or None if still open
      ),
      ...
]

stats = {
    "candidates_requested": epochs,
    "candidates_generated": len(results),
    "candidates_pool": len(pool),
    "queries_performed": attempts,
}
"""

from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, timedelta

from eida_consistency.services.availability import check_availability_query

logger = logging.getLogger(__name__)


def _parse_iso(dt: str | None) -> datetime | None:
    """Parse an ISO-8601 string (tolerate trailing 'Z')."""
    if not dt or not str(dt).strip():
        return None
    try:
        return datetime.fromisoformat(str(dt).replace("Z", ""))
    except ValueError:
        return None


def _inside_any_span(
    t0: datetime, t1: datetime, spans: list[dict[str, str]]
) -> tuple[bool, dict[str, str] | None]:
    """Check if [t0, t1] is fully covered by any availability span."""
    for s in spans:
        try:
            s_start, s_end = _parse_iso(s["start"]), _parse_iso(s["end"])
        except (KeyError, TypeError) as e:
            logger.debug(f"Skipping malformed availability span {s}: {e}")
            continue
        if not s_start or not s_end:
            continue
        if s_start <= t0 and s_end >= t1:
            return True, s
    return False, None


def check_candidate(
    base_url: str,
    candidate: dict[str, str],
    candidates: list[dict[str, str]] | None = None,
    epochs: int = 10,
    duration: int = 600,
) -> tuple[list[tuple[str, bool, str, str, str, dict[str, str] | None]], dict[str, int]]:
    """
    Build up to `epochs` test cases and check availability coverage.

    Returns
    -------
    results : list of tuples
        (availability_url, availability_ok, epoch_start_iso, epoch_end_iso,
         location_exact, matched_span, spans, availability_status,
         channel_epoch_end)
    stats : dict
        {"candidates_requested", "candidates_generated", "candidates_pool", "queries_performed"}
    """
    if duration < 600:
        raise ValueError("Duration must be at least 600 seconds (10 minutes).")

    results: list[tuple[str, bool, str, str, str, dict[str, str] | None]] = []

    pool = [
        c for c in (candidates or [candidate])
        if all(k in c for k in ("network", "station", "channel", "starttime"))
    ]
    if not pool:
        return results, {
            "candidates_requested": epochs,
            "candidates_generated": 0,
            "candidates_pool": 0,
            "queries_performed": 0,
        }

    used: set[tuple[str, str, str]] = set()
    attempts, max_attempts = 0, max(epochs * 20, len(pool) * 2)

    while len(results) < epochs and attempts < max_attempts:
        attempts += 1
        sample = random.choice(pool)
        key = (sample["network"], sample["station"], sample["channel"])
        # Allow checking same channel multiple times if needed, but keeping uniqueness for now if preferred
        # or we rely on random selection from large pool.
        # Original logic was 'used' per query, but now we do multiple per channel.
        # Let's drop unique constraint to allow multiple epochs per channel if pool is small.
        # Logic change: The user requested N *epochs*, potentially from same channel.
        # But original logic had `if key in used: continue`.
        # We'll stick to unique channels if possible, or relax it if epochs > pool.
        if len(pool) >= epochs and key in used:
            continue

        ch_start = _parse_iso(sample.get("starttime"))
        ch_end = _parse_iso(sample.get("endtime")) or datetime.now(UTC).replace(tzinfo=None)
        if not ch_start or not ch_end or ch_start >= ch_end:
            continue

        # Random slice of `duration` seconds inside [ch_start, ch_end]
        duration_td = timedelta(seconds=duration)
        latest_start = ch_end - duration_td
        if ch_start >= latest_start:
            continue

        offset = random.randint(0, int((latest_start - ch_start).total_seconds()))
        epoch_start_dt = ch_start + timedelta(seconds=offset)
        epoch_end_dt = epoch_start_dt + duration_td

        s = epoch_start_dt.strftime("%Y-%m-%dT%H:%M:%S")
        e = epoch_end_dt.strftime("%Y-%m-%dT%H:%M:%S")

        # Query availability for THIS specific epoch
        # Return format: {"ok": bool, "matched_span": dict|None, ...}
        av_res = check_availability_query(
            base_url,
            sample["network"],
            sample["station"],
            sample["channel"],
            s,
            e,
            location=sample.get("location", "*"),
        )
        
        available = bool(av_res["ok"])
        matched_span = av_res.get("matched_span")
        loc = matched_span["location"] if (matched_span and matched_span.get("location")) else sample.get("location", "")
        spans = av_res.get("spans", [])

        # The sampled channel epoch's own end, verbatim from station metadata:
        # empty/absent means the epoch is still open. Carried through because the
        # runner cannot recover it later -- it re-matches candidates by NSLC, and
        # a channel with several epochs would yield the wrong one.
        epoch_end = (sample.get("endtime") or "").strip() or None
        results.append((av_res["url"], available, s, e, loc, matched_span, spans,
                        av_res.get("status"), epoch_end))
        used.add(key)

    # Final summary line
    logger.info(
        f"Final usable epochs: {len(results)} / {epochs} "
        f"(from {len(pool)} candidates, {attempts} attempts)"
    )

    stats = {
        "candidates_requested": epochs,
        "candidates_generated": len(results),
        "candidates_pool": len(pool),
        "queries_performed": attempts,
    }

    return results, stats
