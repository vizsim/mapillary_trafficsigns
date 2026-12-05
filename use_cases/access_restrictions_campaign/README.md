# Access restrictions campaign — traffic signs

**Last updated:** 2026-10-18

Finds prohibition signs detected by Mapillary — DE:250, 251, 253, 254, 255, 259, 260 —
where no OSM way within 30 m carries a tag for the traffic the sign is about, and turns them
into tasks for MapRoulette. Built like the `maproulette_*` pipeline of the
[cycleway campaigns](../cycleway_complete_campaign/README.md) and the
[pedestrian-crossing campaign](../pedestrian_crossing_campaign/README.md).

| | |
| --- | --- |
| **Produces** | tasks for MapRoulette challenge 54768 |
| **Triggered by** | a human, when a new round is due |
| **Runs in** | the repo's uv env (`uv sync` in the repo root) |
| **Needs** | the `osmium` CLI, a Mapillary token |

The steps live in [`../campaign.py`](../campaign.py), shared with the other campaigns; what
is specific to this one — the signs, which OSM keys count for each, the task text — in
[`../ar_campaign.py`](../ar_campaign.py). Tests are next to them in `../test_*.py`.

---

## Pipeline

```text
../0_prepare_osm_network.ipynb          ← shared with the other campaigns
    Geofabrik PBF → osmium tags-filter w/access w/vehicle w/motor_vehicle ...
    →  ../utils/processed_osm_files/processed_access_restrictions_germany_<date>.parquet

maproulette_tasks.ipynb
    →  maproulette_tasks_missing-access-restrictions.geojson   (uploaded by hand in MapRoulette)
```

> **Mind `set_date`.** It appears in both notebooks and has to match. Geofabrik keeps daily
> extracts for only about 90 days.

A new round: run the notebook, commit the GeoJSON, then upload it in MapRoulette under
"Update tasks". MapRoulette no longer fetches tasks from a URL (December 2026). The upload
closes the skipped and too-hard tasks on purpose (see below). Uploading through the API instead
is built in, but waits for MapRoulette — see the
[pedestrian-crossing README](../pedestrian_crossing_campaign/README.md#uploading-through-the-api).

## Selection

| Step | Setting |
| --- | --- |
| Signs | `ar.ZEICHEN` — 250, 251, 253, 254, 255, 259, 260 |
| Last seen after | one year before the run (`campaign.rolling_seen_after`) |
| First to last sighting | at least 9 months |
| Clipped to | the German border |
| No way within 30 m carrying | a key of the sign's group (`ar.SCHLUESSEL`), any value |
| Ways that count | every way with such a key, areas like parking lots included (`nur_strassen = False`) |
| Tasks closed on purpose | on the list `closed_on_purpose.geojson`; a sign with their name or within 30 m is dropped |
| Existing tasks that block | all but Fixed, Created and Disabled, within 30 m (`campaign.blocking_statuses`) |
| Names of tasks in the challenge that are neither Created nor Disabled | dropped — MapRoulette would update that task in place |
| Skipped and Too_Hard tasks | listed, then left out of the file, so the upload closes them |

Which keys count: a no-bicycles sign (254) is answered by `bicycle=*`, `vehicle=*` or
`access=*` on a way nearby, a no-pedestrians sign (259) by `foot=*` or `access=*`, and so on.
The value does not matter, so `bicycle=yes` next to a no-bicycles sign counts as mapped.

Mappers skipped over a thousand tasks of 54768, and those spots are not to come back. Since
05.12.2026 they are not to be shown any more either, nor the tasks marked too hard.

An upload ("Update tasks") closes every open task whose id is missing from the file -
Created, Skipped and Too_Hard alike; they get status 9 (Disabled). MapRoulette reopens a
Disabled task, as Created, if its id is in a later upload. Disabled alone does not say why
a task was closed, so the notebook writes every skipped and too-hard task to
`closed_on_purpose.geojson` (name, position, status, day) before the file is written
(`campaign.record_closed_tasks`), and leaves them out of it. Whatever is on that list stays
out for good: a sign with its name, or within 30 m of it - Mapillary often detects the same
sign again under a new id (`campaign.drop_closed_on_purpose`). To bring a spot back, take it
off the list.

A task closed only because it had gone stale (no longer a candidate) is Disabled but not on
the list. It does not block, and if its sign is a candidate again, it is reopened - that is
why `offene_status` is Created and Disabled here. On 05.12.2026 letting those block would have
cost 59 valid tasks near 156 stale ones. `test_a_task_closed_on_purpose_never_comes_back` in
`../test_campaign.py` holds both rules in place.

Run the notebook right before the upload: a task skipped in between is closed without
being listed.

On the Mapillary data of 14.10.2026 and the OSM extract of 17.10.2026 this gave 2,044 new
tasks, none within 30 m of a skipped one. Most are DE:253 (no heavy goods vehicles) and
DE:250 (no vehicles).

### Open question: do parking lots count?

The OSM extract holds every way with an access key, also areas. As in the 2026 round, they
count: a sign within 30 m of a parking lot tagged `access=private` is taken as mapped. With
`nur_strassen = True` only roads and paths count, which gave **1,054 candidates more** on the
data of 17.10.2026 (4,588 instead of 3,534). About four in five of the ways that made the
difference were `amenity=parking`, the rest mostly playgrounds, gardens and bicycle parkings.
A sign at the entrance of a private parking lot is answered by its `access=private`; a sign on
the road next to it is not.

## What changed from the 2026 round

On the same data and with the same ways, the old notebook and this one pick the same 3,534
signs. The differences:

- **Newest image** from the Graph API instead of `images[-1]`, the last element of an unsorted
  list.
- **Skipped tasks are left alone**, and names of tasks already in the challenge are dropped,
  see above.
- **OSM extract** from the shared notebook: only the eight keys the campaign compares, 541 MB
  instead of 2.3 GB. `maxweight` and its kin were extracted before but never used. The cosmo
  variant is gone.
- **Task text** laid out like the other campaigns, naming the keys that were looked for.
- **No vector tiles any more.** `2_create_pmtiles_…` had no input left - no notebook wrote
  the GeoJSON it converted.
