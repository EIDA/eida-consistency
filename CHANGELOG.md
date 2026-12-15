# Changelog

## Unreleased

### Fixed — corrupt miniSEED read as "no data" — #71

A file that arrives but cannot be decoded was treated as no data, so a window
with corrupt data and no availability was scored **Consistent**. It now has its
own status, `CorruptData`: left out of the score, counted in
`summary.total_corrupt`, and listed with its URL under "Corrupt data" in the
Markdown report. The file is no longer downloaded up to three more times, and one
warning replaces ObsPy's per-record ones. `total_transient` no longer includes
these windows.

### Fixed — a service that did not answer read as "no data" — #71

When availability timed out or returned a 5xx or 429, the window was compared as
if availability had said "no data", and scored **Inconsistent** whenever
dataselect had data. It is now skipped (`TransientAvailabilityFailure`) and left
out of the score, also in `check`, `rerun` and `explore`. A 429 from dataselect is
skipped in the same way, and an empty 429 or 5xx reply is no longer taken for "no
data". Real answers (204, 400, 403, 404) count as before.
`availability_status` now holds the HTTP code of the failure instead of 0.

### Fixed — one unexpected error lost the whole report — #71

An unexpected error in one window no longer aborts the run without a report: it
is logged, counted in `summary.total_errors`, and the rest is still reported. If
every window fails, the error is raised.

### Changed — logging and lint — #72

Modules log through `logging.getLogger(__name__)` and importing the package no
longer configures logging, so callers can set the level with
`logging.getLogger("eida_consistency").setLevel(...)`. ruff is pinned and runs in CI.

### Added — user-defined nodes — #64

A node missing from EIDA routing (e.g. AFAD, which is also unknown to ObsPy's
built-in node list) can now be defined by name and endpoint with `add-node`
/ `remove-node`, or via the `EIDA_CUSTOM_NODES` environment variable
(`NAME=URL,...`). User-defined nodes are kept apart from the routing cache, take
precedence over routing, and are shown by `list-nodes`. All services already
talk to the node's URL directly, so no ObsPy registration is needed. `check` now
reports an unknown node as a usage error rather than a traceback.

Alerting around it: `add-node` probes the station/dataselect/availability
services and warns on any that do not answer (`--no-check` skips this); overriding
a routing node is warned about in `add-node`, `list-nodes` and every run; an
unknown node's error lists the known ones; and `consistency` against an
unreachable node now exits 1 with the connection/HTTP error, instead of "No
networks found" and "Report saved locally at: None" with exit 0.

## 0.7.1 — 2026-10-19

### Fixed — a day whose PSD record starts at midnight read as having no PSD — #51

`/coverage` compares the query start strictly, so asking for a start of exactly
the target day's midnight excluded that day's own record — a complete day's
record begins at `00:00:00.000000`. The response carried the *next* day's records
instead, and the day reported no PSD however often it was reprocessed, so `rerun`
answered PERSISTS for days that were already repaired.

The query start now goes back a day, matching the `day + 2` treatment the end
already had. That pulls the previous day's record into the response, and a day
file normally runs past midnight — 185 of 224 NOA records sampled do — so an
overlap test would then have called almost every genuine hole covered.
`_day_covered` therefore keys a record to the day its *start* falls on rather
than testing interval overlap.

Measured against 21 repaired channel-windows at NOA (572 days): 48 days had been
masked by this, concentrated on two streams — one 30-day window was masked on
every single day, so a wholly successful repair read as a total failure.

### Added — rerun re-verifies PSD findings — #51

`rerun` selected rows on the availability/dataselect verdict alone, so a PSD
finding — which sits on a row whose A/D verdict is usually fine — was invisible
to it. A report with 0 A/D inconsistencies and 8 PSD findings printed "No rows
to re-run".

A row is now re-run if either dimension was flagged, and PSD findings get their
own verdict from the same vocabulary by re-querying `/coverage`. `psd_verdict`
is additive and absent on pre-PSD reports; `rerun`'s own `schema_version` goes
to 1.1. `explore --json` is unchanged.

### Added — channel epoch state on every result — #51

Each result records `channel_epoch_end` (None = still recording), shown in the
report and as a sortable column in the viewer as "open" or "closed <date>".
A statement of fact, not an interpretation: whether a closed epoch's missing PSD
matters is for the reader to weigh against the 2024-01-01 requirement.

### Changed — the report is written in plain language — #51

Headings, field labels and the disagreement wording say what they mean rather
than naming internals: "Problems found", "Could not be checked", "Listed as
available: no", "data came back, but it is not listed as available". The PSD
section drops its explanatory prose, and its scores are fractions ("2/3") rather
than percentages, which hid how few windows a score was based on.


### Changed — PSD is checked over the tested window's UTC day — #51

SeedPSD can fail to compute one narrow time window and answer `204` for it even
when the day's file processed correctly. To avoid reporting that as a finding,
`/coverage` is now queried for the whole UTC day the tested window falls in
(exactly 24 h for the usual same-day window) rather than the window padded by
±1 day. The query span is now the same one the verdict is evaluated over.

The query runs to **day + 2**, not day + 1. `/coverage` matches records by
containment rather than overlap, and a day file always runs a second or so past
midnight (`HL.VLI..HHZ` 2026-06-02: `00:00:05.31Z → 2026-06-03T00:00:02.50Z`).
Asking for exactly `[day, day+1)` therefore excludes the very record being looked
for and the day reads as having no PSD. The day-boundary *start* is what keeps
the previous day's record out, since it begins before the range.

Padding ±12 h around the window instead would not work either: for a window late
in the day it drifts into the next one and can miss a short record early in the
target day.


## 0.7.0 — 2026-08-26

### Added — `rerun` command — #55

Re-verify the inconsistencies of a report against the live services, without the
boundary walk or dmtri output that `explore` produces:

```
eida-consistency rerun [REPORT] [-i N ...] [--all] [--json] [--verbose]
```

Defaults to the latest report and its inconsistent rows; `--all` re-checks every
row. Reports a verdict per row — `PERSISTS` / `RESOLVED` / `SKIPPED`, plus
`CONSISTENT` / `REGRESSED` under `--all`. Read-only (`--json` for machine
output). The report loader and window-check core are now shared with `explore`
(`reverify.py`); `explore`'s behavior is unchanged.

### Fixed — generated reports no longer carry a broken viewer link — #50

Every generated Markdown report opened with an *Interactive view* link built
from a hard-coded relative path (`../../viewer.html`). That path is only correct
if the viewer happens to sit two levels above the rendered report page, so on a
published site it was a 404 in every report. No link is written now: where a
viewer is published, and under what names reports are served, are facts only the
publishing site has, and a site that knows its own layout can emit the link
itself — it is an `<a>` with a `?report=` parameter.

### Changed — viewer readability and colour-blind safety — #50

- The PSD verdict moves out of the triangle cell into its own sortable **PSD**
  column, in words (`✖ must fix ≥2024`, `⚠ pre-2024 gap`, `PSD without data`,
  `consistent`). Sorting is by urgency rather than alphabetical.
- The PSD filter collapses from six options to **consistent** / **inconsistent**.
  An orphan PSD counts as inconsistent; `n/a` rows (no PSD service, or a skipped
  check) belong to neither and appear only under *PSD: all*.
- Palette fixes from a colour-vision audit: light `--warn` failed WCAG AA at
  2.95:1 and is now 6.41:1; dark `--ok`/`--bad` simulated to ΔE 3.1 under
  deuteranopia (indistinguishable) and now separate at 10.2. Coverage-timeline
  gap bands carry diagonal hatching as well as a red tint, so they survive
  red-green colour vision, which flattened the tint into the track grey.

### Removed — seeds (breaking) — #52

The seed mechanism is removed entirely. A seed could never reliably reproduce a
run: the node's live inventory drifts over time, so the same seed selects
different channels later. Reproduce a finding instead by replaying its exact
window with `explore` or `check` (deterministic).

- `--seed` is removed from the `consistency` command. Passing it now errors
  (`No such option: --seed`) instead of warning.
- `run_consistency_check()` no longer accepts a `seed` argument.
- Reports no longer carry `summary.seed`. Use `summary.timestamp` as the audit
  anchor.
- Report filenames change the trailing seed slot to microseconds:
  `{node}_{YYYYMMDD}_{HHMMSS}_{ffffff}.{ext}`. The 4-part underscore shape and a
  numeric final field are preserved, so filename parsers keep working. The
  `.json` and `.md` of one run still share a stem (both derived from the report
  timestamp).

Old reports that still contain a `seed` field continue to load everywhere;
`compare`, `explore`, and the viewer never read it, and the multi-report
markdown regenerator shows the legacy seed only when present.

> **Note:** downstream consumers (Oculus crawler, dmtri) may parse `summary.seed`
> or the filename's seed field. Confirm with the Oculus admins before releasing.
