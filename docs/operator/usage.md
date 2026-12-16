---
author: Nikos Sokos
created: 2025-12-19
service: eida-consistency
tags:
  - operator
---

# Usage

The `eida-consistency` tool can be used directly from the command line.

## Basic usage

```bash
eida-consistency --help
```

## Commands

### consistency

Run the main consistency check.

```bash
eida-consistency consistency --node NOA --epochs 10 --duration 600
```

**Options:**

*   `--node TEXT`: EIDA node code (e.g., NOA, RESIF). [Required]
*   `--epochs INTEGER`: Number of random time to check. [Default: 10]
*   `--duration INTEGER`: Duration of each check in seconds (>= 600). [Default: 600]
*   `--psd / --no-psd`: Also check PSD (`eidaws/psd`) coverage vs dataselect. [Default: on]
*   `--report-dir PATH`: Directory to store reports. Accepted before the
    subcommand (`eida-consistency --report-dir DIR consistency …`) or after it
    (`eida-consistency consistency … --report-dir DIR`). [Default: `reports/`]
*   `--upload`: Upload the report to the configured S3 bucket.

### compare

Compare two existing JSON reports.

```bash
eida-consistency compare report_A.json report_B.json
```

### explore

Re-check **only the inconsistencies** of a report, drilling down day-by-day to
find their exact boundaries. Pass a report file, or omit it to use the newest
report in the report directory.

```bash
# re-check every inconsistency in the latest report
eida-consistency explore

# re-check only specific inconsistencies in a given report
eida-consistency explore reports/noa_20260621_140111_113496.json --index 0 --index 3
```

**Options:**

*   `--index INTEGER`: Index of an inconsistency to explore (repeatable; default: all).
*   `--days INTEGER`: Maximum days to explore backward/forward. [Default: 30]
*   `--verbose`: Print query URLs while exploring.
*   `--json`: Emit discovered fixes as JSON on stdout (logs stay on stderr).
*   `--report-dir PATH`: Directory to load reports from (same placement rules as above).

### rerun

Re-verify the inconsistencies of a report against the live services — no
boundary walk, no dmtri commands. Reports a verdict per row: `PERSISTS` (still
inconsistent), `RESOLVED` (now consistent), `SKIPPED` (a service did
not answer or sent corrupt data), plus `CONSISTENT` / `REGRESSED` when `--all` re-checks
previously-consistent rows.

```bash
eida-consistency rerun reports/noa_latest.json      # all inconsistent rows
eida-consistency rerun -i 15 reports/noa_latest.json # one specific row
eida-consistency rerun --all reports/noa_latest.json # every row
eida-consistency rerun --json reports/noa_latest.json # machine-readable stdout
```

**Options:**

*   `REPORT`: Report `.json` path or URL. Omitted → latest report in the report dir.
*   `--index, -i INTEGER`: Result index to re-run (repeatable; overrides scope).
*   `--all`: Re-verify every row, not just the inconsistent ones.
*   `--json`: Emit verdicts as JSON to stdout (logs stay on stderr).
*   `--verbose`: Print query URLs while re-running.

### reload-nodes

Reload routing cache:

```bash
uvx eida-consistency reload-nodes
```

### list-nodes

List all configured EIDA nodes.

```bash
eida-consistency list-nodes
```

### add-node / remove-node

Define a node by name and endpoint when it is not (yet) in the EIDA routing
service — e.g. a newly joined node such as AFAD. User-defined nodes are stored in
your user config dir, survive `reload-nodes`, and take precedence over routing
(so they can also override a node's endpoint). The URL may be the host, the
`/fdsnws/` base, or any service URL below it.

```bash
eida-consistency add-node AFAD https://<afad-host>/fdsnws/
eida-consistency consistency --node AFAD
eida-consistency remove-node AFAD
```

`add-node` probes the node's station, dataselect and availability `/version`
endpoints and prints `OK`/`FAIL` for each; a failing node is still saved, with a
warning (use `--no-check` to skip the probe, e.g. offline). Overriding a node that
routing already lists is flagged by `add-node`, `list-nodes`, and at the start of
every run that uses it. `consistency` against an unreachable node exits with code 1
and the connection/HTTP error, instead of producing an empty run.

For Docker/CI, set `EIDA_CUSTOM_NODES` instead (comma-separated `NAME=URL`; it
overrides file entries of the same name):

```bash
EIDA_CUSTOM_NODES="AFAD=https://<afad-host>/fdsnws/" eida-consistency consistency --node AFAD
```

## Re-run & Re-verify

There are three ways to "run it again", depending on intent:

*   **Re-verify a report's findings** — replay each recorded inconsistency's exact
    window: `eida-consistency rerun <report.json>` (plain re-check), or
    `eida-consistency explore <report.json>` (drills day-by-day to the boundary).
    Use `--index` to target specific findings.
*   **Re-check a single stream/window** — `eida-consistency check --node … --net …
    --sta … --cha … --start … --end …`.
*   **Fresh sampled run** — `eida-consistency consistency --node …` (samples new
    windows; does not reproduce a specific past finding).

## Reports

Reports are stored in `./reports/` by default, or in a custom folder using `--report-dir`.

- JSON reports: `reports/<node>_<YYYYMMDD>_<HHMMSS>_<microseconds>.json`
- Markdown reports: `reports/<node>_<YYYYMMDD>_<HHMMSS>_<microseconds>.md`
- Global summary: [`summary.md`](https://github.com/EIDA/eida-consistency/blob/main/reports/summary.md)

## Example workflow

```bash
# 1. Run a check (reports land in reports/test_noa/)
uvx eida-consistency consistency --node NOA --epochs 20 --report-dir reports/test_noa

# 2. Re-check the inconsistencies it found (day-by-day boundaries)
uvx eida-consistency explore --report-dir reports/test_noa

# 3. Fix them at node level, then re-verify by replaying the exact windows
#    (verdict per row: PERSISTS / RESOLVED / SKIPPED; add --all for CONSISTENT/REGRESSED)
uvx eida-consistency rerun reports/test_noa/<report>.json

# 4. Compare before/after
uvx eida-consistency compare reports/test_noa/old.json reports/test_noa/new.json
```
