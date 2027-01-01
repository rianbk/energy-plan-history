"""Save every published Australian energy plan, one JSON file per plan.

Each run reads every retailer's plan list, then downloads the plans that are new or have a
new lastUpdated, plus a rotating share of the rest in case a change was not dated.
Git history is the archive. Standard library only.
"""

import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

HOST = "https://cdr.energymadeeasy.gov.au"
REGISTER = "https://api.cdr.gov.au/cdr-register/v1/energy/data-holders/brands/summary"
LIST_VERSION, DETAIL_VERSION = 1, 3
PAGE_SIZES = (1000, 700, 900, 600)
WORKERS = 5
RECHECK_DAYS = 14
BRISBANE = timezone(timedelta(hours=10))
ROOT = Path(__file__).parent
MARK = "\ue000"  # private character wrapped around decimals while in memory


class Refused(Exception):
    """The server asked us to stop."""


stop = threading.Event()


def parse(text: str | bytes) -> dict:
    """Read JSON, remembering how each decimal number was written."""
    return json.loads(text, parse_float=lambda number: f"{MARK}{number}{MARK}")


def render(data: object) -> str:
    """One field per line, with decimal numbers written as they arrived."""
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    return re.sub(f'"{MARK}([^"{MARK}]+){MARK}"', r"\1", text)


def fetch(url: str, version: int) -> dict:
    return request(url, version, version)[0]


def request(url: str, version: int, lowest: int) -> tuple[dict, str]:
    """Get JSON and its version, retrying brief faults and stopping politely when refused."""
    headers = {
        "x-v": str(version),
        "x-min-v": str(lowest),
        "Accept": "application/json",
        "User-Agent": "energy-plan-history",
    }
    for attempt in range(4):
        if stop.is_set():
            raise Refused("stopped after an earlier refusal")
        try:
            ask = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(ask, timeout=60) as response:
                return parse(response.read()), response.headers.get("x-v") or "unknown"
        except urllib.error.HTTPError as e:
            if e.code == 406:
                stop.set()
                raise Refused(f"version {version} is no longer supported") from e
            if e.code in (403, 429) and attempt == 3:
                stop.set()
                raise Refused(f"HTTP {e.code}") from e
            if e.code not in (403, 429) and e.code < 500 or attempt == 3:
                raise
            wait = e.headers.get("Retry-After", "")
            time.sleep(min(int(wait), 120) if wait.isdigit() else 5 * 3**attempt)
        except (OSError, ValueError):  # dropped connections and cut-off replies
            if attempt == 3:
                raise
            time.sleep(5 * 3**attempt)
    raise AssertionError("unreachable")


def dump(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(data), encoding="utf-8")


def retailers(root: Path) -> list[str]:
    """Our list, plus any retailer the official register has added."""
    names = set((root / "retailers.txt").read_text().split())
    try:
        text = json.dumps(fetch(REGISTER, 1))
        found = set(re.findall(r"cdr\.energymadeeasy\.gov\.au/([a-z0-9-]+)", text))
    except (OSError, ValueError, Refused) as e:
        print(f"register not read: {e}")
        found = set()
    if found - names:
        print("new retailers:", *sorted(found - names))
        names |= found
        (root / "retailers.txt").write_text("\n".join(sorted(names)) + "\n")
    return sorted(names)


def plan_list(retailer: str) -> list[dict]:
    """Every listed plan as published, in plan id order. Raises unless all were read.

    Plans can move between pages while we read, so one shows twice and another not at all.
    Reading again with other page sizes finds the missing ones.
    """
    url = f"{HOST}/{retailer}/cds-au/v1/energy/plans?type=ALL&fuelType=ALL"
    plans: dict[str, dict] = {}
    for size in PAGE_SIZES:
        page = 1
        while True:
            reply = fetch(f"{url}&page-size={size}&page={page}", LIST_VERSION)
            plans |= {p["planId"]: p for p in reply["data"]["plans"]}
            if page >= reply["meta"]["totalPages"]:
                break
            page += 1
        if len(plans) >= reply["meta"]["totalRecords"]:
            return [plans[p] for p in sorted(plans)]
    raise ValueError(f"read {len(plans)} of {reply['meta']['totalRecords']} plans")


def file_for(root: Path, retailer: str, plan_id: str) -> Path:
    return root / "plans" / retailer / f"{quote(plan_id, safe='@ ')}.json"


def is_due(path: Path, plan_id: str, updated: str, day: int) -> bool:
    if not path.exists() or zlib.crc32(plan_id.encode()) % RECHECK_DAYS == day % RECHECK_DAYS:
        return True
    return json.loads(path.read_text(encoding="utf-8")).get("lastUpdated") != updated


def plain(value: object) -> object:
    """A single value without the decimal marks."""
    return value.strip(MARK) if isinstance(value, str) else value


def same(old: object, new: object) -> bool:
    """Equal, treating a number written two ways (1.1 and 1.10) as unchanged."""
    if all(isinstance(v, str) and v.startswith(MARK) for v in (old, new)):
        return float(plain(old)) == float(plain(new))
    return type(old) is type(new) and old == new


def compare(old: object, new: object, path: str = "") -> list[dict]:
    """What changed between two versions of a plan, one entry per field."""
    if isinstance(old, dict) and isinstance(new, dict):
        names = [*old, *(k for k in new if k not in old)]
        pairs = [(f"{path}.{k}".lstrip("."), old.get(k), new.get(k)) for k in names]
    elif isinstance(old, list) and isinstance(new, list):
        if not any(isinstance(v, dict | list) for v in old + new):  # such as postcodes
            gone = [plain(v) for v in old if v not in new]
            extra = [plain(v) for v in new if v not in old]
            return [{"field": path, "removed": gone, "added": extra}] if gone or extra else []
        size = max(len(old), len(new))
        pad = [(v + [None] * size)[:size] for v in (old, new)]
        pairs = [(f"{path}[{n}]", *pair) for n, pair in enumerate(zip(*pad, strict=True))]
    elif same(old, new):
        return []
    else:
        return [{"field": path, "old": strip(old), "new": strip(new)}]
    return [entry for name, a, b in pairs for entry in compare(a, b, name)]


def strip(data: object) -> object:
    """Remove decimal marks throughout, for the change log."""
    if isinstance(data, dict):
        return {k: strip(v) for k, v in data.items()}
    return [strip(v) for v in data] if isinstance(data, list) else plain(data)


def log_entries(old: dict | None, new: dict | None) -> list[dict]:
    """Change log lines for one plan. None means it was not published."""
    if old is None or new is None:
        about = new or old or {}
        return [{"change": "added" if new else "withdrawn", "name": about.get("displayName")}]
    fields = compare(old, new)
    dated = [f for f in fields if f["field"] == "lastUpdated"]
    real = [f for f in fields if f["field"] != "lastUpdated"]
    if real:
        return [{"change": "changed", **f} for f in real]
    return [{"change": "date only", **f} for f in dated]


def newly_listed(root: Path, retailer: str, plans: list[dict]) -> list[tuple[str, str, list[dict]]]:
    """Log plans that were not in the retailer's last list.

    With no earlier list we cannot tell what is new, so the whole retailer gets one line.
    """
    file = root / "lists" / f"{retailer}.json"
    if not file.exists():
        return [(retailer, "", [{"change": "first copy", "plans": len(plans)}])] if plans else []
    before = {p["planId"] for p in parse(file.read_text(encoding="utf-8"))}
    return [
        (retailer, p["planId"], log_entries(None, p)) for p in plans if p["planId"] not in before
    ]


def write_log(root: Path, now: datetime, lines: list[tuple[str, str, list[dict]]]) -> None:
    """Add to this month's file, such as changes/2027-07.jsonl."""
    day = now.astimezone(BRISBANE).date().isoformat()
    text = "".join(
        json.dumps(
            {"date": day, "retailer": retailer, **({"plan": plan} if plan else {}), **e},
            ensure_ascii=False,
        )
        + "\n"
        for retailer, plan, entries in sorted(lines, key=lambda line: line[:2])
        for e in entries
    )
    if text:
        file = root / "changes" / f"{day[:7]}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as out:
            out.write(text)


def describe(data: object, path: str, found: dict[str, set[str]]) -> None:
    """Note every field and the type of value it holds."""
    if isinstance(data, dict):
        found.setdefault(path, set()).add("object")
        for key, value in data.items():
            describe(value, f"{path}.{key}", found)
    elif isinstance(data, list):
        found.setdefault(path, set()).add("list")
        for value in data:
            describe(value, f"{path}[]", found)
    elif data is not None:
        kind = "text"
        if isinstance(data, bool):
            kind = "true/false"
        elif isinstance(data, int) or (isinstance(data, str) and data.startswith(MARK)):
            kind = "number"
        found.setdefault(path, set()).add(kind)


def check_format(root: Path) -> list[str]:
    """Compare the fields in all saved files with last time, and save the new record."""
    found: dict[str, set[str]] = {}
    for folder in ("lists", "plans"):
        for path in (root / folder).rglob("*.json"):
            describe(parse(path.read_text(encoding="utf-8")), folder, found)
    now = {name: sorted(kinds) for name, kinds in sorted(found.items())}
    file = root / "fields.json"
    before = json.loads(file.read_text(encoding="utf-8")) if file.exists() else now
    dump(file, now)
    return (
        [f"new field: {n}" for n in now.keys() - before.keys()]
        + [f"field gone: {n}" for n in before.keys() - now.keys()]
        + [
            f"field type changed: {n}, {before[n]} to {now[n]}"
            for n in now.keys() & before.keys()
            if before[n] != now[n]
        ]
    )


def newer_versions(retailer: str, plan_id: str) -> list[str]:
    """Ask for a version that does not exist yet. The service answers with its newest."""
    url = f"{HOST}/{retailer}/cds-au/v1/energy/plans"
    alerts = []
    for name, link, ours in (
        ("list", f"{url}?type=ALL&page-size=1", LIST_VERSION),
        ("detail", f"{url}/{quote(plan_id, safe='@')}", DETAIL_VERSION),
    ):
        try:
            newest = request(link, 99, 1)[1]
        except (OSError, ValueError, Refused) as e:
            newest = f"not read: {e}"
        if newest != str(ours):
            alerts.append(f"plan {name} version is {newest}, we use {ours}")
    return alerts


def collect(root: Path, names: list[str], now: datetime) -> dict:
    day = now.toordinal()
    failed: dict[str, str] = {}
    log: list[tuple[str, str, list[dict]]] = []
    counts = dict.fromkeys(("listed", "first_copy", "added", "changed", "removed", "checked"), 0)

    def read(retailer: str) -> tuple[str, list[dict] | None]:
        try:
            return retailer, plan_list(retailer)
        except (OSError, ValueError, KeyError, TypeError, Refused) as e:
            failed[retailer] = f"list: {e}"
            return retailer, None

    def save(job: tuple[str, str, Path]) -> str | None:
        retailer, plan_id, path = job
        try:
            url = f"{HOST}/{retailer}/cds-au/v1/energy/plans/{quote(plan_id, safe='@')}"
            data = fetch(url, DETAIL_VERSION)["data"]
            if data["planId"] != plan_id:
                raise ValueError(f"asked for {plan_id}, got {data['planId']}")
        except (OSError, ValueError, KeyError, TypeError, Refused) as e:
            failed[f"{retailer}/{plan_id}"] = str(e)
            return None
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old == render(data):
            return "same"
        dump(path, data)
        if old is not None:
            log.append((retailer, plan_id, log_entries(parse(old), data)))
        return "saved" if old is None else "changed"

    jobs = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for retailer, plans in pool.map(read, names):
            if plans is None:
                continue  # keep what we have
            have = set((root / "plans" / retailer).glob("*.json"))
            if have and not plans:
                failed[retailer] = "list: empty, kept the saved plans"
                continue
            counts["listed"] += len(plans)
            fresh = newly_listed(root, retailer, plans)
            for *_, entries in fresh:
                counts["added"] += entries[0]["change"] == "added"
                counts["first_copy"] += entries[0].get("plans", 0)
            log += fresh
            dump(root / "lists" / f"{retailer}.json", plans)
            files = {
                file_for(root, retailer, p["planId"]): (p["planId"], p["lastUpdated"])
                for p in plans
            }
            for path in have - files.keys():
                old = parse(path.read_text(encoding="utf-8"))
                log.append((retailer, old["planId"], log_entries(old, None)))
                path.unlink()
                counts["removed"] += 1
            jobs += [(retailer, p, f) for f, (p, u) in files.items() if is_due(f, p, u, day)]
        print(f"{counts['listed']} plans listed, downloading {len(jobs)}", flush=True)
        for n, result in enumerate(pool.map(save, jobs), 1):
            if result:
                counts["checked"] += 1
            if result in counts:
                counts[result] += 1
            if n % 2000 == 0:
                print(f"{n} done", flush=True)
    write_log(root, now, log)
    alerts = check_format(root)
    if jobs:
        alerts += newer_versions(*jobs[0][:2])
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "retailers": len(names),
        **counts,
        "format_alerts": sorted(alerts),
        "failed": dict(sorted(failed.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("retailer", nargs="*", help="only these retailers")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    names = args.retailer or retailers(args.root)
    status = collect(args.root, names, datetime.now(UTC))
    dump(args.root / "status.json", status)
    print(json.dumps({**status, "failed": len(status["failed"])}))
    for name, why in list(status["failed"].items())[:20]:
        print(f"::warning::{name}: {why}")
    for alert in status["format_alerts"][:50]:
        print(f"::warning::{alert}")
    return 1 if status["failed"] or status["format_alerts"] else 0


if __name__ == "__main__":
    sys.exit(main())
