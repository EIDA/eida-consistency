"""EIDA **station** web-service (text format only).

Workflow:
1. Fetch all networks (format=text)
2. Fetch all stations per network (format=text, parallel)
3. Pick random station subsets (controlled by station_multiplier × epochs)
4. Fetch channels for those stations (format=text, parallel)

Return flat candidates:
{network, station, channel, starttime[, endtime][, location]}
"""

import logging
import random
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

from eida_consistency.utils.constants import USER_AGENT

logger = logging.getLogger(__name__)


class NodeUnreachableError(RuntimeError):
    """The node's station service could not be queried at all (network or HTTP error)."""


def _fetch_text(url: str, timeout: int = 60, strict: bool = False) -> list[str]:
    """Fetch a station service URL in text format and return non-comment lines.

    With ``strict``, a connection failure or an HTTP error other than "no data"
    (204/404) raises NodeUnreachableError instead of reading as an empty result.
    """
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": USER_AGENT})
        if strict and resp.status_code in (204, 404):
            return []
        resp.raise_for_status()
        lines = resp.text.strip().splitlines()
        return [line for line in lines if line and not line.startswith("#")]
    except (requests.RequestException, ValueError) as e:
        if strict:
            raise NodeUnreachableError(f"Station service query failed: {url}\n  {e}") from e
        logger.debug(f"[station] Fetch text failed {url}: {e}")
        return []


def fetch_candidates(base_url: str, max_candidates: int = 30, percentage: float | None = None, max_workers: int = 10):
    """
    Fetch random NSLC candidates for testing.

    Parameters
    ----------
    base_url : str
        Node base URL (e.g. https://webservices.ingv.it/fdsnws/)
    max_candidates : int
        Total number of NSLC candidates to return (used if percentage is None).
    percentage : float, optional
        If set, select this percentage of total stations available (0.0 - 1.0).
    max_workers : int
        Thread pool size for parallel fetching.

    Returns
    -------
    list of dict
        Flat NSLC candidates
    """
    # --- Step 1: Fetch networks ---
    url = f"{base_url}station/1/query?level=network&format=text&includerestricted=false&nodata=404"
    # Strict: an unreachable node must not pass for one that has no networks.
    net_lines = _fetch_text(url, strict=True)
    networks = [line.split("|", 1)[0] for line in net_lines if "|" in line]
    if not networks:
        logger.warning("No networks found.")
        return []

    # --- Step 2: Fetch stations per network (parallel) ---
    sta_pairs = []
    station_urls = [
        f"{base_url}station/1/query?network={net}&level=station&format=text&includerestricted=false&nodata=404"
        for net in networks
    ]

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_fetch_text, u): u for u in station_urls}
        for fut in as_completed(futures):
            lines = fut.result()
            for line in lines:
                parts = line.split("|")
                if len(parts) >= 2:
                    net, sta = parts[0], parts[1]
                    sta_pairs.append((net, sta))

    if not sta_pairs:
        logger.warning("No stations found.")
        return []

    # --- Step 3: Pick random stations ---
    random.shuffle(sta_pairs)
    
    if percentage is not None:
        count = int(len(sta_pairs) * percentage)
        count = max(1, count)  # minimum 1 if percentage > 0
        logger.info(f"Percentage {percentage:.1%}: Selected {count} stations out of {len(sta_pairs)} total.")
        selected_sta = sta_pairs[:count]
    else:
        selected_sta = sta_pairs[: max_candidates]

    # --- Step 4: Fetch channels for selected stations (parallel) ---
    candidates = []
    chan_urls = [
        f"{base_url}station/1/query?network={net}&station={sta}"
        f"&level=channel&format=text&includerestricted=false&nodata=404"
        for net, sta in selected_sta
    ]

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_fetch_text, u): u for u in chan_urls}
        for fut in as_completed(futures):
            lines = fut.result()
            for line in lines:
                parts = line.split("|")
                # Expected: Network|Station|Location|Channel|...|StartTime|EndTime
                if len(parts) < 16:
                    continue
                net_code, sta_code, loc_code, cha_code = parts[0], parts[1], parts[2], parts[3]
                start, end = parts[-2], parts[-1]

                if not (net_code and sta_code and cha_code and start):
                    continue

                entry = {
                    "network": net_code,
                    "station": sta_code,
                    "channel": cha_code,
                    "starttime": start,
                }
                if end and end.strip():
                    entry["endtime"] = end
                if loc_code and loc_code.strip():
                    entry["location"] = loc_code

                candidates.append(entry)

    if not candidates:
        logger.warning("No channel candidates found.")

    return candidates
