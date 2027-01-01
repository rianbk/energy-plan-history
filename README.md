# Energy plan history

A daily copy of every energy plan published through Australia's Consumer Data Right, so that
changes can be followed over time. The official service only shows current plans.

- `plans/<retailer>/<plan id>.json`: each plan as published, electricity and gas, home and business.
- `status.json`: when the last run happened, what changed and anything that could not be read.
- `retailers.txt`: the retailers checked. New ones in the official register are added automatically.

**The history is in git.** A changed plan is a new version of its file, and a withdrawn plan is a
deleted file. To see one plan's changes:

```bash
git log -p -- plans/origin/<plan id>.json
```

## How it works

GitHub Actions runs `collect.py` once a day. It reads every retailer's plan list, then downloads
plans that are new or have a new `lastUpdated`. It also downloads a different fourteenth of all
plans each day, to catch changes that were not dated. If a retailer's list cannot be read, or is
suddenly empty, its saved plans are kept.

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
retailer. The code is under the MIT licence, which does not cover the data in `plans/`.
