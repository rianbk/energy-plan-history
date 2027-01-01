import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import collect

NOW = datetime(2027, 1, 1, tzinfo=UTC)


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
    monkeypatch.setattr(
        collect.zlib, "crc32", lambda _: NOW.toordinal() + 1
    )  # no recheck today
    serve(monkeypatch, {"A@EME": ("1", 10), "B@EME": ("1", 20)})
    assert collect.collect(tmp_path, ["r"], NOW)["added"] == 2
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
