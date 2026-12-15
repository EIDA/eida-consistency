from datetime import datetime

import requests

import eida_consistency.services.availability as avail


class DummyResp:
    def __init__(self, text="", status=200, raise_exc=None):
        self.text = text
        self.status_code = status
        self._raise_exc = raise_exc

    def raise_for_status(self):
        if self._raise_exc:
            raise self._raise_exc


# -----------------
# _parse_iso
# -----------------

def test_parse_iso_with_z():
    dt = avail._parse_iso("2024-01-01T00:00:00Z")
    assert isinstance(dt, datetime)
    assert dt.year == 2024

def test_parse_iso_with_offset():
    dt = avail._parse_iso("2024-01-01T00:00:00+00:00")
    assert isinstance(dt, datetime)
    assert dt.tzinfo is not None


# -----------------
# _parse_text_availability
# -----------------

def test_parse_empty_and_comments():
    assert avail._parse_text_availability("") == []
    txt = "# just a comment\n"
    assert avail._parse_text_availability(txt) == []

def test_parse_schema8():
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    spans = avail._parse_text_availability(txt)
    assert len(spans) == 1
    s = spans[0]
    assert s["network"] == "HL"
    assert s["station"] == "STA"
    assert s["location"] == ""  # "--" stripped
    assert s["channel"] == "HHZ"
    assert s["quality"] == "D"
    assert s["samplerate"] == "100.0"

def test_parse_schema7():
    txt = "HL STA -- HHZ 50.0 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    spans = avail._parse_text_availability(txt)
    assert spans[0]["samplerate"] == "50.0"

def test_parse_schema6():
    txt = "HL STA HHZ 20.0 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    spans = avail._parse_text_availability(txt)
    assert spans[0]["channel"] == "HHZ"
    assert spans[0]["samplerate"] == "20.0"

def test_parse_schema5():
    txt = "HL STA HHZ 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    spans = avail._parse_text_availability(txt)
    assert spans[0]["channel"] == "HHZ"
    assert spans[0]["samplerate"] is None

def test_parse_invalid_timestamp_skipped():
    bad_txt = "HL STA HHZ 20.0 not-a-time 2024-01-02T00:00:00Z"
    spans = avail._parse_text_availability(bad_txt)
    assert spans == []

def test_parse_inconsistent_line_skipped():
    # schema detection says 5 fields, but second line has 6
    txt = (
        "HL STA HHZ 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z\n"
        "HL STA HHZ 20.0 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    )
    spans = avail._parse_text_availability(txt)
    # only first line kept
    assert len(spans) == 1


# -----------------
# check_availability_query
# -----------------

def test_check_availability_query_204(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(status=204))
    result = avail.check_availability_query("http://x/", "HL", "STA", "HHZ",
                                            "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert result["status"] == 204
    assert result["ok"] is False
    assert result["spans"] == []

def test_check_availability_query_ok(monkeypatch):
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-03T00:00:00Z"
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text=txt))
    result = avail.check_availability_query("http://x/", "HL", "STA", "HHZ",
                                            "2024-01-01T12:00:00Z", "2024-01-02T12:00:00Z")
    assert result["ok"] is True
    assert result["matched_span"] is not None

def test_check_availability_query_notcovered(monkeypatch):
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-01T01:00:00Z"
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text=txt))
    result = avail.check_availability_query("http://x/", "HL", "STA", "HHZ",
                                            "2024-01-01T02:00:00Z", "2024-01-01T03:00:00Z")
    assert result["ok"] is False
    assert result["matched_span"] is None

def test_check_availability_query_hides_restricted(monkeypatch):
    captured = {}
    def fake_get(url, *a, **k):
        captured["url"] = url
        return DummyResp(text="")
    monkeypatch.setattr(requests, "get", fake_get)
    avail.check_availability_query("http://x/", "HL", "STA", "HHZ",
                                   "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert "includerestricted=FALSE" in captured["url"]

def test_get_availability_spans_hides_restricted(monkeypatch):
    captured = {}
    def fake_get(url, *a, **k):
        captured["url"] = url
        return DummyResp(text="")
    monkeypatch.setattr(requests, "get", fake_get)
    avail.get_availability_spans("http://x/", "HL", "STA", "HHZ",
                                 "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert "includerestricted=FALSE" in captured["url"]

def test_availability_falls_back_when_includerestricted_rejected(monkeypatch):
    """A node that 400s on includerestricted gets a retry without the param."""
    calls = []
    def fake_get(url, *a, **k):
        calls.append(url)
        if "includerestricted" in url:
            return DummyResp(status=400, text="includerestricted should be TRUE or FALSE")
        return DummyResp(text="HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-03T00:00:00Z")
    monkeypatch.setattr(requests, "get", fake_get)
    result = avail.check_availability_query("http://x/", "HL", "STA", "HHZ",
                                            "2024-01-01T12:00:00Z", "2024-01-02T12:00:00Z")
    # first call had the param, second (retry) dropped it
    assert len(calls) == 2
    assert "includerestricted" in calls[0]
    assert "includerestricted" not in calls[1]
    # the retry succeeded and parsed spans
    assert result["ok"] is True

def test_check_availability_query_exception(monkeypatch):
    def bad_get(*a, **k): raise requests.ConnectionError("boom")
    monkeypatch.setattr(requests, "get", bad_get)
    result = avail.check_availability_query("http://x/", "HL", "STA", "HHZ",
                                            "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert result["ok"] is False
    assert result["status"] == 0


# -----------------
# get_availability_spans
# -----------------

def test_get_availability_spans_204(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(status=204))
    spans = avail.get_availability_spans("http://x/", "HL", "STA", "HHZ",
                                         "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert spans == []

def test_get_availability_spans_ok(monkeypatch):
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text=txt))
    spans = avail.get_availability_spans("http://x/", "HL", "STA", "HHZ",
                                         "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert len(spans) == 1

def test_get_availability_spans_exception(monkeypatch):
    def bad_get(*a, **k): raise requests.ConnectionError("fail")
    monkeypatch.setattr(requests, "get", bad_get)
    spans = avail.get_availability_spans("http://x/", "HL", "STA", "HHZ",
                                         "2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    assert spans is None      # no answer, which is not the same as no spans


# -----------------
# check_availability wrapper
# -----------------

def test_check_availability_wrapper(monkeypatch):
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-03T00:00:00Z"
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text=txt))
    ok = avail.check_availability("http://x/", "HL", "STA", "HHZ",
                                  "2024-01-01T12:00:00Z", "2024-01-02T12:00:00Z")
    assert ok is True

def test_check_availability_wrapper_return_url(monkeypatch):
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-03T00:00:00Z"
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text=txt))
    url, ok = avail.check_availability("http://x/", "HL", "STA", "HHZ",
                                       "2024-01-01T12:00:00Z", "2024-01-02T12:00:00Z",
                                       return_url=True)
    assert isinstance(url, str)
    assert ok is True


# -----------------
# day_has_spans — the orphan-PSD day probe
# -----------------

def test_day_has_spans_true_when_spans_returned(monkeypatch):
    txt = "HL STA -- HHZ D 100.0 2024-01-01T00:00:00Z 2024-01-02T00:00:00Z"
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text=txt))
    res = avail.day_has_spans("http://x/", "HL", "STA", "HHZ",
                              "2024-01-01T00:00:00", "2024-01-02T00:00:00")
    assert res["ok"] is True
    assert res["has_spans"] is True
    assert "availability/1/query" in res["url"]


def test_day_has_spans_false_when_no_content(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text="", status=204))
    res = avail.day_has_spans("http://x/", "HL", "STA", "HHZ",
                              "2024-01-01T00:00:00", "2024-01-02T00:00:00")
    assert res["ok"] is True
    assert res["has_spans"] is False


def test_day_has_spans_marks_request_failure_not_empty(monkeypatch):
    # A failed probe must not read as "no data all day" — that would manufacture
    # false orphan-PSD findings.
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(requests, "get", boom)
    res = avail.day_has_spans("http://x/", "HL", "STA", "HHZ",
                              "2024-01-01T00:00:00", "2024-01-02T00:00:00")
    assert res["ok"] is False
    assert res["has_spans"] is False


def test_day_has_spans_marks_http_error_not_empty(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: DummyResp(text="", status=500))
    res = avail.day_has_spans("http://x/", "HL", "STA", "HHZ",
                              "2024-01-01T00:00:00", "2024-01-02T00:00:00")
    assert res["ok"] is False
