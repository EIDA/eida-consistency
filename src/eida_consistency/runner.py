"""CLI entry point and orchestration for running consistency checks."""
from __future__ import annotations

import concurrent.futures
import json
import logging
import sys
import time
from datetime import timedelta
from pathlib import Path

from .core.checker import check_candidate
from .core.consistency import classify_consistency, classify_psd
from .core.coverage import parse_iso
from .core.formatter import format_result
from .report.report import (
    REPORT_DIR,
    create_report_object,
    save_report_json,
    save_report_markdown,
)
from .services.availability import day_has_spans
from .services.dataselect import dataselect, quiet_mseed_warnings
from .services.psd import psd_coverage
from .services.station import fetch_candidates
from .utils.nodes import load_node_url

logger = logging.getLogger(__name__)


def _utc_day_range(start: str, end: str) -> tuple[str, str]:
    """The UTC day(s) a window spans: floor(start day) → ceil(end day).

    A window may cross midnight, in which case both days are probed.
    """
    t0, t1 = parse_iso(str(start)), parse_iso(str(end))
    lo = t0.replace(hour=0, minute=0, second=0, microsecond=0)
    hi = t1.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return lo.strftime("%Y-%m-%dT%H:%M:%S"), hi.strftime("%Y-%m-%dT%H:%M:%S")


def run_consistency_check(
    node: str,
    epochs: int | str | None = 10,
    percentage: float | None = None,
    duration: int = 600,
    delete_old: bool = False,
    max_workers: int = 10,
    print_stdout: bool = False,
    report_dir: Path = REPORT_DIR,
    station_multiplier: int = 3,
    check_psd: bool = True,
) -> Path | None:
    """
    Run the availability + dataselect consistency check and write reports.

    Returns
    -------
    Optional[Path]
        The path to the saved JSON report, or None if nothing was generated
        (e.g., no candidates).

    Raises
    ------
    ValueError
        Unknown node or invalid argument.
    NodeUnreachableError
        The node's station service did not answer, so nothing could be checked.
    Exception
        Whatever broke, when every single window failed unexpectedly.

    Problems with a single window never raise: timeouts and corrupt data are
    reported as skipped windows, and an unexpected error is logged and counted
    in ``summary.total_errors`` while the other windows are still reported.
    """
    start_time = time.time()  # ⬅️ measure runtime start

    # Parse epochs arg (can be int or percentage) if percentage is not explicitly provided
    if percentage is None and epochs is not None:
        raw = str(epochs).strip()
        try:
            if raw.endswith("%"):
                percentage = float(raw.rstrip("%")) / 100.0
                epochs = None
            elif "." in raw:
                val = float(raw)
                if val <= 1.0:
                    percentage = val
                    epochs = None
                else:
                    epochs = int(val)
            else:
                epochs = int(raw)
        except ValueError:
            raise ValueError(f"Invalid format for epochs: {epochs}")
    elif percentage is not None:
        epochs = None

    # The seed mechanism was removed: a seed cannot reproduce a run because the
    # node's live inventory changes over time, so the same seed selects
    # different channels later. To re-verify a specific finding, replay its
    # exact window with 'explore'/'check' (deterministic; see
    # explorer._check_window). Sampling is therefore unseeded.
    base_url = load_node_url(node)

    if percentage is not None:
        logger.info(f" Fetching candidates (Percentage {percentage:.1%} of available stations)...")
        candidates = fetch_candidates(base_url, percentage=percentage)
        # If percentage logic is used, we test ONE epoch per selected candidate.
        epochs = len(candidates)
    else:
        logger.info(f" Fetching random candidates for node: {node}...")
        # Always fetch station_multiplier × epochs candidates
        epochs = epochs or 10  # fallback if None
        target_candidates = epochs * station_multiplier
        candidates = fetch_candidates(base_url, max_candidates=target_candidates)

    if not candidates:
        logger.warning("No candidates fetched. No report will be generated.")
        return None

    # Each item: (url, available, start, end, loc_exact, matched_span)
    results, stats = check_candidate(
        base_url,
        candidates[0],
        candidates=candidates,
        epochs=epochs,
        duration=duration,
    )

    logger.info("Checking availability + dataselect consistency in parallel:\n")

    all_logs, all_records = [], []

    def worker(args):
        idx, (url, available, start, end, loc_exact, matched_span, spans, avail_status, epoch_end), match = args
        loc_final = loc_exact or match.get("location", "")
        ds_result = dataselect(
            base_url,
            match["network"], match["station"], match["channel"],
            start, end, loc_final
        )
        classification = classify_consistency(spans, ds_result, (start, end), avail_status)
        psd_result = None
        psd_class = None
        if check_psd:
            psd_result = psd_coverage(
                base_url, match["network"], match["station"], match["channel"],
                start, end, loc_final,
            )
            # Probe the whole UTC day only if PSD exists for a window with no
            # data — see classify_psd(): it separates an intra-day gap from an
            # orphan PSD.
            def day_probe():
                lo, hi = _utc_day_range(start, end)
                return day_has_spans(
                    base_url, match["network"], match["station"], match["channel"],
                    lo, hi, loc_final or "*",
                )

            psd_class = classify_psd(ds_result, psd_result, (start, end),
                                     day_check=day_probe)
        log = format_result(
            idx,
            url,
            available,
            ds_result,
            {**match, "location": loc_final, "matched_span": matched_span},
            classification,
        )
        record = {
            "index": idx,
            "url": url,
            "network": match["network"],
            "station": match["station"],
            "channel": match["channel"],
            "location": loc_final,
            "available": available,
            "availability_status": avail_status,
            "dataselect_success": ds_result["success"],
            "dataselect_status": ds_result["status"],
            "dataselect_url": ds_result.get("url"),
            "dataselect_type": ds_result.get("type", "?"),
            "consistent": classification["consistent"],
            "scoreable": classification["scoreable"],
            "consistency_status": classification["status"],
            "consistency_reason": classification["reason"],
            "mismatch": classification.get("mismatch", []),
            "coverage": classification.get("coverage", {}),
            "starttime": str(start),
            "endtime": str(end),
            # Channel epoch state, straight from station metadata -- None = the
            # epoch was still open. Stated as a fact, not interpreted.
            "channel_epoch_end": epoch_end,
            "debug": ds_result.get("debug", ""),
            "matched_span": {
                "start": matched_span.get("start") if matched_span else None,
                "end": matched_span.get("end") if matched_span else None,
                "location": matched_span.get("location") if matched_span else None,
            },
            "psd_success": (psd_result["success"] if psd_result else None),
            "psd_status": (psd_class["status"] if psd_class else None),
            "psd_present": (psd_class["p_present"] if psd_class else None),
            "psd_required": (psd_class["psd_required"] if psd_class else None),
            "psd_consistent": (psd_class["consistent"] if psd_class else None),
            "psd_url": (psd_result["url"] if psd_result else None),
            "psd_day_url": (psd_class.get("day_url") if psd_class else None),
        }
        if psd_result is not None:
            record.setdefault("coverage", {})
            record["coverage"]["psd"] = [
                [s, e] for (s, e, _sr, valid) in psd_result["records"] if valid
            ]
        return log, record

    args_list = []
    for idx, (url, available, start, end, loc_exact, matched_span, spans, avail_status, epoch_end) in enumerate(results, 1):
        try:
            parts = url.split("?")[1].split("&")
            net = next(p.split("=")[1] for p in parts if p.startswith("network="))
            sta = next(p.split("=")[1] for p in parts if p.startswith("station="))
            cha = next(p.split("=")[1] for p in parts if p.startswith("channel="))
        except (IndexError, StopIteration):
            net, sta, cha = "?", "?", "?"

        match = next(
            (
                c
                for c in candidates
                if c["network"] == net and c["station"] == sta and c["channel"] == cha
            ),
            None,
        )
        if match:
            args_list.append((idx, (url, available, start, end, loc_exact, matched_span, spans, avail_status, epoch_end), match))

    pool_size = max(1, min(max_workers, len(args_list)))
    total_errors = 0
    with (
        quiet_mseed_warnings(),
        concurrent.futures.ThreadPoolExecutor(max_workers=pool_size) as executor,
    ):
        futures = {executor.submit(worker, a): a for a in args_list}
        for fut in concurrent.futures.as_completed(futures):
            try:
                log, record = fut.result()
            except Exception:
                total_errors += 1
                _idx, (_url, _av, start, end, *_), match = futures[fut]
                logger.exception(
                    f"Unexpected error, window not checked: {match['network']}.{match['station']}"
                    f".{match.get('location', '')}.{match['channel']} {start} -> {end}"
                )
                if total_errors == len(futures):
                    raise  # nothing was checked: an empty report would look clean
                continue
            logger.info(log + "\n")
            all_logs.append(log)
            all_records.append(record)

    logger.info(f"Collected {len(all_records)} results.")

    # --- Measure test duration ---
    end_time = time.time()
    test_duration = round(end_time - start_time, 2)
    

    # --- Save reports into chosen report_dir ---
    report = create_report_object(
        node=node,
        epochs=epochs,
        duration=duration,
        records=all_records,
    )
    report["summary"].update(stats)  # merge candidate stats into summary
    report["summary"]["total_errors"] = total_errors
    report["summary"]["test_duration_sec"] = test_duration  # ⬅️ add runtime here

    json_path = save_report_json(report, report_dir=report_dir)
    md_path = save_report_markdown(report, report_dir=report_dir)
    logger.info(f"Report saved to: {json_path}")
    logger.info(f"Markdown saved to: {md_path}")
    logger.info(f"Test duration: {test_duration} seconds")
    if print_stdout:
        sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    return json_path
