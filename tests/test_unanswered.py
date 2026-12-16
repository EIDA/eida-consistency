"""A service that did not answer has not said "no data" (#71).

Timeouts, dropped connections, 5xx and 429 give no verdict; a real answer
(204, 404, ...) still does.
"""

import json

import pytest
import requests

import eida_consistency.services.availability as av
import eida_consistency.services.dataselect as ds
from eida_consistency import explorer, runner
from eida_consistency.core import checker
from eida_consistency.core.consistency import classify_consistency
from eida_consistency.core.formatter import format_result

WINDOW = ("2025-10-04T23:41:51", "2025-10-04T23:51:51")
SPAN = [{"start": WINDOW[0], "end": WINDOW[1], "samplerate": "100"}]
DATA = {"success": True, "status": "OK", "type": "SingleTrace", "debug": "", "url": "http://ds",
        "segments": [(*WINDOW, 100.0)]}


def _reply(code, body=b"Error page"):
    def get(url, *a, **k):
        r = requests.Response()
        r.status_code, r.url, r._content = code, url, body
        return r
    return get


def _fail(exc):
    def get(*a, **k):
        raise exc
    return get


NO_ANSWER = {
    "timeout": (_fail(requests.ReadTimeout("slow")), 0),
    "connection": (_fail(requests.ConnectionError("down")), 0),
    "429": (_reply(429), 429),
    "500": (_reply(500), 500),
    "504": (_reply(504), 504),
}


# --- availability did not answer ---

@pytest.mark.parametrize("case", NO_ANSWER)
def test_availability_failure_gives_no_verdict(monkeypatch, case):
    get, status = NO_ANSWER[case]
    monkeypatch.setattr(requests, "get", get)
    res = av.check_availability_query("http://x/", "NL", "G613", "HHZ", *WINDOW)
    assert res["status"] == status
    c = classify_consistency(res["spans"], DATA, WINDOW, res["status"])
    assert (c["consistent"], c["scoreable"]) == (None, False)
    assert (c["status"], c["reason"]) == ("Skipped", "TransientAvailabilityFailure")


@pytest.mark.parametrize("code", [204, 400, 403, 404])
def test_availability_real_answer_still_counts(monkeypatch, code):
    monkeypatch.setattr(requests, "get", _reply(code))
    res = av.check_availability_query("http://x/", "NL", "G613", "HHZ", *WINDOW)
    assert res["status"] == code
    assert classify_consistency(res["spans"], DATA, WINDOW, res["status"])["consistent"] is False


def test_run_skips_the_window_and_says_why(monkeypatch, tmp_path):
    cand = {"network": "NL", "station": "G613", "channel": "HHZ", "location": "",
            "starttime": "2025-01-01T00:00:00", "endtime": "2025-12-01T00:00:00"}
    monkeypatch.setattr(runner, "load_node_url", lambda node: "http://x/")
    monkeypatch.setattr(runner, "fetch_candidates", lambda *a, **k: [cand])
    monkeypatch.setattr(checker.random, "randint", lambda a, b: a)
    monkeypatch.setattr(requests, "get", _reply(504))
    monkeypatch.setattr(runner, "dataselect", lambda *a, **k: DATA)
    path = runner.run_consistency_check("ODC", epochs=1, check_psd=False, report_dir=tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    s = report["summary"]
    assert (s["total_inconsistent"], s["total_transient"], s["total_evaluated"]) == (0, 1, 0)
    text = path.with_suffix(".md").read_text(encoding="utf-8")
    assert "| ? | Y | `TransientAvailabilityFailure` |" in text


def test_console_does_not_claim_there_is_no_availability():
    c = classify_consistency([], DATA, WINDOW, 504)
    out = format_result(1, "http://av", False, DATA, {}, c)
    assert "Availability: ⚪ (no answer)" in out
    assert "Consistent:   ⚪ (Skipped: TransientAvailabilityFailure)" in out


@pytest.mark.parametrize(("code", "expected"), [(504, None), (204, False)])
def test_rerun_and_explore_follow_the_same_rule(monkeypatch, code, expected):
    monkeypatch.setattr(requests, "get", _reply(code))
    monkeypatch.setattr(explorer, "dataselect", lambda *a, **k: DATA)
    t0, t1 = explorer._parse_iso(WINDOW[0]), explorer._parse_iso(WINDOW[1])
    assert explorer._check_window("http://x/", "NL", "G613", "HHZ", "", t0, t1) is expected


# --- dataselect said "too many requests" ---

@pytest.mark.parametrize("body", [b"Slow down", b""])
@pytest.mark.parametrize("code", [429, 503])
def test_dataselect_refusal_gives_no_verdict(monkeypatch, code, body):
    """Also with an empty body, which must not be mistaken for "no data"."""
    monkeypatch.setattr(ds, "Client", _fail(ValueError("client gave up")))
    monkeypatch.setattr(requests, "get", _reply(code, body))
    monkeypatch.setattr(ds.time, "sleep", lambda s: None)
    res = ds.dataselect("http://x/", "NL", "G613", "HHZ", *WINDOW)
    assert res["status"] == f"HTTP {code}"
    c = classify_consistency(SPAN, res, WINDOW, 200)
    assert (c["consistent"], c["reason"]) == (None, "TransientDataselectFailure")
