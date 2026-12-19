"""What the rater clicks is exactly what lands in the rated CSV, and survives reloads.
AI-generated.
"""

from conftest import (
    SIRENS_ROWS,
    UNRATED_HEADER,
    open_item,
    read_cells,
    save,
    sirens_rated_path,
    write_csv,
)


def rate_everything(state):
    """Simulate a rater working through the sirens recall in the first pass. AI-generated."""
    # Segment 0: one match, broad summary, confidence 5.
    state[0]["matches"] = "0"
    state[0]["on"] = ["summary"]
    state[0]["conf1"] = 5
    # Segment 1: replace the pre-filled suggestion, highlight two spans as factual error,
    # write a comment with CSV-hostile characters.
    state[1]["matches"] = "2,1"
    state[1]["highlights"] = [{"cat": "error", "start": 4, "end": 8}, {"cat": "error", "start": 13, "end": 23}]
    state[1]["comment"] = 'Nico is a boy, not a girl; she "left"\nlater'
    state[1]["conf1"] = 3
    # Segment 2 is the blank row: left alone.
    # Segment 3: keep the suggestion, highlight a span inside the leading-space text, meta.
    state[3]["highlights"] = [{"cat": "inference", "start": 2, "end": 11}]
    state[3]["on"] = ["meta"]
    state[3]["conf1"] = 1
    # Segment 4: clear the suggested match (rater says nothing matches).
    state[4]["matches"] = ""
    state[4]["conf1"] = 4
    return state


def test_first_pass_clicks_are_saved_cell_by_cell(alice, bench):
    """Every click of a first-pass session ends up in the right row and column. AI-generated."""
    state = rate_everything(open_item(alice))
    resp = save(alice, state, client_seq=1)
    assert resp.status_code == 200, resp.get_json()

    df = read_cells(sirens_rated_path(bench))
    assert len(df) == len(SIRENS_ROWS)
    assert list(df["story_segments"]) == ["0", "2, 1", "", "4", ""]
    assert list(df["summary"]) == ["TRUE", "", "", "", ""]
    assert list(df["factual_error"]) == ["", "4-8;13-23", "", "", ""]
    assert list(df["inference"]) == ["", "", "", "2-11", ""]
    assert list(df["meta"]) == ["", "", "", "TRUE", ""]
    assert list(df["confabulation"]) == [""] * 5
    assert df.loc[1, "comment"] == 'Nico is a boy, not a girl; she "left"\nlater'
    assert list(df["confidence_1"]) == ["5", "3", "", "1", "4"]
    assert list(df["confidence"]) == [""] * 5
    assert list(df["first-pass-rated"]) == ["TRUE", "TRUE", "", "TRUE", "TRUE"]
    assert list(df["second-pass-rated"]) == [""] * 5


def test_saved_file_keeps_source_text_and_extra_columns(alice, bench):
    """Recall text stays byte-identical and unknown source columns are carried through. AI-generated."""
    save(alice, rate_everything(open_item(alice)), client_seq=1)

    df = read_cells(sirens_rated_path(bench))
    assert list(df.columns[:len(UNRATED_HEADER)]) == UNRATED_HEADER
    assert list(df["recall_text"]) == [row[1] for row in SIRENS_ROWS]
    assert list(df["recall_segment"]) == [row[0] for row in SIRENS_ROWS]
    assert list(df["model_note"]) == [row[10] for row in SIRENS_ROWS]


def test_reopening_shows_exactly_what_was_saved(alice, bench):
    """After a save, reloading the page restores the same state, highlights included. AI-generated."""
    state = rate_everything(open_item(alice))
    save(alice, state, client_seq=1)

    reopened = open_item(alice)
    assert reopened[1]["highlights"] == state[1]["highlights"]
    assert reopened[3]["highlights"] == state[3]["highlights"]
    # The highlighted substring is the one the rater selected (offsets are not shifted
    # by stripping/whitespace changes in the recall text).
    assert reopened[3]["text"][2:11] == "and then,"
    assert [r["matches"] for r in reopened] == ["0", "2,1", "", "4", ""]
    assert [r["on"] for r in reopened] == [["summary"], [], [], ["meta"], []]
    assert [r["conf1"] for r in reopened] == [5, 3, None, 1, 4]
    assert reopened[1]["comment"] == state[1]["comment"]


def test_reload_and_autosave_without_changes_is_lossless(alice, bench, monkeypatch):
    """Open -> autosave with no edits, repeated, must not drift the file at all. AI-generated."""
    save(alice, rate_everything(open_item(alice)), client_seq=1)
    first = sirens_rated_path(bench).read_bytes()

    for seq in (2, 3):
        save(alice, open_item(alice), client_seq=seq)
    assert sirens_rated_path(bench).read_bytes() == first


def test_unclicking_clears_previous_values(alice, bench):
    """Removing a match, pill, highlight, comment or confidence leaves no stale value. AI-generated."""
    save(alice, rate_everything(open_item(alice)), client_seq=1)

    state = open_item(alice)
    state[0]["matches"] = ""
    state[0]["on"] = []
    state[0]["conf1"] = None
    state[1]["highlights"] = []
    state[1]["comment"] = ""
    save(alice, state, client_seq=2)

    df = read_cells(sirens_rated_path(bench))
    assert df.loc[0, "story_segments"] == ""
    assert df.loc[0, "summary"] == ""
    assert df.loc[0, "confidence_1"] == ""
    assert df.loc[0, "first-pass-rated"] == ""
    assert df.loc[1, "factual_error"] == ""
    assert df.loc[1, "comment"] == ""
    # Untouched rows are unchanged.
    assert df.loc[3, "inference"] == "2-11"
    assert df.loc[1, "confidence_1"] == "3"


def test_overlapping_highlights_of_different_categories_are_kept_apart(alice, bench):
    """Spans in different pill categories on one segment go to their own columns. AI-generated."""
    state = open_item(alice)
    state[0]["highlights"] = [
        {"cat": "distortion", "start": 0, "end": 10},
        {"cat": "opinion", "start": 5, "end": 20},
        {"cat": "confabulation", "start": 30, "end": 45},
    ]
    state[0]["conf1"] = 2
    save(alice, state, client_seq=1)

    df = read_cells(sirens_rated_path(bench))
    assert df.loc[0, "distortion"] == "0-10"
    assert df.loc[0, "opinion"] == "5-20"
    assert df.loc[0, "confabulation"] == "30-45"
    by_start = lambda h: h["start"]
    assert sorted(open_item(alice)[0]["highlights"], key=by_start) == sorted(state[0]["highlights"], key=by_start)


def test_raters_do_not_see_or_overwrite_each_other(bench):
    """Two raters on the same item write to separate files and each sees only their own. AI-generated."""
    from conftest import login

    alice, bob = login("alice"), login("bob")
    state_a = open_item(alice)
    state_a[0]["matches"] = "0"
    state_a[0]["conf1"] = 5
    state_b = open_item(bob)
    state_b[0]["matches"] = "3"
    state_b[0]["conf1"] = 1
    save(alice, state_a, client_seq=1)
    save(bob, state_b, client_seq=1)

    assert read_cells(sirens_rated_path(bench, "alice")).loc[0, "story_segments"] == "0"
    assert read_cells(sirens_rated_path(bench, "bob")).loc[0, "story_segments"] == "3"
    assert open_item(alice)[0]["matches"] == "0"
    assert open_item(bob)[0]["matches"] == "3"


def test_float_like_matches_in_source_are_normalized(alice, bench):
    """Pandas reads a numeric match column with blanks as floats ("4.0"); events must stay ints. AI-generated."""
    path = bench / "unrated" / "narraters-training-matching" / "sirens" / "matches" / "sub-0001-recall-sirens-matched.csv"
    write_csv(path, [["recall_segment", "recall_text", "story_segments"],
                     ["0", "So, this story is about a person called Nico,", "4"],
                     ["1", "and then the sirens stopped for good.", ""]])
    state = open_item(alice)
    assert [r["matches"] for r in state] == ["4", ""]
    state[0]["conf1"] = 3
    save(alice, state, client_seq=1)
    assert list(read_cells(sirens_rated_path(bench))["story_segments"]) == ["4", ""]


def test_tsv_source_is_saved_as_tsv(alice, bench):
    """A .tsv recall file is written back tab-separated, not as commas in a .tsv. AI-generated."""
    matches = bench / "unrated" / "narraters-training-matching" / "sirens" / "matches"
    (matches / "sub-0001-recall-sirens-matched.csv").unlink()
    (matches / "sub-0001-recall-sirens-matched.tsv").write_text(
        "recall_segment\trecall_text\tstory_segments\n"
        "0\tSo, this story is about a person called Nico,\t\n", encoding="utf-8")
    state = open_item(alice)
    state[0]["matches"] = "0, 1"
    state[0]["conf1"] = 4
    save(alice, state, client_seq=1)

    rated = sirens_rated_path(bench).with_suffix(".tsv")
    header, row = rated.read_text(encoding="utf-8").splitlines()
    assert header.split("\t")[:3] == ["recall_segment", "recall_text", "story_segments"]
    assert row.split("\t")[:3] == ["0", "So, this story is about a person called Nico,", "0, 1"]
    assert open_item(alice)[0]["matches"] == "0,1"
