"""Report comparison utilities."""

import json
import logging
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger(__name__)


def _load_report(path: str | Path) -> dict[str, Any]:
    """Load a JSON report from disk or URL."""
    path_str = str(path)
    if path_str.startswith(("http://", "https://")):
        try:
            response = requests.get(path_str, timeout=30)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"Failed to fetch report from URL {path_str}: {e}")
            raise
    
    try:
        return json.loads(Path(path).read_text())
    except Exception as e:
        logger.error(f"Failed to load report {path}: {e}")
        raise


def compare_reports(report1: str | Path, report2: str | Path, report_dir: Path | None = None) -> None:
    """
    Compare two reports and log differences.
    """
    def _resolve(p_str: str | Path) -> Path:
        p = Path(p_str)
        # If it's a URL or absolute, or already exists, return as is
        if str(p_str).startswith(("http://", "https://")) or p.is_absolute() or p.exists():
            return p
        # Otherwise try relative to report_dir
        if report_dir:
            return Path(report_dir) / p
        return p

    r1 = _resolve(report1)
    r2 = _resolve(report2)

    report_a = _load_report(r1)
    report_b = _load_report(r2)

    # Simple diff example: score and totals
    a_sum = report_a["summary"]
    b_sum = report_b["summary"]

    logger.info("Report comparison:")
    logger.info(f"  Node: {a_sum['node']} vs {b_sum['node']}")
    logger.info(f"  Total checks: {a_sum['total_checked']} vs {b_sum['total_checked']}")
    logger.info(f"  Consistent: {a_sum['total_consistent']} vs {b_sum['total_consistent']}")
    logger.info(f"  Inconsistent: {a_sum['total_inconsistent']} vs {b_sum['total_inconsistent']}")
    logger.info(f"  Score: {a_sum['score']}% vs {b_sum['score']}%")

    # PSD triangle counters (absent in reports produced before PSD support).
    if "data_yes_psd_no" in a_sum or "data_yes_psd_no" in b_sum:
        logger.info(
            f"  PSD data-but-no-PSD: {a_sum.get('data_yes_psd_no')} vs {b_sum.get('data_yes_psd_no')}"
        )
        logger.info(
            f"  PSD required windows (>=2024): "
            f"{a_sum.get('psd_required_count')} vs {b_sum.get('psd_required_count')}"
        )
