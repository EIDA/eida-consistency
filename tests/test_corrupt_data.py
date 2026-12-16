"""A node can serve miniSEED that nobody can decode (#71).

Such a window has data, so it is not "no data", and it cannot be compared, so it
is not a verdict either: it is reported as CorruptData and left out of the score.
"""

import io
import warnings

import numpy as np
import pytest
from obspy import Stream, Trace, UTCDateTime

import eida_consistency.services.dataselect as ds
from eida_consistency import runner
from eida_consistency.core.consistency import classify_consistency, classify_psd
from eida_consistency.report.report import create_report_object, save_report_markdown

WINDOW = ("2008-06-03T06:34:48", "2008-06-03T06:44:48")
CORRUPT = {"success": False, "status": "CorruptData", "type": "Corrupt", "segments": [],
           "url": "http://ds", "debug": ""}


def _corrupt_mseed() -> bytes:
    """Valid record headers around Steim1 frames that no longer decode."""
    rng = np.random.default_rng(0)
    tr = Trace(rng.integers(-5000, 5000, 60000).astype(np.int32),
               {"network": "XX", "station": "BAD", "channel": "HHN",
                "sampling_rate": 100.0, "starttime": UTCDateTime(WINDOW[0])})
    buf = io.BytesIO()
    Stream([tr]).write(buf, format="MSEED", encoding="STEIM1", reclen=4096)
    raw = bytearray(buf.getvalue())
    for rec in range(0, len(raw), 4096):
        raw[rec + 2048:rec + 4096] = bytes(2048)
    return bytes(raw)


class _Resp:
    def __init__(self, content=b"", status=200):
        self.content, self.status_code, self.text = content, status, "error page"


@pytest.fixture
def serve(monkeypatch):
    """Make dataselect receive `content`; returns the list of raw downloads."""
    def _serve(content, status=200):
        calls = []

        def client(*a, **k):
            raise ValueError("client could not decode")

        monkeypatch.setattr(ds, "Client", client)
        monkeypatch.setattr(ds.requests, "get", lambda *a, **k: calls.append(a) or _Resp(content, status))
        monkeypatch.setattr(ds.time, "sleep", lambda s: None)
        return calls
    return _serve


def _query():
    return ds.dataselect("http://fake/", "XX", "BAD", "HHN", *WINDOW)


# --- dataselect ---

def test_corrupt_file_has_its_own_status_and_is_not_retried(serve, caplog):
    calls = serve(_corrupt_mseed())
    with ds.quiet_mseed_warnings(), caplog.at_level("WARNING", logger="eida_consistency"):
        res = _query()
    assert (res["success"], res["status"], res["type"]) == (False, "CorruptData", "Corrupt")
    assert len(calls) == 1
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert res["url"] in caplog.text


@pytest.mark.parametrize("code", [403, 404, 413])
def test_http_error_page_is_not_called_corrupt_data(serve, code):
    serve(b"Error: no such thing", code)
    assert _query()["status"] == f"HTTP {code}"


def test_obspy_decoding_warnings_are_silenced_and_restored(serve):
    serve(_corrupt_mseed())
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        _query()
        assert seen                       # ObsPy really does warn on this file
        seen.clear()
        with ds.quiet_mseed_warnings():
            _query()
        assert not seen
        warnings.warn("unrelated", UserWarning, stacklevel=1)
        assert len(seen) == 1


# --- verdicts ---

@pytest.mark.parametrize("spans", [[], [{"start": WINDOW[0], "end": WINDOW[1]}]])
def test_corrupt_window_gets_no_verdict(spans):
    c = classify_consistency(spans, CORRUPT, WINDOW)
    assert c["consistent"] is None
    assert c["scoreable"] is False
    assert (c["status"], c["reason"]) == ("Skipped", "CorruptData")


def test_corrupt_window_is_not_an_orphan_psd():
    psd = {"success": True, "status": "OK", "day_covered": True}
    c = classify_psd(CORRUPT, psd, WINDOW, day_check=lambda: {"ok": True, "has_spans": False})
    assert (c["status"], c["consistent"]) == ("Skipped", None)


# --- report ---

def _record(idx, **kw):
    return {"index": idx, "url": "http://av", "network": "XX", "station": f"S{idx}", "channel": "HHN",
            "location": "", "available": False, "dataselect_success": False,
            "dataselect_status": "NoData", "dataselect_type": "NoTrace", "dataselect_url": "http://ds/bad",
            "consistent": True, "scoreable": True, "starttime": WINDOW[0], "endtime": WINDOW[1], **kw}


def test_report_separates_corrupt_from_transient(tmp_path):
    skipped = {"consistent": None, "scoreable": False}
    report = create_report_object("N", 3, 600, [
        _record(1),
        _record(2, **skipped, dataselect_status="CorruptData", consistency_reason="CorruptData"),
        _record(3, **skipped, dataselect_status="Timeout", consistency_reason="TransientDataselectFailure"),
    ])
    s = report["summary"]
    assert (s["total_skipped"], s["total_corrupt"], s["total_transient"]) == (2, 1, 1)
    assert s["score"] == 100.0
    text = save_report_markdown(report, tmp_path).read_text(encoding="utf-8")
    corrupt = text.split("## Corrupt data")[1].split("\n## ")[0]
    unchecked = text.split("## Could not be checked")[1].split("\n## ")[0]
    assert "XX.S2" in corrupt and "http://ds/bad" in corrupt and "XX.S3" not in corrupt
    assert "XX.S3" in unchecked and "XX.S2" not in unchecked
    assert "Corrupt data: `1`" in text


# --- one bad window must not cost the whole run ---

def _stub_run(monkeypatch, n):
    cands = [{"network": "XX", "station": f"S{i}", "channel": "HHN", "location": "",
              "starttime": "2008-01-01T00:00:00", "endtime": "2009-01-01T00:00:00"} for i in range(n)]
    results = [(f"http://av?network=XX&station=S{i}&channel=HHN", False, *WINDOW, "", None, [], 204, None)
               for i in range(n)]
    monkeypatch.setattr(runner, "load_node_url", lambda node: "http://fake/")
    monkeypatch.setattr(runner, "fetch_candidates", lambda *a, **k: cands)
    monkeypatch.setattr(runner, "check_candidate", lambda *a, **k: (results, {}))


def test_unexpected_failure_in_one_window_keeps_the_report(monkeypatch, tmp_path, caplog):
    import json
    _stub_run(monkeypatch, 3)

    def flaky(base, net, sta, *a, **k):
        if sta == "S1":
            raise RuntimeError("surprise")
        return {**CORRUPT, "status": "NoData", "type": "NoTrace"}

    monkeypatch.setattr(runner, "dataselect", flaky)
    path = runner.run_consistency_check("N", epochs=3, check_psd=False, report_dir=tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert {r["station"] for r in report["results"]} == {"S0", "S2"}
    assert report["summary"]["total_errors"] == 1
    assert "XX.S1" in caplog.text and "surprise" in caplog.text


def test_failure_of_every_window_is_raised(monkeypatch, tmp_path):
    """An empty report would look like a clean run; the caller must hear about it."""
    _stub_run(monkeypatch, 2)

    def broken(*a, **k):
        raise RuntimeError("surprise")

    monkeypatch.setattr(runner, "dataselect", broken)
    with pytest.raises(RuntimeError, match="surprise"):
        runner.run_consistency_check("N", epochs=2, check_psd=False, report_dir=tmp_path)
    assert not list(tmp_path.iterdir())
