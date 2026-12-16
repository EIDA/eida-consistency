"""Command-line interface for eida-consistency.

Examples
--------
$ uv run eida-consistency --log-level DEBUG consistency --node NOA --epochs 5
$ uv run eida-consistency compare report1.json report2.json
$ uv run eida-consistency consistency --delete-old
$ uv run eida-consistency explore --index 7 --index 8
$ uv run eida-consistency reload-nodes
$ uv run eida-consistency list-nodes
$ uv run eida-consistency add-node AFAD https://example.afad.gov.tr/fdsnws/
"""

import json
import logging
from pathlib import Path

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

import click

from eida_consistency.core.consistency import (
    classify_consistency,
    is_corrupt_data,
    is_unanswered,
)
from eida_consistency.explorer import explore_boundaries
from eida_consistency.report.compare import compare_reports
from eida_consistency.report.report import REPORT_DIR, delete_old_reports
from eida_consistency.runner import run_consistency_check
from eida_consistency.services.dataselect import quiet_mseed_warnings
from eida_consistency.services.station import NodeUnreachableError
from eida_consistency.utils import nodes

logger = logging.getLogger(__name__)


def normalize_log_level(level: str) -> int:
    """Normalize a log level string to its numeric value or raise on invalid."""
    numeric = getattr(logging, str(level).upper(), None)
    if not isinstance(numeric, int):
        raise click.BadParameter(f"Invalid log level: {level}")
    return numeric


def _setup_logging(level: str) -> None:
    """Configure root logger once."""
    numeric = normalize_log_level(level)
    logging.basicConfig(
        level=numeric,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


@click.group(invoke_without_command=True)
@click.option(
    "--log-level",
    default="INFO",
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"], case_sensitive=False),
    show_default=True,
    help="Set logging verbosity.",
)
@click.option(
    "--report-dir",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=REPORT_DIR,
    show_default=True,
    help="Directory to store and load reports.",
)
@click.pass_context
def cli(ctx, log_level, report_dir):
    """EIDA consistency checker."""
    _setup_logging(log_level)
    ctx.with_resource(quiet_mseed_warnings())
    ctx.obj = {"log_level": log_level, "report_dir": Path(report_dir)}
    if ctx.invoked_subcommand is None and not ctx.resilient_parsing:
        click.echo(ctx.get_help())
        ctx.exit(1)


# ----------------------------------------------------------------------
# consistency command
# ----------------------------------------------------------------------
@cli.command()
@click.option("--node", help="EIDA node code (e.g., RESIF, NOA)")
@click.option("--epochs", type=str, default="10", show_default=True, help="Number of epochs or percentage (e.g. '10', '0.05', '5%')")
@click.option("--duration", type=int, default=600, show_default=True, help="Duration (s), must be >= 600")
@click.option(
    "--psd/--no-psd", "check_psd", default=True, show_default=True,
    help="Also check PSD (eidaws/psd) coverage vs dataselect.",
)
@click.option(
    "--delete-old",
    is_flag=True,
    help="Delete all but the latest report (standalone mode).",
)
@click.option(
    "--stdout",
    "print_stdout",
    is_flag=True,
    help="Also print the JSON report to stdout.",
)
@click.option(
    "--upload",
    is_flag=True,
    help="Upload report to configured S3 bucket after saving locally.",
)
@click.option(
    "--report-dir",
    "report_dir_opt",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Directory to store reports (overrides the global --report-dir).",
)
@click.pass_context
def consistency(ctx, node, epochs, duration, check_psd, delete_old, print_stdout, upload, report_dir_opt):
    """Run availability + dataselect consistency check, or housekeeping with --delete-old."""
    report_dir: Path = report_dir_opt or ctx.obj["report_dir"]

    if delete_old:
        delete_old_reports(report_dir, keep=1)
        logger.info("Old reports cleaned up, kept only the latest one.")
        return

    if not node:
        raise click.UsageError("--node is required unless --delete-old is used")
    if duration < 600:
        raise click.BadParameter("Duration must be at least 600 seconds (10 minutes).")

    # Run the check and get the report path
    try:
        report_path = run_consistency_check(
            node=node,
            epochs=epochs,
            duration=duration,
            check_psd=check_psd,
            print_stdout=print_stdout,
            report_dir=report_dir,
        )
    except ValueError as e:
        raise click.BadParameter(str(e))
    except NodeUnreachableError as e:
        raise click.ClickException(
            f"Node {node} is unreachable - no report generated.\n{e}\n"
            "Check the endpoint (list-nodes) and the node's status."
        )

    if report_path is None:
        click.echo("No report generated (no candidates found on this node).")
        return

    # Upload if requested
    if upload:
        from eida_consistency.report.storage import upload_report
        url = upload_report(str(report_path))
        if url:
            click.echo(f"Report uploaded: {url}")
        else:
            click.echo(f"Upload failed, report kept locally at: {report_path}")
    else:
        click.echo(f"Report saved locally at: {report_path}")


# ----------------------------------------------------------------------
# compare command
# ----------------------------------------------------------------------
@cli.command()
@click.argument("report1", type=str)
@click.argument("report2", type=str)
@click.pass_context
def compare(ctx, report1, report2):
    """Compare two JSON report files."""
    report_dir: Path = ctx.obj["report_dir"]
    compare_reports(report1, report2, report_dir=report_dir)


@cli.command()
@click.option("--node", required=True, help="EIDA node code (e.g., NOA, RESIF)")
@click.option("--net", required=True, help="Network code")
@click.option("--sta", required=True, help="Station code")
@click.option("--cha", required=True, help="Channel code")
@click.option("--loc", default="", help="Location code")
@click.option("--start", required=True, help="Start time (ISO or YYYY-MM-DD)")
@click.option("--end", required=True, help="End time (ISO or YYYY-MM-DD)")
@click.pass_context
def check(ctx, node, net, sta, cha, loc, start, end):
    """Check consistency for a specific stream and time window."""
    from eida_consistency.services.availability import check_availability_query
    from eida_consistency.services.dataselect import dataselect
    from eida_consistency.utils.nodes import load_node_url
    
    try:
        base_url = load_node_url(node)
    except ValueError as e:
        raise click.BadParameter(str(e), param_hint="--node")
    
    # 1. Check Availability
    logger.info(f"Checking Availability for {net}.{sta}.{loc}.{cha}...")
    av_res = check_availability_query(base_url, net, sta, cha, start, end, location=loc or "*")

    # 2. Check Dataselect
    logger.info(f"Checking Dataselect for {net}.{sta}.{loc}.{cha}...")
    ds_res = dataselect(base_url, net, sta, cha, start, end, loc)
    ds_success = ds_res["success"]
    classification = classify_consistency(
        av_res.get("spans", []), ds_res, (start, end), av_res.get("status")
    )

    # Report what each service actually returned (data present?), not the legacy
    # "is the whole window covered by one span?" boolean — that read as "NO" even
    # when availability returned data, contradicting the timeline below.
    avail_has_data = bool(av_res.get("spans"))

    # 3. Check PSD (Availability / Dataselect / PSD triangle; dataselect = truth)
    from eida_consistency.core.consistency import classify_psd
    from eida_consistency.report.report import triad
    from eida_consistency.services.psd import psd_coverage

    logger.info(f"Checking PSD for {net}.{sta}.{loc}.{cha}...")
    psd_res = psd_coverage(base_url, net, sta, cha, start, end, loc)
    psd_cls = classify_psd(ds_res, psd_res, (start, end))
    psd_present = psd_cls["p_present"]

    logger.info(f"\nResults for {net}.{sta}.{loc}.{cha} ({start} -> {end}):")
    av_text = "data present" if avail_has_data else "no answer" if is_unanswered(av_res.get("status")) else "no data"
    logger.info(f"  Availability: {av_text} (HTTP {av_res['status']})")
    ds_text = "data present" if ds_success else "unreadable data" if is_corrupt_data(ds_res) else "no data"
    logger.info(f"  Dataselect:   {ds_text} (status {ds_res['status']})")
    logger.info(f"  PSD:          {'data present' if psd_present else 'no data'} (status {psd_res['status']})")

    if classification["consistent"] is True:
        logger.info("  Summary (Avail vs Data): CONSISTENT")
    elif classification["consistent"] is False:
        logger.info("  Summary (Avail vs Data): INCONSISTENT")
    else:
        logger.info(f"  Summary (Avail vs Data): SKIPPED ({classification['reason']})")

    # PSD verdict (Dataselect vs PSD), gated by the 2024-01-01 obligation.
    if psd_res["status"] == "Unsupported":
        logger.info("  Summary (Data vs PSD):   UNSUPPORTED (node has no PSD coverage service)")
    elif psd_cls["status"] == "Skipped":
        logger.info("  Summary (Data vs PSD):   SKIPPED (PSD query failed or data unreadable)")
    elif psd_cls["consistent"] is False:
        if psd_cls["psd_required"]:
            logger.info("  Summary (Data vs PSD):   VIOLATION (data on/after 2024-01-01 but no PSD)")
        else:
            logger.info("  Summary (Data vs PSD):   pre-2024 gap (data but no PSD; PSD not required, informational)")
    else:
        logger.info("  Summary (Data vs PSD):   CONSISTENT")

    logger.info(
        f"  Triangle:     {triad(avail_has_data, ds_success, psd_present)}  "
        f"(▼ Avail  ▲ Data  ▶ PSD; filled=present, hollow=absent)"
    )

    from eida_consistency.report.report import render_gap_table, render_timeline

    mismatch = classification.get("mismatch", [])
    coverage = classification.get("coverage") or {}
    if mismatch and coverage:
        timeline = render_timeline(
            start, end, coverage.get("availability", []), coverage.get("dataselect", []), gaps=mismatch
        )
        logger.info(f"  {timeline}")
        logger.info("  ▲ Data YES / Avail NO   ▼ Avail YES / Data NO   █ both   · none   | gap boundary")
        logger.info("")
        for line in render_gap_table(mismatch):
            logger.info(f"  {line}")

    if not ds_success and ds_res.get("debug"):
        logger.debug(f"  Debug: {ds_res['debug']}")


# ----------------------------------------------------------------------
# explore command
# ----------------------------------------------------------------------
@cli.command()
@click.argument("report", required=False, type=str)
@click.option(
    "--index", "-i",
    multiple=True, type=int,
    help="Indices of inconsistent results to explore (default: all)."
)
@click.option(
    "--days", "-d",
    default=30, show_default=True, type=int,
    help="Maximum number of days to explore backward/forward."
)
@click.option("--verbose", is_flag=True, help="Print query URLs while exploring")
@click.option(
    "--json", "as_json", is_flag=True,
    help="Emit the discovered fixes as JSON to stdout (machine-readable). "
         "Human logs/progress stay on stderr, so stdout is pure JSON.",
)
@click.option(
    "--report-dir",
    "report_dir_opt",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Directory to load reports from (overrides the global --report-dir).",
)
@click.pass_context
def explore(ctx, report, index, days, verbose, as_json, report_dir_opt):
    """Explore day-by-day boundaries of inconsistencies from a report."""
    report_dir: Path = report_dir_opt or ctx.obj["report_dir"]

    if not report:
        try:
            report = max(report_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
            logger.info(f"Using latest report: {report}")
        except ValueError:
            raise click.UsageError(f"No report files found in {report_dir}")

    if days == 0:
        logger.info(
            "Note: --days 0 only re-verifies each finding's window without "
            "exploring boundaries. For a plain re-check, use 'rerun' instead."
        )

    indices = list(index) if index else None
    result = explore_boundaries(report, indices, max_days=days, verbose=verbose)
    if as_json:
        # stdout only -- logging/progress already went to stderr -- so a caller
        # (e.g. `dmtri fix`) can parse stdout as JSON directly.
        click.echo(json.dumps(result, indent=2, default=str))


# ----------------------------------------------------------------------
# rerun command
# ----------------------------------------------------------------------
@cli.command()
@click.argument("report", required=False, type=str)
@click.option(
    "--index", "-i",
    multiple=True, type=int,
    help="Indices of results to re-run (overrides scope).",
)
@click.option(
    "--all", "all_rows", is_flag=True,
    help="Re-verify every row, not just the inconsistent ones.",
)
@click.option("--verbose", is_flag=True, help="Print query URLs while re-running.")
@click.option(
    "--json", "as_json", is_flag=True,
    help="Emit verdicts as JSON to stdout (logs/progress stay on stderr).",
)
@click.pass_context
def rerun(ctx, report, index, all_rows, verbose, as_json):
    """Re-verify a report's inconsistencies (no boundary walk, no dmtri)."""
    from eida_consistency.rerun import render_summary, rerun_report

    report_dir: Path = ctx.obj["report_dir"]
    if not report:
        try:
            report = max(report_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
            logger.info(f"Using latest report: {report}")
        except ValueError:
            raise click.UsageError(f"No report files found in {report_dir}")

    indices = list(index) if index else None
    result = rerun_report(report, indices, all_rows=all_rows, verbose=verbose)

    if as_json:
        click.echo(json.dumps(result, indent=2, default=str))
        return

    # Per-row verdicts already streamed from rerun_report as each finding was
    # re-checked; just close with the tally (no duplicate table).
    logger.info(f"Summary: {render_summary(result)}")


# ----------------------------------------------------------------------
# reload-nodes command
# ----------------------------------------------------------------------
@cli.command(name="reload-nodes")
def reload_nodes():
    """Reload EIDA node list from routing service and update cache."""
    try:
        new_nodes = nodes.refresh_cache_from_routing()
        logger.info(f"Reloaded {len(new_nodes)} nodes from routing service.")
        for name, url, _ in new_nodes:
            logger.info(f"  {name}: {url}")
    except (RuntimeError, OSError, KeyError, AttributeError, TypeError) as exc:
        raise click.ClickException(f"Failed to reload nodes: {exc}")


# ----------------------------------------------------------------------
# list-nodes command
# ----------------------------------------------------------------------
@cli.command(name="list-nodes")
def list_nodes():
    """List currently cached EIDA nodes and user-defined nodes."""
    nodes_list = nodes.load_or_refresh_cache()
    logger.info(f"{len(nodes_list)} nodes currently cached:")
    for name, url, _ in nodes_list:
        logger.info(f"  {name}: {url}")

    try:
        custom = nodes.load_custom_nodes()
    except ValueError as exc:
        raise click.ClickException(str(exc))
    if custom:
        routing = {name.upper(): url for name, url, _ in nodes_list}
        logger.info(f"{len(custom)} user-defined nodes (take precedence):")
        for name, url, _ in custom:
            if name in routing and routing[name] != url:
                logger.warning(f"  {name}: {url}  (OVERRIDES routing {routing[name]})")
            elif name in routing:
                logger.info(f"  {name}: {url}  (now also in routing - can be removed)")
            else:
                logger.info(f"  {name}: {url}")


# ----------------------------------------------------------------------
# add-node / remove-node commands
# ----------------------------------------------------------------------
@cli.command(name="add-node")
@click.argument("name")
@click.argument("url")
@click.option("--no-check", is_flag=True, help="Save without probing the endpoint's services.")
def add_node(name, url, no_check):
    """Define a node by NAME and endpoint URL (e.g. one not yet in EIDA routing)."""
    try:
        stored_name, base = nodes.add_custom_node(name, url)
    except ValueError as exc:
        raise click.BadParameter(str(exc))
    click.echo(f"Defined node {stored_name}: {base} (saved to {nodes.CUSTOM_NODES_FILE})")

    routing_url = nodes.routing_node_url(stored_name)
    if routing_url and routing_url != base:
        click.echo(
            f"WARNING: {stored_name} is already in EIDA routing as {routing_url}; "
            f"your definition overrides it. Undo with: remove-node {stored_name}"
        )

    if no_check:
        return
    click.echo(f"Probing {base} ...")
    results = nodes.probe_node(base)
    for service, problem in results.items():
        click.echo(f"  {'OK  ' if problem is None else 'FAIL'} {service:<12} {problem or ''}".rstrip())
    failed = [s for s, problem in results.items() if problem]
    if failed:
        click.echo(
            f"WARNING: {', '.join(failed)} did not answer. The node is saved, but "
            "`consistency` will fail or under-report until the URL or the node is fixed."
        )


@cli.command(name="remove-node")
@click.argument("name")
def remove_node(name):
    """Remove a user-defined node."""
    if not nodes.remove_custom_node(name):
        raise click.ClickException(f"No user-defined node named {name.upper()}")
    click.echo(f"Removed node {name.upper()}")


if __name__ == "__main__":
    cli()
