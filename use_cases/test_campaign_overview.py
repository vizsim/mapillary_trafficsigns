import pytest

import campaign_overview as overview

CHALLENGE = {
    "id": 54768,
    "isArchived": False,
    "lastTaskRefresh": "2026-11-14T09:36:29.807Z",
    "completionMetrics": {
        "total": 4100,
        "available": 1426,
        "fixed": 1059,
        "falsePositive": 222,
        "alreadyFixed": 124,
        "tooHard": 116,
        "skipped": 1153,
        "disabled": 0,
    },
}


def test_table_row_counts_add_up_and_done_leaves_out_open_ones():
    row = overview.table_row("access_restrictions_campaign", "Access", CHALLENGE, "2026-10-18", "2026-10-17")
    cells = [cell.strip() for cell in row.strip("|").split("|")]

    assert cells[:6] == [
        "[Access](access_restrictions_campaign/)",
        "[54768](https://maproulette.org/browse/challenges/54768)",
        "2026-10-18",
        "2026-10-17",
        "2026-11-14",
        "4,100",
    ]
    # Fixed, not an issue and already fixed are done: 1,405 of 4,100.
    assert cells[6] == "34%"
    assert cells[7:] == ["1,426", "1,059", "222", "124", "116", "1,153", "0"]
    assert len(cells) == len(overview.render([], "x").splitlines()[2].strip("|").split("|"))


def test_table_row_leaves_tasks_closed_by_an_upload_out_of_done():
    # 53882 after the upload of 05.12.2026: 157 open tasks closed, 510 of the other 923 done.
    metrics = {
        "total": 1080, "available": 413, "fixed": 392, "falsePositive": 84,
        "alreadyFixed": 34, "tooHard": 0, "skipped": 0, "disabled": 157,
    }
    row = overview.table_row("x", "X", {**CHALLENGE, "completionMetrics": metrics}, "", "")
    assert "| 55% |" in row
    assert row.endswith("| 157 |")


def test_table_row_marks_an_archived_challenge():
    row = overview.table_row("x", "X", {**CHALLENGE, "isArchived": True}, "", "")
    assert "(archived)" in row


def test_replace_between_markers_keeps_the_text_around():
    text = f"intro\n{overview.START}\nold\n{overview.END}\noutro\n"
    assert overview.replace_between_markers(text, "new") == f"intro\n{overview.START}\nnew\n{overview.END}\noutro\n"


def test_replace_between_markers_refuses_a_readme_without_them():
    with pytest.raises(RuntimeError):
        overview.replace_between_markers("no markers", "new")


def test_table_row_rounds_done_down():
    metrics = {**CHALLENGE["completionMetrics"], "total": 1053, "fixed": 1051, "falsePositive": 0, "alreadyFixed": 0}
    row = overview.table_row("x", "X", {**CHALLENGE, "completionMetrics": metrics}, "", "")
    assert "| 99% |" in row


def test_osm_date_reads_set_date_from_the_notebook_text():
    assert overview.osm_date('{"source": ["set_date = \\"261204\\"\\n"]}') == "2026-12-04"
    assert overview.osm_date('{"source": []}') == ""
