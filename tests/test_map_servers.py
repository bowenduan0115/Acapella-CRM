"""The free map servers are often busy: searches fall back to other servers and retry."""
import pytest

from crm import sourcing


class FakeResponse:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


def _serve(monkeypatch, app, answers):
    """answers: {url: [responses in order]}; records which servers were asked."""
    asked = []

    def post(url, **kwargs):
        asked.append(url)
        return answers[url].pop(0)

    monkeypatch.setattr(sourcing.requests, "post", post)
    monkeypatch.setattr(sourcing.time, "sleep", lambda s: None)
    app.config["OVERPASS_URL"] = "https://a/api,https://b/api"
    return asked


def test_falls_back_to_the_next_server_when_one_is_busy(app, monkeypatch):
    asked = _serve(monkeypatch, app, {
        "https://a/api": [FakeResponse(504)],
        "https://b/api": [FakeResponse(200, {"elements": [{"id": 1}]})],
    })
    with app.app_context():
        assert sourcing.overpass("q") == [{"id": 1}]
    assert asked == ["https://a/api", "https://b/api"]


def test_html_error_pages_and_timed_out_queries_count_as_failures(app, monkeypatch):
    notes = []
    _serve(monkeypatch, app, {
        "https://a/api": [FakeResponse(200, None, "<html>runtime error</html>"), FakeResponse(429)],
        "https://b/api": [FakeResponse(200, {"elements": [], "remark": "runtime error: Query timed out"}),
                          FakeResponse(200, {"elements": [{"id": 2}]})],
    })
    with app.app_context():
        assert sourcing.overpass("q", on_wait=notes.append) == [{"id": 2}]
    assert len(notes) == 1 and "busy" in notes[0]


def test_gives_up_with_a_clear_message(app, monkeypatch):
    _serve(monkeypatch, app, {"https://a/api": [FakeResponse(504)] * 4, "https://b/api": [FakeResponse(503)] * 4})
    with app.app_context(), pytest.raises(sourcing.SourcingError, match="all busy"):
        sourcing.overpass("q")


def test_too_big_area_suggests_searching_in_steps(app, monkeypatch):
    timed_out = {"elements": [], "remark": "runtime error: Query timed out in \"query\" at line 1 after 181 seconds."}
    _serve(monkeypatch, app, {"https://a/api": [FakeResponse(200, timed_out)] * 4,
                              "https://b/api": [FakeResponse(504)] * 4})
    with app.app_context(), pytest.raises(sourcing.SourcingError, match="smaller radius"):
        sourcing.overpass("q")


def _school(i, miles):
    return {"type": "node", "id": i, "lat": 41.3 + miles / 69.0, "lon": -72.9,
            "tags": {"name": f"School {i}", "amenity": "school"}}


def test_known_venues_dont_use_up_the_per_category_limit():
    elements = [_school(i, i) for i in range(1, 6)]   # 1..5 miles out
    first = sourcing.parse_elements(elements, 41.3, -72.9, ["school"], max_per_category=2)
    assert [p["name"] for p in first] == ["School 1", "School 2"]
    # Searching wider: the two we already have stay, and the next two out are added.
    wider = sourcing.parse_elements(elements, 41.3, -72.9, ["school"], max_per_category=2,
                                    known={"node/1", "node/2"})
    assert [p["name"] for p in wider] == ["School 1", "School 2", "School 3", "School 4"]
