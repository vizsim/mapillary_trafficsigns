"""End to end, on a handful of points: the weekly export for radinfra.de.

No network (the published history is not fetched) and no tippecanoe (the
tiling is recorded instead; test_vectortiles and the image smoke test cover it).
"""

import gzip
import json
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point

import cw_campaign as cw
import radinfra_export as rx
import vectortiles

BIG = 2**53 + 1  # Mapillary ids exceed what a JavaScript number holds exactly
BOUNDARY = Path(__file__).parent / "utils" / "OSMB-germany.geojson.gz"


@pytest.fixture
def tiled(monkeypatch):
    calls = []
    monkeypatch.setattr(vectortiles, "geojson_gz_to_pmtiles", lambda src, dst: calls.append((Path(src), Path(dst))))
    return calls


def write_states(data, prefix, rows, tile_cache):
    """One parquet per state, as mapillary_pipeline writes them, and the tile cache that expects them."""
    data.mkdir(parents=True, exist_ok=True)
    tile_cache.mkdir(parents=True, exist_ok=True)
    for state in ("DE-BB", "DE-BE"):
        mine = [r for r in rows if r["state"] == state]
        gdf = gpd.GeoDataFrame(
            {
                "id": [r["id"] for r in mine],
                "value": [r["value"] for r in mine],
                "first_seen_at": [r["first"] for r in mine],
                "last_seen_at": [r["last"] for r in mine],
            },
            geometry=[Point(*r["xy"]) for r in mine],
            crs="EPSG:4326",
        ).astype({"id": "int64"})
        gdf.to_parquet(data / f"{prefix}_{state}_latest.parquet")
        (tile_cache / f"{state}_tiles.json").write_text("[]")


def write_metadata(path):
    path.write_text(json.dumps({
        "ml_data_from": "2026-11-25T15:24:23+00:00",
        "processed_date": "2026-11-25T19:16:51+00:00",
        "bundeslaender": {"DE-BB": "2026-11-25T15:24:23+00:00", "DE-BE": "2026-11-25T19:16:51+00:00"},
    }))


def published(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return {feature["properties"]["id"]: feature for feature in json.load(f)["features"]}


def test_the_sign_export_writes_every_file_for_radinfra(tmp_path, tiled):
    rows = [
        {"state": "DE-BE", "id": BIG, "value": "regulatory--shared-path-pedestrians-and-bicycles--g1",
         "first": "2024-03-01", "last": "2026-10-01", "xy": (13.40, 52.52)},
        {"state": "DE-BB", "id": BIG + 2, "value": "regulatory--bicycles-only--g1",
         "first": "2025-01-10", "last": "2026-09-14", "xy": (13.05, 52.39)},
        # last seen before SEEN_AFTER
        {"state": "DE-BE", "id": BIG + 4, "value": "regulatory--bicycles-only--g1",
         "first": "2021-01-01", "last": "2022-05-01", "xy": (13.45, 52.55)},
        # next to a motorway: mostly false detections there
        {"state": "DE-BB", "id": BIG + 6, "value": "regulatory--bicycles-only--g1",
         "first": "2025-01-10", "last": "2026-09-14", "xy": (13.20, 52.40)},
        # no cycling sign
        {"state": "DE-BB", "id": BIG + 8, "value": "regulatory--stop--g1",
         "first": "2025-01-10", "last": "2026-09-14", "xy": (13.10, 52.30)},
    ]
    data, out = tmp_path / "output", tmp_path / "ts_output"
    write_states(data, cw.PREFIX_ZEICHEN, rows, tmp_path / "tile_cache")
    write_metadata(data / "ml-ts_metadata.json")
    motorways = tmp_path / "motorways.parquet"
    gpd.GeoDataFrame(geometry=[LineString([(13.20, 52.39), (13.20, 52.41)])], crs="EPSG:4326").to_parquet(motorways)
    out.mkdir()
    (out / cw.SIGN_HISTORY_FILENAME).write_text(json.dumps(
        {"runs": [{"date": "2026-11-18", "zeichen": {"Gemeinsamer Geh- und Radweg": 3}}]}
    ))

    rx.export_signs(out=out, data=data, tile_cache=tmp_path / "tile_cache" / "DE-*_tiles.json",
                    motorways=motorways, history_url=None)

    geojson = out / "mapillary_trafficsigns_bicycle_latest.geojson.gz"
    assert sorted(published(geojson)) == [str(BIG), str(BIG + 2)]  # as strings, never rounded
    assert "2026-11-25" in (out / "README.md").read_text()
    runs = json.loads((out / cw.SIGN_HISTORY_FILENAME).read_text())["runs"]
    assert [run["date"] for run in runs] == ["2026-11-18", "2026-11-25"]
    assert runs[-1]["zeichen"] == {"Gemeinsamer Geh- und Radweg": 1, "Radweg": 1}
    assert (out / "signs_by_month.svg").read_bytes().startswith(b"<?xml")
    assert tiled == [(geojson, out / "mapillary_trafficsigns_bicycle_latest.pmtiles")]
    assert sorted(p.name for p in out.iterdir()) == [
        "README.md", "mapillary_trafficsigns_bicycle_latest.geojson.gz", "signs_by_month.svg", "signs_history.json",
    ]


def test_the_marking_export_keeps_lasting_markings_inside_germany(tmp_path, tiled):
    symbol = "marking--discrete--symbol--bicycle"
    rows = [
        {"state": "DE-BE", "id": BIG, "value": symbol, "first": "2025-01-01", "last": "2026-06-01", "xy": (13.40, 52.52)},
        # seen on 31 days only - may be a false detection or a temporary marking
        {"state": "DE-BE", "id": BIG + 2, "value": symbol, "first": "2026-05-01", "last": "2026-06-01", "xy": (13.41, 52.52)},
        # in Poland: the parquets are cut along tiles that reach abroad
        {"state": "DE-BB", "id": BIG + 4, "value": symbol, "first": "2024-01-01", "last": "2026-06-01", "xy": (15.50, 52.30)},
        # last seen before SEEN_AFTER
        {"state": "DE-BB", "id": BIG + 6, "value": symbol, "first": "2020-01-01", "last": "2022-01-01", "xy": (13.05, 52.39)},
    ]
    data, out = tmp_path / "output", tmp_path / "mk_output"
    write_states(data, cw.PREFIX_MARKIERUNGEN, rows, tmp_path / "tile_cache")
    write_metadata(data / "ml-mf_metadata.json")

    rx.export_markings(out=out, data=data, tile_cache=tmp_path / "tile_cache" / "DE-*_tiles.json",
                       boundary=BOUNDARY, history_url=None)

    geojson = out / "mapillary_markings_bicycle_latest.geojson.gz"
    assert sorted(published(geojson)) == [str(BIG)]
    runs = json.loads((out / cw.MARKING_HISTORY_FILENAME).read_text())["runs"]
    assert [run["date"] for run in runs] == ["2026-11-25"]
    assert (out / "markings_by_month.svg").read_bytes().startswith(b"<?xml")
    assert tiled == [(geojson, out / "mapillary_markings_bicycle_latest.pmtiles")]


def test_a_missing_state_file_stops_the_export(tmp_path, tiled):
    # 26.08.2026: a state was missing and the export went through without a word.
    rows = [{"state": "DE-BE", "id": BIG, "value": "regulatory--bicycles-only--g1",
             "first": "2024-03-01", "last": "2026-10-01", "xy": (13.40, 52.52)}]
    data = tmp_path / "output"
    write_states(data, cw.PREFIX_ZEICHEN, rows, tmp_path / "tile_cache")
    (data / f"{cw.PREFIX_ZEICHEN}_DE-BB_latest.parquet").unlink()

    with pytest.raises(RuntimeError, match="nur 1 von 2 Bundesland-Dateien"):
        rx.export_signs(out=tmp_path / "ts_output", data=data, tile_cache=tmp_path / "tile_cache" / "DE-*_tiles.json",
                        motorways=tmp_path / "missing.parquet", history_url=None)
    assert tiled == []


def test_the_command_line_picks_the_pipeline(monkeypatch):
    calls = []
    monkeypatch.setattr(rx, "export_signs", lambda: calls.append("ts"))
    monkeypatch.setattr(rx, "export_markings", lambda: calls.append("mk"))

    rx.main(["mk"])
    rx.main(["ts"])
    with pytest.raises(SystemExit):
        rx.main(["xx"])
    assert calls == ["mk", "ts"]
