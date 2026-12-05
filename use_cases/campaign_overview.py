"""Overview of the MapRoulette campaigns: when each was last refreshed, how far along it is.

Rewrites the table between the markers in use_cases/README.md:

    uv run python use_cases/campaign_overview.py

Run it after the upload of a campaign round and commit the README with the round.
It reads only public data: each challenge from the MapRoulette API (no key needed),
the date of the last commit of each task file from git, and the OSM extract date
(`set_date`) from the notebook as it was in that commit.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import date
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
README = HERE / "README.md"

CHALLENGE_API = "https://maproulette.org/api/v2/challenge/{}"
CHALLENGE_PAGE = "https://maproulette.org/browse/challenges/{}"

START = "<!-- campaign-overview:start -->"
END = "<!-- campaign-overview:end -->"

# Folder -> (label, challenge id), in the order of the table.
CAMPAIGNS = {
    "cycleway_complete_campaign": ("Cycleway signs", 52916),
    "cycleway_complete_marking_campaign": ("Cycleway markings", 53882),
    "access_restrictions_campaign": ("Access restrictions", 54768),
    "pedestrian_crossing_campaign": ("Pedestrian crossings", 53589),
    "schools_tempo30_campaign": ("Tempo 30 near schools", 52985),
    "maxspeed_accidents_campaign": ("Maxspeed and accidents", 57279),
    "pedestrian_crossing_marking_campaign": ("Zebra crossing markings", 53697),
}

# completionMetrics of the challenge -> column. Together they add up to all tasks;
# the remaining keys (deleted, answered, validated) are 0 in these challenges.
# "disabled" is status 9: open tasks an upload closed because their id was missing.
COUNTS = {
    "available": "Open",
    "fixed": "Fixed",
    "falsePositive": "Not an issue",
    "alreadyFixed": "Already fixed",
    "tooHard": "Too hard",
    "skipped": "Skipped",
    "disabled": "Closed by upload",
}
DONE = ("fixed", "falsePositive", "alreadyFixed")


def task_file(folder):
    files = sorted(folder.glob("maproulette_tasks_*.geojson"))
    if len(files) != 1:
        raise RuntimeError(f"{folder.name}: expected one task file, found {len(files)}")
    return files[0]


def _git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True).stdout


def last_round(task_path, notebook):
    """Day of the last round and the notebook's text as it was then.

    The day is that of the last commit of the task file. The notebook comes from the
    same commit, so its `set_date` belongs to the file even when the next round has
    already moved it on. "uncommitted" while the task file differs from that commit:
    then the working copies are the round.
    """
    folder = task_path.parent
    if _git(folder, "status", "--porcelain", "--", task_path.name).strip():
        return "uncommitted", notebook.read_text(encoding="utf-8")
    commit, _, day = _git(folder, "log", "-1", "--format=%H %as", "--", task_path.name).strip().partition(" ")
    if not commit:
        return "never", ""
    shown = subprocess.run(
        ["git", "-C", str(folder), "show", f"{commit}:./{notebook.name}"], capture_output=True, text=True
    )
    return day, shown.stdout if shown.returncode == 0 else ""


def osm_date(notebook_text):
    """The `set_date` in a notebook's text as YYYY-MM-DD, "" if it has none."""
    dates = set(re.findall(r'set_date = \\"(\d{6})\\"', notebook_text))
    if len(dates) != 1:
        return ""
    yymmdd = dates.pop()
    return f"20{yymmdd[:2]}-{yymmdd[2:4]}-{yymmdd[4:]}"


def fetch_challenge(challenge_id):
    response = requests.get(CHALLENGE_API.format(challenge_id), timeout=60)
    response.raise_for_status()
    return response.json()


def table_row(folder, label, challenge, round_date, osm):
    metrics = challenge["completionMetrics"]
    total = metrics["total"]
    done = sum(metrics[key] for key in DONE)
    # Tasks an upload closed were never worked on; they would only water the share down.
    worked_on = total - metrics.get("disabled", 0)
    link = f"[{challenge['id']}]({CHALLENGE_PAGE.format(challenge['id'])})"
    if challenge["isArchived"]:
        link += " (archived)"
    cells = [
        f"[{label}]({folder}/)",
        link,
        round_date,
        osm,
        (challenge.get("lastTaskRefresh") or "")[:10],
        f"{total:,}",
        # Rounded down: 1,051 of 1,053 is not done yet.
        f"{100 * done // worked_on}%" if worked_on else "",
        *(f"{metrics.get(key, 0):,}" for key in COUNTS),
    ]
    return "| " + " | ".join(cells) + " |"


def render(rows, as_of):
    header = ["Campaign", "Challenge", "Last round", "OSM", "Rebuilt", "Tasks", "Done", *COUNTS.values()]
    align = ["---"] * 5 + ["---:"] * (len(header) - 5)
    return "\n".join(
        [
            f"As of {as_of}. The counts change every day; the challenge link shows them live.",
            "",
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(align) + " |",
            *rows,
        ]
    )


def replace_between_markers(text, table):
    start, end = text.find(START), text.find(END)
    if start < 0 or end < start:
        raise RuntimeError(f"README needs the markers {START} and {END}, in that order")
    return text[: start + len(START)] + "\n" + table + "\n" + text[end:]


def main():
    rows = []
    for folder_name, (label, challenge_id) in CAMPAIGNS.items():
        folder = HERE / folder_name
        challenge = fetch_challenge(challenge_id)
        day, notebook_text = last_round(task_file(folder), folder / "maproulette_tasks.ipynb")
        rows.append(table_row(folder_name, label, challenge, day, osm_date(notebook_text)))
        print(f"{challenge_id}: {json.dumps(challenge['completionMetrics'])}")
    text = README.read_text(encoding="utf-8")
    README.write_text(replace_between_markers(text, render(rows, date.today().isoformat())), encoding="utf-8")
    print(f"written: {README}")


if __name__ == "__main__":
    main()
