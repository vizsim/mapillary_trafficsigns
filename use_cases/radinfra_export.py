"""The weekly export for radinfra.de: GeoJSON, chart, README, history and vector tiles.

    python3 use_cases/radinfra_export.py ts   # traffic signs   -> cycleway_complete_campaign/ts_output/
    python3 use_cases/radinfra_export.py mk   # bicycle symbols -> cycleway_complete_marking_campaign/mk_output/

Runs unattended on the server, from the repository root, right after
`python3 -m mapillary_pipeline ts|mk` (scripts/run_mapillary_notebooks.sh);
scripts/upload_outputs_to_b2.sh then publishes the folder. Until December 2026
the notebooks radinfra_1_export and radinfra_2_pmtiles of both cycleway
campaigns did this under nbconvert; the steps, settings and messages are theirs.

There is no sync_features here: on the server the parquets in output/ come from
the step before, and a sync would replace them with last week's copy on B2.

Paths are relative to the working directory, the repository root.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import geopandas as gpd
import pandas as pd

import cw_campaign as cw
import vectortiles

DATA = Path("output")
TILE_CACHE = "prep/tile_cache/DE-*_tiles.json"
MOTORWAYS = Path("use_cases/utils/processed_motorways_germany_251215.parquet")  # hardly changes
BOUNDARY = Path("use_cases/utils/OSMB-germany.geojson.gz")
SIGNS_OUT = Path("use_cases/cycleway_complete_campaign/ts_output")
MARKINGS_OUT = Path("use_cases/cycleway_complete_marking_campaign/mk_output")

# radinfra.de looks further back than the MapRoulette campaigns: every sighting
# counts here, not only signs that have stood for months.
SEEN_AFTER = "2023-01-01"
# Markings: a guard against implausible dates in the raw data, and the minimum
# time between first and last sighting.
MARKINGS_FIRST_SEEN_AFTER = "2000-01-01"
MARKINGS_MIN_DAYS = 180

# Only the columns needed - the ts worker has 6 GB, the mk worker 6.5 GB, and the
# map-feature parquets carry every feature class.
COLUMNS = ["id", "value", "first_seen_at", "last_seen_at", "geometry"]


def export_signs(out=SIGNS_OUT, data=DATA, tile_cache=TILE_CACHE, motorways=MOTORWAYS, history_url=cw.SIGN_HISTORY_URL):
    """Cycling-related traffic signs for radinfra.de, into `out`."""
    out = Path(out)
    data = Path(data)
    out.mkdir(parents=True, exist_ok=True)
    print("Zeichen:", ", ".join(sorted({code for code, _ in cw.ZEICHEN.values()})))

    # The completeness guard stops the run when a state file is missing: it would be
    # missing from the published data too, as it silently was on 26.08.2026.
    expected = cw.count_expected_states(tile_cache)
    print("Tile-Cache kennt", expected, "Bundesländer")
    signs = cw.load_features(data, values=cw.ZEICHEN, columns=COLUMNS, expect_files=expected)
    ml_data_from, processed_date = _report_metadata(data / "ml-ts_metadata.json")

    # No minimum standing time here, unlike the MapRoulette campaign.
    signs = cw.filter_stable_signs(signs, SEEN_AFTER, min_months=0)

    # Signs at motorways are mostly false detections. No reset_index: the index
    # becomes the top-level id of the features.
    distance = cw.distance_to_nearest(signs, gpd.read_parquet(motorways), cw.AUTOBAHN_ABSTAND_M)
    signs = signs[distance == float("inf")]
    print(f"nach Autobahn-Filter: {len(signs):,}".replace(",", "."))

    signs = cw.add_hinweis(cw.add_sign_labels(signs))
    export = signs[cw.EXPORT_SPALTEN]
    del signs
    print(export["Hinweis"].str.strip().ne("").sum(), "Zeichen mit Hinweistext")

    geojson = out / "mapillary_trafficsigns_bicycle_latest.geojson.gz"
    cw.write_geojson_gz(export, geojson)
    cw.assert_ids_are_strings(geojson)

    plot_signs_by_month(export, out / "signs_by_month.svg")

    stand = cw.dataset_stand([ml_data_from, processed_date])
    print("Datenstand für die README:", stand)
    counts = export["traffic_sign_description"].value_counts().to_dict()
    # Read before appending, or the reference would be this very run.
    history = cw.load_sign_history(out, url=history_url)
    previous, previous_date = cw.latest_sign_counts(history, before=stand)
    print("Vergleichslauf:", previous_date or "keiner - Delta-Spalte bleibt leer")
    readme = cw.build_readme(
        counts,
        stand,
        previous=previous,
        previous_date=previous_date,
        seit=SEEN_AFTER,
        autobahn_abstand_m=int(cw.AUTOBAHN_ABSTAND_M),
    )
    (out / "README.md").write_text(readme, encoding="utf-8")
    cw.append_sign_history(out, stand, counts, runs=history, url=history_url)

    vectortiles.geojson_gz_to_pmtiles(geojson, out / "mapillary_trafficsigns_bicycle_latest.pmtiles")


def export_markings(out=MARKINGS_OUT, data=DATA, tile_cache=TILE_CACHE, boundary=BOUNDARY, history_url=cw.MARKING_HISTORY_URL):
    """Bicycle symbols painted on the road for radinfra.de, into `out`."""
    out = Path(out)
    data = Path(data)
    out.mkdir(parents=True, exist_ok=True)
    print("Markierungen:", ", ".join(cw.MARKIERUNGEN))

    expected = cw.count_expected_states(tile_cache)
    print("Tile-Cache kennt", expected, "Bundesländer")
    marks = cw.load_features(
        data,
        prefix=cw.PREFIX_MARKIERUNGEN,
        values=cw.MARKIERUNGEN,
        columns=COLUMNS,
        expect_files=expected,
        seen_after=SEEN_AFTER,
        first_seen_after=MARKINGS_FIRST_SEEN_AFTER,
    )
    ml_data_from, processed_date = _report_metadata(data / "ml-mf_metadata.json")

    # The parquets are cut along zoom-14 tiles; border tiles reach abroad.
    marks = cw.clip_to_boundary(marks, cw.load_boundary(boundary))
    # Two sightings some time apart: a single one may be a false detection or a
    # temporary marking.
    marks = cw.filter_by_days_seen(marks, MARKINGS_MIN_DAYS)

    export = cw.add_marking_label(marks)[cw.EXPORT_SPALTEN_MARKIERUNGEN]
    del marks
    geojson = out / "mapillary_markings_bicycle_latest.geojson.gz"
    cw.write_geojson_gz(export, geojson)
    cw.assert_ids_are_strings(geojson)

    plot_markings_by_month(export, out / "markings_by_month.svg")

    stand = cw.dataset_stand([ml_data_from, processed_date])
    print("Datenstand für die README:", stand)
    counts = export["MapFeaturePoint"].value_counts().to_dict()
    history = cw.load_sign_history(out, url=history_url, filename=cw.MARKING_HISTORY_FILENAME)
    previous, previous_date = cw.latest_sign_counts(history, before=stand)
    print("Vergleichslauf:", previous_date or "keiner - Delta bleibt leer")
    readme = cw.build_readme_markierungen(
        counts,
        stand,
        previous=previous,
        previous_date=previous_date,
        seit=SEEN_AFTER,
        min_days=MARKINGS_MIN_DAYS,
    )
    (out / "README.md").write_text(readme, encoding="utf-8")
    cw.append_sign_history(
        out, stand, counts, runs=history, filename=cw.MARKING_HISTORY_FILENAME, url=history_url
    )

    vectortiles.geojson_gz_to_pmtiles(geojson, out / "mapillary_markings_bicycle_latest.pmtiles")


def _report_metadata(path):
    ml_data_from, processed_date, states = cw.read_dataset_metadata(path)
    print("ml_data_from: ", ml_data_from)
    print("processed_date:", processed_date)
    print("Bundesländer:  ", len(states))
    return ml_data_from, processed_date


# --- Charts -----------------------------------------------------------------
# Presentation only. Each month keeps its slot, months without a detection too,
# so the time axis stays linear.


def _months(dates):
    return pd.to_datetime(dates).dt.to_period("M").dt.to_timestamp()


def _style():
    import seaborn as sns

    sns.set_theme(style="whitegrid", context="notebook", rc={
        "axes.facecolor": "#e4e4ed",
        "figure.facecolor": "#DADADF",
        "grid.linestyle": ":",
        "grid.alpha": 0.7,
    })


def _finish(fig, ax, months, totals, ylabel, title, path):
    """Axes, labels and the total above each bar, then write the SVG."""
    import matplotlib.pyplot as plt
    import matplotlib.ticker as mtick
    from matplotlib.ticker import FuncFormatter

    ax.set_xticks(range(len(months)))
    ax.set_xticklabels([d.strftime("%Y-%m") for d in months], rotation=45, ha="right")
    ax.tick_params(axis="x", labelsize=9)
    ax.ticklabel_format(style="plain", axis="y")
    ax.yaxis.set_major_formatter(FuncFormatter(lambda x, pos: f"{x:,.0f}"))
    ax.yaxis.set_major_locator(mtick.MaxNLocator(integer=True))
    ax.tick_params(axis="y", labelsize=10)
    ax.grid(axis="y", linestyle=":", linewidth=0.8, alpha=0.6)
    ax.set_xlabel("Year-Month")
    ax.set_ylabel(ylabel)
    ax.set_title(title)

    for i, total in enumerate(totals):
        if total > 0:
            ax.text(i, total + max(totals) * 0.01, str(int(total)), ha="center", va="bottom", fontsize=9)

    plt.tight_layout()
    plt.savefig(path, bbox_inches="tight")
    plt.close(fig)


def plot_signs_by_month(export, path):
    """Stacked bars of the signs per month of their last sighting, per sign."""
    import matplotlib.pyplot as plt

    _style()
    month = _months(export["last_seen_at"])
    pivot = export.groupby([month.rename("month"), "traffic_sign_description"]).size().unstack(fill_value=0).sort_index()
    pivot = pivot.reindex(pd.date_range(pivot.index.min(), pivot.index.max(), freq="MS"), fill_value=0)
    pivot.index.name = "month"

    # In the order of the README table, so that chart and table match. Grouped by
    # the German name (the column values), labelled with the English one.
    order = [(c, b, e) for c, _, b, e, *_ in cw.README_ZEICHEN if b in pivot.columns]
    top_to_bottom = [b for _, b, _ in order]
    colours = [plt.get_cmap("tab10")(i) for i in range(len(top_to_bottom))]

    fig, ax = plt.subplots(figsize=(14, 6))
    pivot[top_to_bottom[::-1]].plot(kind="bar", stacked=True, ax=ax, color=colours[::-1])

    # Legend in the same order, the sign codes aligned in monospace.
    handles = dict(zip(*reversed(ax.get_legend_handles_labels())))
    width = max(len(c) for c, _, _ in order)
    ax.legend(
        [handles[b] for _, b, _ in order],
        [f"{c.ljust(width)}    {e}".replace(" ", " ") for c, _, e in order],
        title="Traffic sign – bicycle infrastructure",
        bbox_to_anchor=(1.02, 1), loc="upper left",
        prop={"family": "monospace", "size": 9},
        handletextpad=1.5, labelspacing=0.7,
    )

    _finish(fig, ax, pivot.index, pivot.sum(axis=1).to_numpy(), "Number of signs",
            "Detected traffic signs per month\nBicycle infrastructure", path)


def plot_markings_by_month(export, path):
    """Bars of the bicycle symbols per month of their last sighting."""
    import matplotlib.pyplot as plt

    _style()
    month = _months(export["last_seen_at"])
    per_month = export.groupby(month).size().sort_index()
    per_month = per_month.reindex(pd.date_range(per_month.index.min(), per_month.index.max(), freq="MS"), fill_value=0)

    fig, ax = plt.subplots(figsize=(14, 6))
    per_month.plot(kind="bar", ax=ax, color=plt.get_cmap("tab10")(0))

    _finish(fig, ax, per_month.index, per_month.to_numpy(), "Number of markings",
            "Detected road markings per month\nBicycle symbol", path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Weekly export for radinfra.de.")
    parser.add_argument("pipeline", choices=["ts", "mk"], help="ts = traffic signs, mk = road markings")
    args = parser.parse_args(argv)
    {"ts": export_signs, "mk": export_markings}[args.pipeline]()


if __name__ == "__main__":
    main()
