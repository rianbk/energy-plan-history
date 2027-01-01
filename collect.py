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
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

HOST = "https://cdr.energymadeeasy.gov.au"
REGISTER = "https://api.cdr.gov.au/cdr-register/v1/energy/data-holders/brands/summary"
WORKERS = 5
RECHECK_DAYS = 14
ROOT = Path(__file__).parent


class Refused(Exception):
    """The server asked us to stop."""


stop = threading.Event()


def fetch(url: str, version: int) -> dict:
    """Get JSON, retrying brief faults and giving up politely when refused."""
    headers = {
        "x-v": str(version),
        "x-min-v": "1",
        "Accept": "application/json",
        "User-Agent": "energy-plan-history",
    }
    for attempt in range(4):
        if stop.is_set():
            raise Refused("stopped after an earlier refusal")
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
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
    path.write_text(
        json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )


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


def plan_list(retailer: str) -> dict[str, str]:
    """Plan id to lastUpdated. Raises unless the whole list was read."""
    plans, page = {}, 1
    while True:
        url = f"{HOST}/{retailer}/cds-au/v1/energy/plans"
        reply = fetch(f"{url}?type=ALL&fuelType=ALL&page-size=1000&page={page}", 1)
        plans |= {p["planId"]: p["lastUpdated"] for p in reply["data"]["plans"]}
        if page >= reply["meta"]["totalPages"]:
            break
        page += 1
    if len(plans) != reply["meta"]["totalRecords"]:
        raise ValueError(f"read {len(plans)} of {reply['meta']['totalRecords']} plans")
    return plans


def file_for(root: Path, retailer: str, plan_id: str) -> Path:
    return root / "plans" / retailer / f"{quote(plan_id, safe='@ ')}.json"


def is_due(path: Path, plan_id: str, updated: str, day: int) -> bool:
    if (
        not path.exists()
        or zlib.crc32(plan_id.encode()) % RECHECK_DAYS == day % RECHECK_DAYS
    ):
        return True
    return json.loads(path.read_text(encoding="utf-8")).get("lastUpdated") != updated


def collect(root: Path, names: list[str], now: datetime) -> dict:
    day = now.toordinal()
    failed: dict[str, str] = {}
    counts = dict.fromkeys(("listed", "added", "changed", "removed", "checked"), 0)

    def read(retailer: str) -> tuple[str, dict[str, str] | None]:
        try:
            return retailer, plan_list(retailer)
        except (OSError, ValueError, KeyError, Refused) as e:
            failed[retailer] = f"list: {e}"
            return retailer, None

    def save(job: tuple[str, str, Path]) -> str | None:
        retailer, plan_id, path = job
        try:
            url = f"{HOST}/{retailer}/cds-au/v1/energy/plans/{quote(plan_id, safe='@')}"
            data = fetch(url, 3)["data"]
        except (OSError, ValueError, KeyError, Refused) as e:
            failed[f"{retailer}/{plan_id}"] = str(e)
            return None
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        if old != data:
            dump(path, data)
        return "added" if old is None else "changed" if old != data else "same"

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
            files = {file_for(root, retailer, p): (p, u) for p, u in plans.items()}
            for path in have - files.keys():
                path.unlink()
                counts["removed"] += 1
            jobs += [
                (retailer, p, f) for f, (p, u) in files.items() if is_due(f, p, u, day)
            ]
        print(f"{counts['listed']} plans listed, downloading {len(jobs)}", flush=True)
        for n, result in enumerate(pool.map(save, jobs), 1):
            if result:
                counts["checked"] += 1
            if result in counts:
                counts[result] += 1
            if n % 2000 == 0:
                print(f"{n} done", flush=True)
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "retailers": len(names),
        **counts,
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
    return 1 if status["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
