# Cycleway campaign — traffic signs

**Last updated:** 2026-11-27

Two independent pipelines use this folder: the MapRoulette notebook in it, and the weekly
export for radinfra.de, whose code is [`../radinfra_export.py`](../radinfra_export.py) and
whose output lands in `ts_output/`.
The twin [`../cycleway_complete_marking_campaign/`](../cycleway_complete_marking_campaign/)
does the same for bicycle symbols painted on the road.

| | `maproulette_tasks.ipynb` | `../radinfra_export.py` |
| --- | --- | --- |
| **Produces** | tasks for MapRoulette challenge 52916 | GeoJSON and vector tiles for radinfra.de |
| **Triggered by** | a human, when a new round is due | cron on the server, **Wednesdays 01:00 UTC** |
| **Runs in** | the repo's uv env (`uv sync` in the repo root) | the worker image, built from the same [`uv.lock`](../../uv.lock) |
| **Needs** | the `osmium` CLI, a MapRoulette key, a Mapillary token | only `output/*.parquet` and the motorway file |

The logic of both lives in [`../cw_campaign.py`](../cw_campaign.py), the generic steps in
[`../campaign.py`](../campaign.py), which the
[pedestrian-crossing campaign](../pedestrian_crossing_campaign/README.md) uses too, and the
tiling for radinfra.de, shared with the twin, in [`../vectortiles.py`](../vectortiles.py).
They are tested next to them in `../test_*.py`; the notebook and the export only call them. Why a function
works the way it does is in its docstring.

---

## `maproulette_*` — tasks for mappers

Finds traffic signs that mandate cycling infrastructure where OpenStreetMap has none
nearby.

```text
../0_prepare_osm_network.ipynb          ← shared with the other campaigns
    Geofabrik PBF → osmium tags-filter
    →  ../utils/processed_osm_files/processed_cycleways_germany_<date>.parquet

maproulette_tasks.ipynb
    →  maproulette_tasks_missing-cw_instruction_vz_name_new.geojson
```

> **Mind `set_date`.** It appears in `0_prepare_osm_network.ipynb`, in
> `maproulette_tasks.ipynb` **and** in the marking campaign. Geofabrik keeps daily
> extracts for only about 90 days.

The output keeps its name on every run, because MapRoulette needs a stable path. The
last cell of the notebook, and `git diff`, show what changed.

---

## `radinfra_export.py` — data for radinfra.de

Publishes every cycling-related traffic sign. **Runs unattended in production.**

```text
scripts/run_worker_with_vpn_ts.sh
  └─ scripts/run_mapillary_notebooks.sh ts
       1. python3 -m mapillary_pipeline ts          (fetches the tiles)
       2. python3 use_cases/radinfra_export.py ts   →  ts_output/: *.geojson.gz, *.pmtiles
                                                        (tippecanoe, via ../vectortiles.py),
                                                        README.md, signs_by_month.svg,
                                                        signs_history.json
  └─ scripts/upload_outputs_to_b2.sh   →  data.vizsim.de
```

If a step fails, nothing is uploaded and data.vizsim.de keeps last week's state. Both
steps log live into `logs/cron-ts.log`. A single state can be fetched again with
`python3 -m mapillary_pipeline ts --bundesland DE-NW`, the export repeated with
`python3 use_cases/radinfra_export.py ts` - both from the repo root. Until December 2026
step 2 was the notebooks `radinfra_1_export` and `radinfra_2_pmtiles` under nbconvert.

---

## Before changing the code

- **Never renumber the row index.** It becomes the `id` of each feature in the GeoJSON
  and the vector tiles, and radinfra.de depends on it. Tests pin this.
- **`radinfra_export.py` does not call `sync_features`.** On the server, step 1
  produces the parquets, so a sync would replace them with last week's copy from B2.

## Running it

```bash
# in the repo root
uv sync
uv run pytest          # all tests, no network, a few seconds
uv run jupyter lab     # the maproulette pipeline, by hand
```

Credentials come from `../utils/config_mapillary_privat.json`, or from the environment
variables `MAPILLARY_ACCESS_TOKEN` and `MAPROULETTE_API_KEY`.

Notebooks are committed without outputs. Set up the filter for that once per clone, as
described in [`.gitattributes`](../../.gitattributes).

`blogpost.md` is a write-up about the campaign. `ts_output/` and `processed_osm_files/`
(older OSM extracts) are not in git.
