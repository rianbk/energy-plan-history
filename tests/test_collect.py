import email.message
import io
import json
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import pytest

import collect

NOW = datetime(2027, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(collect, "newer_versions", lambda *_: [])
    monkeypatch.setattr(collect.time, "sleep", lambda _: None)
    monkeypatch.setattr(collect, "stop", collect.threading.Event())


def answer(monkeypatch, *replies):
    """Replace the network. Each reply is an error code or (body, version)."""
    queue, asked = list(replies), []

    def urlopen(request, timeout):
        asked.append(request.full_url)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        headers = email.message.Message()
        if isinstance(reply, int):
            raise urllib.error.HTTPError(request.full_url, reply, "no", headers, io.BytesIO())
        response = io.BytesIO(reply[0])
        headers["x-v"] = reply[1]
        response.headers = headers
        return response

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return asked


def serve(monkeypatch, plans, broken=()):
    """Stand in for the API. plans maps id to (lastUpdated, price)."""
    asked = []

    def fetch(url, version):
        if "?" in url:
            if "list" in broken:
                raise OSError("down")
            rows = [{"planId": p, "lastUpdated": u} for p, (u, _) in plans.items()]
            return {
                "data": {"plans": rows},
                "meta": {"totalPages": 1, "totalRecords": len(rows)},
            }
        plan_id = url.rsplit("/", 1)[1]
        asked.append(plan_id)
        updated, price = plans[plan_id]
        return {"data": {"planId": plan_id, "lastUpdated": updated, "price": price}}

    monkeypatch.setattr(collect, "fetch", fetch)
    return asked


def saved(root):
    files = (root / "plans").rglob("*.json")
    return {f.stem: json.loads(f.read_text())["price"] for f in files}


def test_adds_changes_and_removes(tmp_path, monkeypatch):
    monkeypatch.setattr(collect.zlib, "crc32", lambda _: NOW.toordinal() + 1)  # no recheck today
    serve(monkeypatch, {"A@EME": ("1", 10), "B@EME": ("1", 20)})
    status = collect.collect(tmp_path, ["r"], NOW)
    assert (status["first_copy"], status["added"]) == (2, 0)
    asked = serve(monkeypatch, {"A@EME": ("2", 11), "C@EME": ("1", 30)})
    status = collect.collect(tmp_path, ["r"], NOW)
    assert (status["added"], status["changed"], status["removed"]) == (1, 1, 1)
    assert saved(tmp_path) == {"A@EME": 11, "C@EME": 30}
    asked.clear()
    assert collect.collect(tmp_path, ["r"], NOW)["checked"] == 0
    assert asked == []


def test_recheck_finds_a_change_without_a_new_date(tmp_path, monkeypatch):
    monkeypatch.setattr(collect.zlib, "crc32", lambda _: NOW.toordinal())
    serve(monkeypatch, {"A@EME": ("1", 10)})
    collect.collect(tmp_path, ["r"], NOW)
    serve(monkeypatch, {"A@EME": ("1", 99)})
    assert collect.collect(tmp_path, ["r"], NOW)["changed"] == 1


def test_failed_or_empty_list_never_deletes(tmp_path, monkeypatch):
    serve(monkeypatch, {"A@EME": ("1", 10)})
    collect.collect(tmp_path, ["r"], NOW)
    serve(monkeypatch, {}, broken=("list",))
    assert collect.collect(tmp_path, ["r"], NOW)["failed"]
    serve(monkeypatch, {})
    assert collect.collect(tmp_path, ["r"], NOW)["failed"]
    assert saved(tmp_path) == {"A@EME": 10}


def test_numbers_and_text_are_kept_as_published():
    text = '{"a": 1.10, "b": 1e-7, "c": 10, "d": "0.50", "e": "25\u00a2", "f": null, "g": true}'
    shown = collect.render(collect.parse(text))
    assert [line.strip(" ,") for line in shown.splitlines()[1:-1]] == text[1:-1].split(", ")


def test_refusal_retries_then_stops_everything(monkeypatch):
    asked = answer(monkeypatch, 429)
    with pytest.raises(collect.Refused):
        collect.fetch("https://x", 3)
    with pytest.raises(collect.Refused):
        collect.fetch("https://y", 3)
    assert asked == ["https://x"] * 4


def test_brief_fault_recovers(monkeypatch):
    answer(monkeypatch, 503, (b"cut off", "3"), (b'{"ok": 1}', "3"))
    assert collect.fetch("https://x", 3) == {"ok": 1}


def test_retired_version_stops_at_once(monkeypatch):
    asked = answer(monkeypatch, 406)
    with pytest.raises(collect.Refused, match="no longer supported"):
        collect.fetch("https://x", 3)
    assert len(asked) == 1


def test_newer_version_is_reported(monkeypatch):
    monkeypatch.undo()
    answer(monkeypatch, (b"{}", "1"), (b"{}", "4"))
    assert collect.newer_versions("r", "A@EME") == ["plan detail version is 4, we use 3"]


def test_wrong_reply_never_replaces_a_plan(tmp_path, monkeypatch):
    serve(monkeypatch, {"A@EME": ("1", 10)})
    collect.collect(tmp_path, ["r"], NOW)
    serve(monkeypatch, {"A@EME": ("2", 11)})
    good = collect.fetch
    for bad in ({"errors": []}, {"data": None}, {"data": {"planId": "B@EME"}}):
        monkeypatch.setattr(collect, "fetch", lambda u, v, b=bad: good(u, v) if "?" in u else b)
        assert collect.collect(tmp_path, ["r"], NOW)["failed"]
        assert saved(tmp_path) == {"A@EME": 10}


def test_format_changes_are_saved_and_reported_once(tmp_path, monkeypatch):
    serve(monkeypatch, {"A@EME": ("1", 10)})
    assert collect.collect(tmp_path, ["r"], NOW)["format_alerts"] == []
    serve(monkeypatch, {"A@EME": ("2", {"cents": 10})})
    assert collect.collect(tmp_path, ["r"], NOW)["format_alerts"] == [
        "field type changed: plans.price, ['number'] to ['object']",
        "new field: plans.price.cents",
    ]
    assert saved(tmp_path) == {"A@EME": {"cents": 10}}
    assert collect.collect(tmp_path, ["r"], NOW)["format_alerts"] == []


def test_new_retailer_in_the_register_is_added(tmp_path, monkeypatch):
    (tmp_path / "retailers.txt").write_text("agl\n")
    uri = "https://cdr.energymadeeasy.gov.au/newco"
    monkeypatch.setattr(collect, "fetch", lambda *_: {"data": [{"publicBaseUri": uri}]})
    assert collect.retailers(tmp_path) == ["agl", "newco"]
    assert (tmp_path / "retailers.txt").read_text() == "agl\nnewco\n"


def changes(root):
    return [json.loads(line) for line in (root / "changes/2027-01.jsonl").read_text().splitlines()]


def test_change_log(tmp_path, monkeypatch):
    monkeypatch.setattr(collect.zlib, "crc32", lambda _: NOW.toordinal() + 1)
    serve(monkeypatch, {"A@EME": ("1", 10), "B@EME": ("1", 20), "D@EME": ("1", 5)})
    collect.collect(tmp_path, ["r"], NOW)
    first = {"date": "2027-01-01", "retailer": "r", "change": "first copy", "plans": 3}
    assert changes(tmp_path) == [first]
    serve(monkeypatch, {"A@EME": ("2", 11), "C@EME": ("1", 30), "D@EME": ("2", 5)})
    collect.collect(tmp_path, ["r"], NOW)
    common = {"date": "2027-01-01", "retailer": "r"}
    assert changes(tmp_path)[1:] == [
        common | {"plan": "A@EME", "change": "changed", "field": "price", "old": 10, "new": 11},
        common | {"plan": "B@EME", "change": "withdrawn", "name": None},
        common | {"plan": "C@EME", "change": "added", "name": None},
        common
        | {"plan": "D@EME", "change": "date only", "field": "lastUpdated", "old": "1", "new": "2"},
    ]


def test_compare_nested_fields():
    old = collect.parse('{"a": {"rates": [{"c": 1.1}, {"c": 2.5}]}, "post": ["1", "2"], "x": "y"}')
    new = collect.parse('{"a": {"rates": [{"c": 1.10}, {"c": 2.6}]}, "post": ["2", "3"], "z": 0}')
    assert collect.compare(old, new) == [
        {"field": "a.rates[1].c", "old": "2.5", "new": "2.6"},
        {"field": "post", "removed": ["1"], "added": ["3"]},
        {"field": "x", "old": "y", "new": None},
        {"field": "z", "old": None, "new": 0},
    ]


def test_log_uses_the_brisbane_date(tmp_path):
    late = datetime(2027, 1, 31, 17, 23, tzinfo=UTC)
    collect.write_log(tmp_path, late, [("r", "A", [{"change": "added"}])])
    assert (tmp_path / "changes/2027-02.jsonl").exists()


def test_plans_hidden_between_pages_are_found(monkeypatch):
    def fetch(url, version):
        ids = ["A", "B", "B"] if "page-size=1000" in url else ["A", "B", "C"]
        plans = [{"planId": i} for i in ids]
        return {"data": {"plans": plans}, "meta": {"totalPages": 1, "totalRecords": 3}}

    monkeypatch.setattr(collect, "fetch", fetch)
    assert [p["planId"] for p in collect.plan_list("r")] == ["A", "B", "C"]
    monkeypatch.setattr(collect, "PAGE_SIZES", (1000,))
    with pytest.raises(ValueError, match="2 of 3"):
        collect.plan_list("r")


def test_late_retailer_or_download_is_not_logged_as_added(tmp_path, monkeypatch):
    serve(monkeypatch, {"A@EME": ("1", 10)})
    collect.collect(tmp_path, ["r"], NOW)
    good = collect.fetch
    down = lambda u, v: good(u, v) if "?" in u else {}
    monkeypatch.setattr(collect, "fetch", down)
    collect.collect(tmp_path, ["r", "late"], NOW)
    serve(monkeypatch, {"A@EME": ("1", 10)})
    collect.collect(tmp_path, ["r", "late"], NOW)
    assert [(c["retailer"], c["change"]) for c in changes(tmp_path)] == [
        ("r", "first copy"),
        ("late", "first copy"),
    ]
    assert len(list((tmp_path / "plans/late").iterdir())) == 1
