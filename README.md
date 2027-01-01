# Energy plan history

A daily copy of every energy plan published through Australia's Consumer Data Right, so that
changes can be followed over time. The official service only shows current plans.

- `plans/<retailer>/<plan id>.json`: each plan as published, electricity and gas, home and business.
- `changes/<month>.jsonl`: one line for each change, with old and new values.
- `lists/<retailer>.json`: the summary list each retailer publishes, in plan id order.
- `fields.json`: every field seen and its type, so format changes show up.
- `status.json`: when the last run happened, what changed and anything that could not be read.
- `retailers.txt`: the retailers checked. New ones in the official register are added automatically.

## Following changes

There are two ways to see history.

**The change log** in `changes/` lists what changed, with old and new values. Each line is `added`,
`withdrawn`, `changed` (one line per field) or `date only` (republished with nothing else
different). For example, daily charge changes:

```bash
jq -c 'select(.field // "" | endswith("dailySupplyCharge"))' changes/2027-01.jsonl
```

The first time a retailer is saved there is one `first copy` line, because we cannot tell which
plans are new.

**Git** keeps every saved version of each plan. A changed plan is a new version of its file, and a
withdrawn plan is a deleted file, so its earlier versions can still be read. To see one plan's
versions:

```bash
git log -p -- plans/origin/<plan id>.json
```

Each [monthly release](../../releases) has a copy of all plans and of the complete git history.

## How it works

GitHub Actions runs `collect.py` once a day. It reads every retailer's plan list, then downloads
plans that are new or have a new `lastUpdated`. It also downloads a different fourteenth of all
plans each day, to catch changes that were not dated. If a retailer's list cannot be read, or is
suddenly empty, its saved plans are kept.

### What "as published" means

Every field, value and number is kept as it was sent. Files are laid out with one field per line so
changes are easy to read, and the reply's `links` and `meta` wrapper is left out.

### When the format changes

New fields are saved without any code change. The daily run fails, so GitHub sends an email, when:

- a field appears, disappears or changes type
- a newer version of the official format is available, or ours is retired
- a plan or list cannot be read, or a reply is for the wrong plan

What could be read is still saved, and a bad reply never replaces a good copy.

## Know before you use it

- History starts on 1 January 2027.
- Prices exclude GST, as the [standard](https://consumerdatastandardsaustralia.github.io/standards/) requires.
- Plans are only as complete as the official service. Western Australia and the Northern Territory
  are outside its scope.
- Listings can be wrong or out of date. Check with the retailer before choosing a plan.
- `lastUpdated` can change without the price changing.

## Source and licence

Plan data comes from the
[Australian Energy Regulator's product reference data service](https://www.aer.gov.au/energy-product-reference-data)
and belongs to its owners. This project is not affiliated with or endorsed by the AER or any
retailer. The code is under the MIT licence, which does not cover the data in
`plans/`, `lists/` and `changes/`.
