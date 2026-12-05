# Campaigns

Each `*_campaign` folder feeds one MapRoulette challenge. Its README says what the
campaign looks for and how its tasks are chosen; its `maproulette_tasks.ipynb` writes the
tasks to the `maproulette_tasks_*.geojson` next to it. A round goes: run the notebook,
commit the task file, then upload it in MapRoulette under "Update tasks".

Since December 2026 MapRoulette no longer fetches tasks from a URL, and the upload has
one fixed behaviour: a task whose id is in the file is updated and keeps its status, a new
id becomes a new task, and every open task (Created, Skipped, Too_Hard) whose id is
missing gets closed with status 9, "Disabled". A campaign that wants some open tasks left
alone puts them back into the file, as the access-restrictions campaign does with its
skipped ones.

## Status

<!-- campaign-overview:start -->
As of 2026-12-05. The counts change every day; the challenge link shows them live.

| Campaign | Challenge | Last round | OSM | Rebuilt | Tasks | Done | Open | Fixed | Not an issue | Already fixed | Too hard | Skipped | Closed by upload |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Cycleway signs](cycleway_complete_campaign/) | [52916](https://maproulette.org/browse/challenges/52916) | 2026-12-05 | 2026-12-04 | 2026-12-05 | 1,064 | 99% | 10 | 811 | 206 | 35 | 0 | 0 | 2 |
| [Cycleway markings](cycleway_complete_marking_campaign/) | [53882](https://maproulette.org/browse/challenges/53882) | 2026-12-05 | 2026-12-04 | 2026-12-05 | 1,080 | 55% | 411 | 392 | 86 | 34 | 0 | 0 | 157 |
| [Access restrictions](access_restrictions_campaign/) | [54768](https://maproulette.org/browse/challenges/54768) | 2026-12-05 | 2026-12-04 | 2026-12-05 | 4,569 | 31% | 1,739 | 1,059 | 222 | 124 | 116 | 1,153 | 156 |
| [Pedestrian crossings](pedestrian_crossing_campaign/) | [53589](https://maproulette.org/browse/challenges/53589) | 2026-10-18 | 2026-10-17 | 2026-10-18 | 368 | 78% | 74 | 248 | 33 | 8 | 3 | 2 | 0 |
| [Tempo 30 near schools](schools_tempo30_campaign/) | [52985](https://maproulette.org/browse/challenges/52985) | 2026-10-18 | 2026-10-17 | 2026-10-18 | 1,025 | 5% | 970 | 28 | 26 | 1 | 0 | 0 | 0 |
| [Maxspeed and accidents](maxspeed_accidents_campaign/) | [57279](https://maproulette.org/browse/challenges/57279) | 2026-10-18 | 2026-10-17 | 2026-10-18 | 390 | 2% | 380 | 8 | 1 | 1 | 0 | 0 | 0 |
| [Zebra crossing markings](pedestrian_crossing_marking_campaign/) | [53697](https://maproulette.org/browse/challenges/53697) (archived) | 2026-10-18 | 2026-10-17 | 2025-11-16 | 68 | 10% | 61 | 0 | 7 | 0 | 0 | 0 | 0 |
<!-- campaign-overview:end -->

- **Last round**: the day of the last commit of the task file.
- **OSM**: the Geofabrik extract the notebook reads (`set_date`).
- **Rebuilt**: the day of the last upload (`lastTaskRefresh`). If it is older than
  *Last round*, the new tasks are not in the challenge yet.
- **Tasks** is every task the challenge holds, from all rounds: an upload keeps the
  closed tasks and adds the new ones. Open, Fixed, Not an issue, Already fixed, Too hard,
  Skipped and Closed by upload add up to it.
- **Closed by upload**: open tasks an upload closed because their id was missing from
  the file (status 9).
- **Done**: Fixed, Not an issue and Already fixed, as a share of all tasks not closed by
  an upload.

The table is written by [`campaign_overview.py`](campaign_overview.py), from public data
only (the MapRoulette API needs no key for it). Run it after a round's upload and commit
the README with the round:

```bash
uv run python use_cases/campaign_overview.py
```
