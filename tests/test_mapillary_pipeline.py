"""Tests fuer mapillary_pipeline - die Export-Entscheidung, ohne Netz.

Der wichtigste Test ist der erste: er beschreibt den Vorfall vom 26.08.2026
(DE-NW mit 998 von 15.243 Tiles ueberschrieben) und waere gegen den alten
Code rot gewesen.
"""

import gzip
import json
import os

import geopandas as gpd
import mercantile
import pandas as pd
import pyarrow.parquet as pq
import pytest
from shapely.geometry import Point

import mapillary_pipeline as mp
from mapillary_tiles import TileBatch, TileError


def _gdf(n=3, start_id=1):
    return gpd.GeoDataFrame(
        {"id": list(range(start_id, start_id + n)), "geometry": [Point(9 + i, 48) for i in range(n)]},
        crs="EPSG:4326",
    ).astype({"id": "Int64"})


def _batch(total, gdfs, failed_count=0):
    batch = TileBatch(total=total, gdfs=list(gdfs))
    batch.failed = [(mercantile.Tile(x=1, y=i, z=14), TileError("MVT-Parsefehler", "x")) for i in range(failed_count)]
    return batch


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Mini-Repo: Tile-Cache fuer zwei Laender, leerer Output, Dummy-Token."""
    cache = tmp_path / "cache"
    cache.mkdir()
    for bl in ("DE-BW", "DE-BY"):
        (cache / f"{bl}_tiles.json").write_text(json.dumps([{"x": 1, "y": i, "z": 14} for i in range(10)]))
    (cache / "junk_tiles.json").write_text("[]")
    monkeypatch.setattr(mp, "load_access_token", lambda path="config.json": "dummy")
    return {"cache": str(cache), "out": str(tmp_path / "out"), "log": str(tmp_path / "logs" / "run.log")}


def _install_fetch(monkeypatch, batch_by_bl):
    def fake(tiles, token, coverage, layer, sink=None, **kwargs):
        # das Bundesland steckt in desc="🧩 DE-XX"
        batch = batch_by_bl[kwargs["desc"].split()[-1]]
        # As the real fetch does: with a sink, the tiles go there, not into gdfs.
        if sink is not None:
            for gdf in batch.gdfs:
                sink(gdf)
            batch.streamed, batch.gdfs = len(batch.gdfs), []
        return batch

    monkeypatch.setattr(mp, "fetch_tiles_with_retry", fake)


# --- Die Reissleine ---------------------------------------------------------


def test_reissleine_kein_export_bei_zu_vielen_luecken(repo, monkeypatch):
    # 26.08.2026: 998 von 15.243 Tiles da, trotzdem exportiert. Nie wieder.
    _install_fetch(monkeypatch, {"DE-BW": _batch(total=100, gdfs=[_gdf()], failed_count=60)})

    exported = mp.process_bundesland(mp.PIPELINE_TS, "DE-BW", input_folder=repo["cache"], output_folder=repo["out"])

    assert exported is False
    assert not os.path.exists(repo["out"])  # weder Parquet noch Metadaten angefasst
    failed_list = os.path.join(repo["cache"], "failed", "DE-BW_failed_tiles.json")
    assert len(json.load(open(failed_list))) == 60


def test_export_bei_vollstaendigem_lauf(repo, monkeypatch):
    _install_fetch(monkeypatch, {"DE-BW": _batch(total=100, gdfs=[_gdf(), _gdf(2, 10)], failed_count=1)})

    exported = mp.process_bundesland(mp.PIPELINE_TS, "DE-BW", input_folder=repo["cache"], output_folder=repo["out"])

    assert exported is True
    parquet = os.path.join(repo["out"], "mapillary_traffic-signs_DE-BW_latest.parquet")
    assert len(gpd.read_parquet(parquet)) == 5
    meta = json.load(open(os.path.join(repo["out"], "ml-ts_metadata.json")))
    assert "DE-BW" in meta["bundeslaender"]
    assert meta["processed_date"] is None  # setzt erst der Lauf, nicht der Export


def test_keine_daten_kein_export(repo, monkeypatch):
    _install_fetch(monkeypatch, {"DE-BW": _batch(total=10, gdfs=[])})
    assert mp.process_bundesland(mp.PIPELINE_TS, "DE-BW", input_folder=repo["cache"], output_folder=repo["out"]) is False
    assert not os.path.exists(repo["out"])


def test_mk_schreibt_eigene_dateinamen(repo, monkeypatch):
    _install_fetch(monkeypatch, {"DE-BW": _batch(total=10, gdfs=[_gdf()])})
    mp.process_bundesland(mp.PIPELINE_MK, "DE-BW", input_folder=repo["cache"], output_folder=repo["out"])
    assert os.path.exists(os.path.join(repo["out"], "mapillary_map-feature-points_DE-BW_latest.parquet"))
    assert os.path.exists(os.path.join(repo["out"], "ml-mf_metadata.json"))


# --- Streaming into the parquet ----------------------------------------------


def _tile(ids, x=1, y=1):
    """One tile's frame, with the columns mapillary_tiles.tile_features_to_gdf builds."""
    return gpd.GeoDataFrame(
        {
            "first_seen_at": "2024-01-01",
            "id": pd.array(ids, dtype="Int64"),
            "last_seen_at": "2026-11-01",
            "value": "regulatory--bicycles-only--g1",
            "tile_x": x,
            "tile_y": y,
        },
        geometry=[Point(6 + x + i / 100, 50 + y / 100) for i in range(len(ids))],
        crs="EPSG:4326",
    )


def test_the_stream_writes_what_to_parquet_writes(tmp_path):
    tiles = [_tile([2**53 + 1, 2**53 + 3], x=1), _tile([5], x=2), _tile([7, 8, 9], x=3, y=4)]
    reference = tmp_path / "reference.parquet"
    gpd.GeoDataFrame(pd.concat(tiles, ignore_index=True), crs="EPSG:4326").to_parquet(reference, index=False)
    path = tmp_path / "stream.parquet"

    stream = mp.ParquetStream(str(path), chunk_rows=2)
    for tile in tiles:
        stream.add(tile)
    stream.commit()

    assert pq.ParquetFile(path).metadata.num_row_groups == 2  # written in two chunks
    pd.testing.assert_frame_equal(gpd.read_parquet(path), gpd.read_parquet(reference))  # ids exact, Int64
    ours, theirs = pq.read_schema(path).metadata, pq.read_schema(reference).metadata
    # The bounding box covers all chunks, not just the first.
    assert json.loads(ours[b"geo"]) == json.loads(theirs[b"geo"])
    assert ours[b"pandas"] == theirs[b"pandas"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["reference.parquet", "stream.parquet"]


def test_a_discarded_stream_keeps_the_previous_file(tmp_path):
    path = tmp_path / "x.parquet"
    _tile([1]).to_parquet(path, index=False)
    before = path.read_bytes()

    stream = mp.ParquetStream(str(path), chunk_rows=1)
    stream.add(_tile([2, 3]))
    assert (tmp_path / "x.parquet.parts.tmp").exists()  # the chunk is on disk already
    stream.discard()

    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.parquet"]


def test_a_chunk_without_a_column_gets_nulls_a_new_column_fails(tmp_path):
    stream = mp.ParquetStream(str(tmp_path / "x.parquet"), chunk_rows=1)
    stream.add(_tile([1]))
    stream.add(_tile([2]).drop(columns="value"))
    stream.commit()
    assert gpd.read_parquet(tmp_path / "x.parquet")["value"].isna().tolist() == [False, True]

    stream = mp.ParquetStream(str(tmp_path / "y.parquet"), chunk_rows=1)
    stream.add(_tile([1]))
    with pytest.raises(ValueError, match="not in the first chunk"):
        stream.add(_tile([2]).assign(extra=1))
    stream.discard()
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith("y.parquet")]


def test_reissleine_after_chunks_went_into_the_file(repo, monkeypatch):
    # The fail ratio is known only at the end, when chunks are in <file>.tmp
    # already: the previous file and its metadata must still stay.
    os.makedirs(repo["out"])
    parquet = os.path.join(repo["out"], "mapillary_traffic-signs_DE-BW_latest.parquet")
    _gdf(4).to_parquet(parquet, index=False)
    before = open(parquet, "rb").read()
    _install_fetch(monkeypatch, {"DE-BW": _batch(total=100, gdfs=[_gdf(), _gdf(2, 10)], failed_count=60)})

    exported = mp.process_bundesland(
        mp.PIPELINE_TS, "DE-BW", input_folder=repo["cache"], output_folder=repo["out"], chunk_rows=1, emit=lambda m: None
    )

    assert exported is False
    assert open(parquet, "rb").read() == before
    assert os.listdir(repo["out"]) == ["mapillary_traffic-signs_DE-BW_latest.parquet"]


def test_a_run_dying_mid_state_keeps_the_previous_file(repo, monkeypatch):
    os.makedirs(repo["out"])
    parquet = os.path.join(repo["out"], "mapillary_traffic-signs_DE-BW_latest.parquet")
    _gdf(4).to_parquet(parquet, index=False)
    before = open(parquet, "rb").read()

    def dies(tiles, token, coverage, layer, sink=None, **kwargs):
        sink(_gdf())
        sink(_gdf(2, 10))
        raise MemoryError

    monkeypatch.setattr(mp, "fetch_tiles_with_retry", dies)
    with pytest.raises(MemoryError):
        mp.process_bundesland(mp.PIPELINE_TS, "DE-BW", input_folder=repo["cache"], output_folder=repo["out"], chunk_rows=1)

    assert open(parquet, "rb").read() == before
    assert os.listdir(repo["out"]) == ["mapillary_traffic-signs_DE-BW_latest.parquet"]


# --- Metadaten --------------------------------------------------------------


def test_processed_date_nur_wenn_alle_laender_durchliefen(tmp_path):
    path = str(tmp_path / "meta.json")
    mp.update_bundesland_metadata(path, "DE-BW", "2026-09-02T15:00:00+00:00")
    mp.update_bundesland_metadata(path, "DE-BY", "2026-08-19T15:00:00+00:00")

    mp.finalize_metadata(path, incomplete=["DE-BY"], emit=lambda m: None)
    meta = json.load(open(path))
    assert meta["processed_date"] is None
    assert meta["last_run_incomplete"] == ["DE-BY"]
    assert meta["ml_data_from"] == "2026-08-19T15:00:00+00:00"  # der ehrliche Wert: das aelteste Land

    mp.finalize_metadata(path, incomplete=[], emit=lambda m: None)
    meta = json.load(open(path))
    assert meta["processed_date"] == meta["last_run_date"]
    assert meta["last_run_incomplete"] == []


def test_a_failed_parquet_write_keeps_the_previous_file(repo, monkeypatch):
    # mk runs have died at the memory limit; one dying in to_parquet must not
    # leave half a file under the name every later step reads.
    mp.export_geodata(_gdf(4), mp.PIPELINE_TS, repo["out"], "DE-BW", emit=lambda m: None)

    def dies_halfway(self, path, **kwargs):
        with open(path, "wb") as f:
            f.write(b"PAR1 truncated")
        raise MemoryError

    monkeypatch.setattr(gpd.GeoDataFrame, "to_parquet", dies_halfway)
    with pytest.raises(MemoryError):
        mp.export_geodata(_gdf(9), mp.PIPELINE_TS, repo["out"], "DE-BW", emit=lambda m: None)

    monkeypatch.undo()
    assert len(gpd.read_parquet(os.path.join(repo["out"], "mapillary_traffic-signs_DE-BW_latest.parquet"))) == 4
    assert not [name for name in os.listdir(repo["out"]) if name.endswith(".tmp")]


def test_a_failed_metadata_write_keeps_the_previous_file(tmp_path):
    path = str(tmp_path / "meta.json")
    mp.update_bundesland_metadata(path, "DE-BW", "2026-09-02T15:00:00+00:00")
    before = open(path).read()

    # json.dump has written part of the file when it hits the object it cannot serialise.
    with pytest.raises(TypeError):
        mp._write_metadata(path, {"bundeslaender": {"DE-BW": "x"}, "kaputt": object()})

    assert open(path).read() == before
    assert os.listdir(tmp_path) == ["meta.json"]


def test_geojson_ids_als_string_parquet_exakt(repo):
    big = 2**53 + 1
    gdf = gpd.GeoDataFrame({"id": [big], "geometry": [Point(9, 48)]}, crs="EPSG:4326").astype({"id": "Int64"})

    mp.export_geodata(gdf, mp.PIPELINE_TS, repo["out"], "DE-HB", save_geojson_gz=True, emit=lambda m: None)

    stem = os.path.join(repo["out"], "mapillary_traffic-signs_DE-HB_latest")
    assert int(gpd.read_parquet(f"{stem}.parquet")["id"].iloc[0]) == big
    with gzip.open(f"{stem}.geojson.gz", "rt") as f:
        feature = json.load(f)["features"][0]
    assert feature["properties"]["id"] == str(big)  # als String, sonst rundet jeder JS-Konsument


# --- Der ganze Lauf ---------------------------------------------------------


def test_bundeslaender_aus_tile_cache_sortiert_und_gefiltert(repo):
    assert mp.bundeslaender_mit_tiles(repo["cache"]) == ["DE-BW", "DE-BY"]


def test_run_pipeline_bilanz_und_mitschrift(repo, monkeypatch):
    _install_fetch(
        monkeypatch,
        {
            "DE-BW": _batch(total=10, gdfs=[_gdf()]),
            "DE-BY": _batch(total=10, gdfs=[_gdf()], failed_count=5),
        },
    )

    results = mp.run_pipeline(
        mp.PIPELINE_TS, input_folder=repo["cache"], output_folder=repo["out"], log_path=repo["log"]
    )

    assert results == {"DE-BW": True, "DE-BY": False}
    meta = json.load(open(os.path.join(repo["out"], "ml-ts_metadata.json")))
    assert meta["last_run_incomplete"] == ["DE-BY"]
    assert meta["processed_date"] is None
    assert "DE-BY" not in meta["bundeslaender"]
    log = open(repo["log"], encoding="utf-8").read()
    assert "1/2 Bundesländer aktualisiert" in log
    assert "Nicht aktualisiert, alter Stand bleibt stehen: DE-BY" in log
    assert "NICHT exportiert: 50.0%" in log


# --- Reihenfolge und Auswahl --------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

NOW = datetime(2026, 9, 3, 12, 0, tzinfo=timezone.utc)


def _meta(**ages_in_days):
    return {"bundeslaender": {b: (NOW - timedelta(days=d)).isoformat() for b, d in ages_in_days.items()}}


def test_aelteste_daten_zuerst_nie_verarbeitete_ganz_vorn():
    meta = _meta(**{"DE-BW": 0.5, "DE-BY": 14.0, "DE-HE": 7.0})
    todo, fresh, ages = mp.plan_bundeslaender(["DE-BW", "DE-BY", "DE-HE", "DE-TH"], meta, now=NOW)
    assert todo == ["DE-TH", "DE-BY", "DE-HE", "DE-BW"]  # TH hat noch nie Daten
    assert fresh == []
    assert ages["DE-TH"] == float("inf") and ages["DE-BY"] == 14.0


def test_frische_laender_werden_uebersprungen():
    meta = _meta(**{"DE-BW": 0.5, "DE-BY": 14.0, "DE-HE": 4.9, "DE-MV": 5.0})
    todo, fresh, _ = mp.plan_bundeslaender(["DE-BW", "DE-BY", "DE-HE", "DE-MV"], meta, max_file_age_days=5, now=NOW)
    assert todo == ["DE-BY", "DE-MV"]  # 5.0 Tage ist nicht mehr frisch
    assert fresh == ["DE-HE", "DE-BW"]


def test_gleich_alte_laender_alphabetisch():
    todo, _, _ = mp.plan_bundeslaender(["DE-TH", "DE-BB", "DE-NW"], {"bundeslaender": {}}, now=NOW)
    assert todo == ["DE-BB", "DE-NW", "DE-TH"]


def test_run_pipeline_holt_nur_veraltete_und_in_altersreihenfolge(repo, monkeypatch):
    # BW ist von heute, BY von vor zwei Wochen -> nur BY, und der Lauf gilt als komplett
    mp._write_metadata(os.path.join(repo["out"], "ml-ts_metadata.json"), _meta(**{"DE-BW": 0.3, "DE-BY": 14.0}))
    monkeypatch.setattr(mp, "datetime", type("dt", (), {"now": staticmethod(lambda tz=None: NOW),
                                                        "fromisoformat": staticmethod(datetime.fromisoformat)}))
    _install_fetch(monkeypatch, {"DE-BY": _batch(total=10, gdfs=[_gdf()])})

    results = mp.run_pipeline(
        mp.PIPELINE_TS, input_folder=repo["cache"], output_folder=repo["out"], log_path=repo["log"]
    )

    assert results == {"DE-BY": True}  # BW wurde gar nicht erst angefragt
    meta = json.load(open(os.path.join(repo["out"], "ml-ts_metadata.json")))
    assert meta["last_run_incomplete"] == []
    assert meta["processed_date"] is not None  # frisch uebersprungen ist nicht unvollstaendig
    log = open(repo["log"], encoding="utf-8").read()
    assert "Übersprungen, Daten jünger als 5 Tage: DE-BW (0.3 d)" in log
    assert "1/1 Bundesländer aktualisiert, 1 frisch übersprungen" in log


def test_explizite_liste_ignoriert_die_altersgrenze(repo, monkeypatch):
    mp._write_metadata(os.path.join(repo["out"], "ml-ts_metadata.json"), _meta(**{"DE-BW": 0.3}))
    _install_fetch(monkeypatch, {"DE-BW": _batch(total=10, gdfs=[_gdf()])})

    results = mp.run_pipeline(
        mp.PIPELINE_TS, ["DE-BW"], input_folder=repo["cache"], output_folder=repo["out"], log_path=repo["log"]
    )

    assert results == {"DE-BW": True}


# --- Aufruf von der Kommandozeile -------------------------------------------


@pytest.fixture
def aufrufe(monkeypatch):
    """Ersetzt run_pipeline und merkt sich, womit main() es aufruft."""
    gemerkt = []
    monkeypatch.setattr(mp, "run_pipeline", lambda *args, **kwargs: gemerkt.append((args, kwargs)) or {})
    return gemerkt


def test_main_ruft_die_pipeline_wie_vorher_das_notebook(aufrufe):
    """Der Wochenlauf: genau das, was 2_/2b_get_…ipynb taten - alle Laender, output/."""
    assert mp.main(["ts"]) == 0
    assert mp.main(["mk"]) == 0
    assert aufrufe == [
        ((mp.PIPELINE_TS, None), {"output_folder": "output"}),
        ((mp.PIPELINE_MK, None), {"output_folder": "output"}),
    ]


def test_main_nachlauf_fuer_einzelne_laender(aufrufe):
    mp.main(["ts", "--bundesland", "DE-NW", "DE-HB"])
    assert aufrufe[0][0] == (mp.PIPELINE_TS, ["DE-NW", "DE-HB"])


@pytest.mark.parametrize("argv", [["xx"], [], ["ts", "--bundesland", "NW"]])
def test_main_lehnt_unsinn_ab(aufrufe, argv):
    with pytest.raises(SystemExit) as ende:
        mp.main(argv)
    assert ende.value.code == 2
    assert aufrufe == []


def test_probelauf_nie_in_den_echten_ausgabeordner(aufrufe, tmp_path):
    """Ein Teilstand in output/ bekaeme einen frischen Zeitstempel: der naechste
    Wochenlauf ueberspraenge das Land und luede den Teilstand hoch."""
    with pytest.raises(SystemExit):
        mp.main(["ts", "--limit-tiles", "5"])
    assert aufrufe == []

    mp.main(["ts", "--limit-tiles", "5", "--output-folder", str(tmp_path)])
    assert aufrufe[0][1] == {"output_folder": str(tmp_path), "limit_tiles": 5}


def test_modulaufruf_als_eigener_prozess():
    """So ruft der Runner im Container: python3 -m mapillary_pipeline."""
    import subprocess
    import sys

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ergebnis = subprocess.run(
        [sys.executable, "-m", "mapillary_pipeline", "--help"],
        cwd=repo_root, capture_output=True, text=True, timeout=120,
    )
    assert ergebnis.returncode == 0, ergebnis.stderr
    assert "{mk,ts}" in ergebnis.stdout
