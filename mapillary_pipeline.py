"""Orchestrierung der beiden Pipelines (ts, mk): Laden, Export, Metadaten, Lauf-Bilanz.

mapillary_tiles.py holt Tiles. Dieses Modul entscheidet, was damit passiert -
und vor allem, was NICHT passiert: kein Export bei zu vielen Luecken, kein
frischer Gesamtstempel bei unvollstaendigem Lauf.

Aufruf im Wochenlauf (scripts/run_mapillary_notebooks.sh):

    python3 -m mapillary_pipeline ts      # Verkehrszeichen
    python3 -m mapillary_pipeline mk      # Map Feature Points

Nachlauf fuer einzelne Laender, unabhaengig vom Datenalter:

    python3 -m mapillary_pipeline ts --bundesland DE-NW DE-HB

Bis Oktober 2026 riefen die Notebooks 2_*.ipynb und 2b_*.ipynb run_pipeline
auf - zwei Zellen, sonst nichts. Ohne Jupyter dazwischen steht die Ausgabe
live im Cron-Log statt erst am Ende des Abrufs.
"""

from __future__ import annotations

import argparse
import gc
import glob
import gzip
import io
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone

import geopandas as gpd
import mercantile
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from mapillary_tiles import COVERAGE_MAP_FEATURES, COVERAGE_TRAFFIC_SIGNS, fetch_tiles_with_retry


@dataclass(frozen=True)
class Pipeline:
    name: str
    coverage: str
    layer: str
    base_name: str
    metadata_file: str


PIPELINE_TS = Pipeline("ts", *COVERAGE_TRAFFIC_SIGNS, "mapillary_traffic-signs", "ml-ts_metadata.json")
PIPELINE_MK = Pipeline("mk", *COVERAGE_MAP_FEATURES, "mapillary_map-feature-points", "ml-mf_metadata.json")
PIPELINES = {p.name: p for p in (PIPELINE_TS, PIPELINE_MK)}

BUNDESLAND_ID = re.compile(r"^DE-[A-Z]{2}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_atomically(path: str, write) -> None:
    """Call `write(tmp_path)`, then rename the result to `path`.

    A process that dies while writing - mk runs have died at the memory limit -
    would otherwise leave a truncated file under the final name. A broken
    metadata file stops every later run when it is read, a broken parquet stops
    radinfra_export, run after run. os.replace swaps the complete file in at
    once, so `path` holds either the old or the new content.

    The suffix goes after the full name (`x.parquet.tmp`, not `x.tmp.parquet`):
    neither the include patterns of scripts/upload_outputs_to_b2.sh nor the glob
    of campaign.load_features match a file a killed run left behind.
    """
    tmp_path = f"{path}.tmp"
    try:
        write(tmp_path)
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


class RunLog:
    """print() plus Mitschrift in eine Datei.

    Entstanden, als der Abruf noch als Notebook lief: nbconvert schreibt
    Zell-Ausgaben erst am Ende, waehrend des Laufs sah man auf dem Server
    nichts - deshalb war der mk-Lauf vom 27.08.2026 hinterher nicht
    rekonstruierbar. Seit dem Aufruf per `python3 -m` steht die Ausgabe auch
    live im Cron-Log; die Datei bleibt, weil sie nur diesen Schritt enthaelt,
    ohne die RAM-Zeilen des Runners. Sie liegt im Bind-Mount und ist live
    lesbar, auch wenn der Lauf mittendrin stirbt.
    """

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# Lauf gestartet {now_iso()}\n")

    def __call__(self, message: str = "") -> None:
        print(message)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {message}\n")


# --- Eingaben ---------------------------------------------------------------


def load_access_token(path: str = "config.json") -> str:
    token = os.environ.get("MAPILLARY_ACCESS_TOKEN")
    if token:
        return token
    with open(path) as f:
        return json.load(f)["ACCESS_TOKEN"]


def load_tiles_from_json(bundesland_id: str, input_folder: str = "prep/tile_cache") -> list:
    path = os.path.join(input_folder, f"{bundesland_id}_tiles.json")
    with open(path) as f:
        return [mercantile.Tile(**t) for t in json.load(f)]


def bundeslaender_mit_tiles(input_folder: str = "prep/tile_cache") -> list[str]:
    """IDs aller Bundeslaender mit Tile-Cache, sortiert.

    Ersetzt das Einlesen des Bundesland-GeoJSON von GitHub bei jedem Lauf:
    die Namen daraus wurden nie benutzt, und ein haengender GitHub-Request
    (ohne Timeout) haette den ganzen Lauf gestoppt, bevor ein Tile geholt war.
    """
    ids = []
    for path in glob.glob(os.path.join(input_folder, "*_tiles.json")):
        candidate = os.path.basename(path)[: -len("_tiles.json")]
        if BUNDESLAND_ID.match(candidate):
            ids.append(candidate)
    return sorted(ids)


# --- Metadaten --------------------------------------------------------------


def _read_metadata(path: str) -> dict:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"ml_data_from": None, "bundeslaender": {}, "processed_date": None}


def _write_metadata(path: str, metadata: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    def write(tmp_path):
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2, ensure_ascii=False)

    write_atomically(path, write)


def update_bundesland_metadata(path: str, bundesland_id: str, timestamp: str) -> None:
    metadata = _read_metadata(path)
    metadata["bundeslaender"][bundesland_id] = timestamp
    metadata["ml_data_from"] = min(metadata["bundeslaender"].values())
    _write_metadata(path, metadata)


def finalize_metadata(path: str, incomplete: list[str], emit=print) -> None:
    """Lauf-Stempel setzen - processed_date NUR, wenn alle Laender durchliefen.

    Vorher wurde processed_date bei jedem Export (mk) bzw. am Ende jedes Laufs
    (ts) gesetzt. Beides meldete "frisch", waehrend die Haelfte der Dateien
    Wochen alt war. ml_data_from (= aeltestes Land) bleibt der ehrliche Wert.
    """
    if not os.path.exists(path):
        emit(f"ℹ️ Keine Metadatei unter {path} - nichts zu finalisieren.")
        return
    metadata = _read_metadata(path)
    metadata["last_run_date"] = now_iso()
    metadata["last_run_incomplete"] = list(incomplete)
    if not incomplete:
        metadata["processed_date"] = metadata["last_run_date"]
    _write_metadata(path, metadata)
    emit(f"✔ Metadata aktualisiert: {path}")


# --- Export -----------------------------------------------------------------


class ParquetStream:
    """Tile GeoDataFrames in, one GeoParquet file out - a chunk at a time.

    process_bundesland used to keep the GeoDataFrame of every tile and concat
    them once all tiles were in: for the map features of DE-NW, 9.4 million
    points in some 15,000 frames, and once more as the result of the concat. On
    03.12.2026 that held 6.57 GB in a container capped at 6.5 GB, and it swapped.
    Now at most `chunk_rows` rows wait in memory; then they go into the file as
    one row group.

    The chunks go into `<path>.parts.tmp`. commit() - once the caller has
    decided the state is complete (the fail-ratio check) - copies them row group
    by row group into `<path>.tmp` and puts that in place of `path`; discard()
    drops both, and the previous file stays, as with write_atomically.

    geopandas serialises each chunk itself (to_parquet into memory, read back),
    so columns, types and the pandas metadata are what GeoDataFrame.to_parquet
    writes. The GeoParquet "geo" metadata covers the whole file - bounding box
    and geometry types of all chunks - so it is known only at the end. It has to
    be in the Arrow schema, which a ParquetWriter fixes when it opens; hence the
    copy, which costs seconds and holds one row group of Arrow data at a time.

    A chunk missing a column gets nulls there, as pd.concat would fill in. A
    column the first chunk did not have cannot be added to an open file: that
    raises, the state is not exported, and the run fails visibly.
    """

    def __init__(self, path: str, chunk_rows: int = 500_000):
        self.path = path
        self.tmp_path = f"{path}.tmp"
        self.parts_path = f"{path}.parts.tmp"
        self.chunk_rows = chunk_rows
        self.rows = 0  # rows added so far, buffered or written
        self._buffer: list = []
        self._buffered = 0
        self._writer = None
        self._schema = None
        self._geo = None
        self._bbox = None
        self._geometry_types: set = set()

    def add(self, gdf: gpd.GeoDataFrame) -> None:
        self._buffer.append(gdf)
        self._buffered += len(gdf)
        self.rows += len(gdf)
        if self._buffered >= self.chunk_rows:
            self._flush()

    def _flush(self) -> None:
        if not self._buffer:
            return
        chunk = gpd.GeoDataFrame(pd.concat(self._buffer, ignore_index=True), crs=self._buffer[0].crs)
        self._buffer.clear()
        self._buffered = 0
        raw = io.BytesIO()
        chunk.to_parquet(raw, index=False)
        del chunk
        table = pq.read_table(raw)
        del raw

        geo = json.loads(table.schema.metadata[b"geo"])
        if self._writer is None:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            # "geo" describes the whole file, so it is set at commit().
            self._schema = table.schema.with_metadata(
                {k: v for k, v in table.schema.metadata.items() if k != b"geo"}
            )
            self._geo = geo
            self._writer = pq.ParquetWriter(self.parts_path, self._schema)
        else:
            extra = sorted(set(table.schema.names) - set(self._schema.names))
            if extra:
                raise ValueError(f"{self.path}: column(s) {extra} not in the first chunk - cannot add them to the file")
            for field in self._schema:
                if field.name not in table.schema.names:
                    table = table.append_column(field.name, pa.nulls(table.num_rows, field.type))
            table = table.select(self._schema.names)
        self._writer.write_table(table.cast(self._schema))

        column = geo["columns"][geo["primary_column"]]
        self._geometry_types.update(column.get("geometry_types", []))
        if column.get("bbox"):
            b = column["bbox"]
            self._bbox = b if self._bbox is None else [
                min(self._bbox[0], b[0]), min(self._bbox[1], b[1]), max(self._bbox[2], b[2]), max(self._bbox[3], b[3])
            ]

    def commit(self) -> None:
        """Write what is left, finish the file and put it in place of `path`."""
        self._flush()
        if self._writer is None:
            raise ValueError(f"{self.path}: no rows to write")
        self._writer.close()
        self._writer = None

        column = self._geo["columns"][self._geo["primary_column"]]
        column["geometry_types"] = sorted(self._geometry_types)
        if self._bbox is not None:
            column["bbox"] = self._bbox
        schema = self._schema.with_metadata({**self._schema.metadata, b"geo": json.dumps(self._geo).encode()})
        parts = pq.ParquetFile(self.parts_path)
        with pq.ParquetWriter(self.tmp_path, schema) as writer:
            for i in range(parts.num_row_groups):
                writer.write_table(parts.read_row_group(i))
        parts.close()
        os.replace(self.tmp_path, self.path)
        os.remove(self.parts_path)

    def discard(self) -> None:
        """Drop everything; `path` keeps what it had."""
        self._buffer.clear()
        self._buffered = 0
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        for leftover in (self.parts_path, self.tmp_path):
            if os.path.exists(leftover):
                os.remove(leftover)


def export_geodata(
    gdf: gpd.GeoDataFrame,
    pipeline: Pipeline,
    output_folder: str,
    bundesland_id: str,
    save_parquet: bool = True,
    save_geojson_gz: bool = False,
    emit=print,
) -> None:
    """Export one GeoDataFrame at hand, and stamp the state in the metadata.

    The weekly run does not use it since December 2026: process_bundesland
    streams the tiles into the parquet (ParquetStream). This stays for exports
    of a frame by hand, with the optional gzipped GeoJSON.
    """
    os.makedirs(output_folder, exist_ok=True)
    stem = os.path.join(output_folder, f"{pipeline.base_name}_{bundesland_id}_latest")

    if save_parquet:
        write_atomically(f"{stem}.parquet", lambda tmp_path: gdf.to_parquet(tmp_path, index=False))
        emit(f"✔ Parquet saved to: {stem}.parquet")

    if save_geojson_gz:
        # Mapillary ids are larger than JS Number.MAX_SAFE_INTEGER (2**53). Written
        # as JSON numbers they get rounded to the nearest double by every JS
        # consumer (MapLibre, tippecanoe/PMTiles, web map, MapRoulette), which
        # breaks the resulting Mapillary links. Emit them as strings instead.
        # assign() only rebuilds the id columns, it is not a full frame copy -
        # the parquet written above keeps the lossless int64.
        id_cols = {c: gdf[c].astype("string") for c in ("id", "image_id") if c in gdf.columns}
        gdf_export = gdf.assign(**id_cols) if id_cols else gdf
        geojson_path = f"{stem}.geojson"
        gdf_export.to_file(geojson_path, driver="GeoJSON")

        def write_gz(tmp_path):
            with open(geojson_path, "rb") as f_in, gzip.open(tmp_path, "wb") as f_out:
                f_out.writelines(f_in)

        write_atomically(f"{geojson_path}.gz", write_gz)
        os.remove(geojson_path)
        emit(f"✔ Gzipped GeoJSON saved to: {geojson_path}.gz")

    update_bundesland_metadata(os.path.join(output_folder, pipeline.metadata_file), bundesland_id, now_iso())


# --- Ein Bundesland ---------------------------------------------------------


def process_bundesland(
    pipeline: Pipeline,
    bundesland_id: str,
    *,
    input_folder: str = "prep/tile_cache",
    output_folder: str = "output",
    max_workers: int = 3,
    limit_tiles: int | None = None,
    max_fail_ratio: float = 0.02,
    retry_rounds: int = 1,
    retry_pause: int = 300,
    access_token: str | None = None,
    chunk_rows: int = 500_000,
    emit=print,
) -> bool:
    """Ein Bundesland verarbeiten. Rueckgabe: True = exportiert, False = uebersprungen.

    max_fail_ratio ist die Reissleine: ab diesem Anteil endgueltig fehlender
    Tiles wird NICHT exportiert. Lieber die alte, vollstaendige Datei behalten
    als sie durch einen Bruchteil ersetzen. Am 26.08.2026 wurde DE-NW mit 998
    von 15.243 Tiles ueberschrieben - 1.391.990 Schilder runter auf 139.026.

    The tiles stream into the parquet while they come in (ParquetStream, at
    most `chunk_rows` rows in memory); the fail-ratio check decides at the end
    whether that file replaces the previous one.
    """
    emit(f"▶️ Starte Verarbeitung für {bundesland_id}...")
    token = access_token or load_access_token()

    tiles = load_tiles_from_json(bundesland_id, input_folder)
    if limit_tiles:
        tiles = tiles[:limit_tiles]

    parquet = os.path.join(output_folder, f"{pipeline.base_name}_{bundesland_id}_latest.parquet")
    stream = ParquetStream(parquet, chunk_rows=chunk_rows)
    try:
        batch = fetch_tiles_with_retry(
            tiles,
            token,
            pipeline.coverage,
            pipeline.layer,
            max_workers=max_workers,
            desc=f"🧩 {bundesland_id}",
            retry_rounds=retry_rounds,
            retry_pause=retry_pause,
            emit=emit,
            sink=stream.add,
        )
        batch.report(emit)
        batch.write_failed(bundesland_id, input_folder, emit)

        exported = False
        if not stream.rows:
            stream.discard()
            emit(f"⚠️ Keine Daten für {bundesland_id} - vorhandene Datei bleibt unverändert.")
        elif batch.fail_ratio > max_fail_ratio:
            stream.discard()
            emit(
                f"🛑 {bundesland_id} NICHT exportiert: {batch.fail_ratio:.1%} der Tiles fehlen "
                f"(Grenze {max_fail_ratio:.1%}). Datei und Metadaten bleiben unverändert, "
                f"damit kein vollständiger Stand durch einen Teilstand ersetzt wird."
            )
        else:
            stream.commit()
            emit(f"✔ Parquet saved to: {parquet} ({stream.rows:,} rows)")
            update_bundesland_metadata(os.path.join(output_folder, pipeline.metadata_file), bundesland_id, now_iso())
            exported = True
    except BaseException:
        stream.discard()
        raise

    del tiles, batch, stream
    gc.collect()
    return exported


# --- Der ganze Lauf ---------------------------------------------------------


def data_age_days(metadata: dict, bundesland_id: str, now: datetime | None = None) -> float:
    """Alter des letzten Exports in Tagen; unendlich, wenn es noch keinen gab."""
    stamp = metadata.get("bundeslaender", {}).get(bundesland_id)
    if not stamp:
        return float("inf")
    exported = datetime.fromisoformat(stamp)
    if exported.tzinfo is None:
        exported = exported.replace(tzinfo=timezone.utc)
    return ((now or datetime.now(timezone.utc)) - exported).total_seconds() / 86400


def plan_bundeslaender(
    ids: list[str],
    metadata: dict,
    max_file_age_days: float | None = None,
    now: datetime | None = None,
) -> tuple[list[str], list[str], dict[str, float]]:
    """Reihenfolge und Auswahl fuer einen Lauf: aelteste Daten zuerst, frische ueberspringen.

    Aelteste zuerst, weil ein Lauf nicht immer alle Laender schafft: bricht er
    mittendrin ab, sind so wenigstens die Laender erneuert, die es am noetigsten
    hatten - statt jede Woche dieselben am Ende der alphabetischen Liste.

    max_file_age_days: Laender, deren Daten juenger sind, werden ausgelassen.
    Damit holt ein Nachlauf am Folgetag nur, was beim letzten Mal fehlte.

    Rueckgabe: (zu verarbeiten, uebersprungen, Alter in Tagen je Land).
    """
    ages = {b: data_age_days(metadata, b, now) for b in ids}
    ordered = sorted(ids, key=lambda b: (-ages[b], b))
    if max_file_age_days is None:
        return ordered, [], ages
    todo = [b for b in ordered if ages[b] >= max_file_age_days]
    fresh = [b for b in ordered if ages[b] < max_file_age_days]
    return todo, fresh, ages


def _age_label(age: float) -> str:
    return "noch nie" if age == float("inf") else f"{age:.1f} d"


def run_pipeline(
    pipeline: Pipeline,
    bundeslaender: list[str] | None = None,
    *,
    input_folder: str = "prep/tile_cache",
    output_folder: str = "output",
    log_path: str | None = None,
    max_file_age_days: float | None = 5,
    **kwargs,
) -> dict[str, bool]:
    """Alle Bundeslaender verarbeiten, Bilanz ziehen, Metadaten finalisieren.

    Rueckgabe: {bundesland_id: exportiert?} fuer die verarbeiteten Laender.
    kwargs gehen an process_bundesland (max_workers, limit_tiles,
    max_fail_ratio, retry_rounds, retry_pause).

    max_file_age_days gilt nur fuer die automatisch ermittelte Liste. Wer
    Laender explizit angibt, bekommt sie auch - nur in Altersreihenfolge.
    """
    emit = RunLog(log_path or os.path.join("logs", f"{pipeline.name}_run_latest.log"))
    metadata_path = os.path.join(output_folder, pipeline.metadata_file)
    explicit = bundeslaender is not None
    ids = bundeslaender or bundeslaender_mit_tiles(input_folder)
    todo, fresh, ages = plan_bundeslaender(
        ids, _read_metadata(metadata_path), None if explicit else max_file_age_days
    )
    token = load_access_token()

    emit(f"🚦 Pipeline {pipeline.name}: {len(todo)} von {len(ids)} Bundesländern, Mitschrift in {emit.path}")
    if fresh:
        emit(
            f"⏭️ Übersprungen, Daten jünger als {max_file_age_days} Tage: "
            + ", ".join(f"{b} ({_age_label(ages[b])})" for b in fresh)
        )
    emit("📋 Reihenfolge nach Datenalter: " + ", ".join(f"{b} ({_age_label(ages[b])})" for b in todo))

    results: dict[str, bool] = {}
    for bundesland_id in todo:
        results[bundesland_id] = process_bundesland(
            pipeline,
            bundesland_id,
            input_folder=input_folder,
            output_folder=output_folder,
            access_token=token,
            emit=emit,
            **kwargs,
        )
        gc.collect()

    aktualisiert = [b for b, ok in results.items() if ok]
    uebersprungen = [b for b, ok in results.items() if not ok]
    emit("")
    bilanz = f"===== Lauf beendet: {len(aktualisiert)}/{len(todo)} Bundesländer aktualisiert"
    if fresh:
        bilanz += f", {len(fresh)} frisch übersprungen"
    emit(bilanz + " =====")
    if uebersprungen:
        # scripts/run_worker_with_vpn.sh greps for "Nicht aktualisiert" to report
        # the run as failed - keep the wording (pinned by test_run_pipeline_bilanz_und_mitschrift).
        emit(f"❌ Nicht aktualisiert, alter Stand bleibt stehen: {', '.join(uebersprungen)}")

    # Frisch uebersprungene Laender zaehlen nicht als unvollstaendig - ihre
    # Daten sind per Definition juenger als die Grenze.
    finalize_metadata(metadata_path, uebersprungen, emit)
    return results


# --- Aufruf von der Kommandozeile -------------------------------------------


def _bundesland_id(wert: str) -> str:
    if not BUNDESLAND_ID.match(wert):
        raise argparse.ArgumentTypeError(f"{wert!r} ist keine Bundesland-ID wie DE-NW")
    return wert


def main(argv: list[str] | None = None) -> int:
    """`python3 -m mapillary_pipeline ts|mk` - siehe Moduldocstring.

    Fehlerverhalten wie zuvor im Notebook: Eine Ausnahme beendet den Prozess
    mit Status 1, und run_worker_with_vpn.sh bricht vor dem B2-Upload ab. Ein
    Land, das an der Reissleine haengen bleibt, ist dagegen kein Fehler - es
    behaelt seinen alten Stand, und der Lauf geht weiter.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m mapillary_pipeline",
        description="Mapillary-Erkennungen je Bundesland holen und exportieren.",
    )
    parser.add_argument("pipeline", choices=sorted(PIPELINES), help="ts = Verkehrszeichen, mk = Map Feature Points")
    parser.add_argument(
        "--bundesland", nargs="+", type=_bundesland_id, metavar="DE-XX",
        help="nur diese Laender, unabhaengig vom Datenalter (Standard: alle mit Tile-Cache)",
    )
    parser.add_argument("--limit-tiles", type=int, metavar="N", help="Probelauf: nur die ersten N Tiles je Land")
    parser.add_argument("--output-folder", default="output", help="Zielordner (Standard: output)")
    args = parser.parse_args(argv)

    # Ein Teilstand im echten Ausgabeordner bekaeme einen frischen Zeitstempel:
    # der naechste Wochenlauf hielte das Land fuer aktuell, ueberspraenge es und
    # luede den Teilstand hoch - genau der Schaden vom 26.08.2026.
    if args.limit_tiles and os.path.abspath(args.output_folder) == os.path.abspath("output"):
        parser.error("--limit-tiles nur mit eigenem --output-folder, nie in output/")

    kwargs = {"limit_tiles": args.limit_tiles} if args.limit_tiles else {}
    run_pipeline(PIPELINES[args.pipeline], args.bundesland, output_folder=args.output_folder, **kwargs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
