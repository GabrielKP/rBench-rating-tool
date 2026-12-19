"""Bad, partial, stale, concurrent or failing saves never corrupt or lose saved work.
AI-generated.
"""

import threading

import pandas as pd
import pytest
from conftest import (
    SIRENS_ID,
    login,
    open_item,
    read_cells,
    save,
    save_payload,
    sirens_rated_path,
    write_csv,
)


@pytest.fixture
def saved(alice, bench):
    """Alice has a rated file with real work in it; returns its bytes. AI-generated."""
    state = open_item(alice)
    state[0]["matches"] = "0"
    state[0]["conf1"] = 5
    state[1]["highlights"] = [{"cat": "error", "start": 4, "end": 8}]
    state[1]["conf1"] = 3
    assert save(alice, state, client_seq=100).status_code == 200
    return sirens_rated_path(bench).read_bytes()


def full_payload(alice, client_seq):
    """A valid save payload of the current state. AI-generated."""
    return save_payload(open_item(alice), client_seq)


def drop_segment(p):
    p["segments"] = p["segments"][:-1]


def duplicate_index(p):
    p["segments"][1]["index"] = 0


def string_index(p):
    p["segments"][0]["index"] = "0"


def float_index(p):
    p["segments"][0]["index"] = 0.0


def extra_segment(p):
    p["segments"].append(dict(p["segments"][0], index=len(p["segments"])))


def no_segments(p):
    p["segments"] = []


def segments_not_a_list(p):
    p["segments"] = "all of them"


def garbage_range(p):
    p["segments"][1]["error_ranges"] = [{"start": "abc", "end": 3}]


def matches_not_a_string(p):
    p["segments"][0]["matched_event"] = [1, 2]


@pytest.mark.parametrize("corrupt", [
    drop_segment, duplicate_index, string_index, float_index, extra_segment,
    no_segments, segments_not_a_list, garbage_range, matches_not_a_string,
])
def test_bad_payload_is_rejected_and_file_untouched(alice, bench, saved, corrupt):
    """A partial, duplicated or malformed submission writes nothing. AI-generated."""
    payload = full_payload(alice, client_seq=200)
    payload["segments"][0]["comment"] = "this must not be written"
    corrupt(payload)
    resp = alice.post(f"/api/rate/{SIRENS_ID}/save", json=payload)
    assert resp.status_code >= 400
    assert sirens_rated_path(bench).read_bytes() == saved


@pytest.mark.parametrize("body", [b"", b"not json", b"null", b"[1, 2]", b'"segments"'])
def test_non_object_body_is_rejected_and_file_untouched(alice, bench, saved, body):
    """A truncated beacon or junk body writes nothing. AI-generated."""
    resp = alice.post(f"/api/rate/{SIRENS_ID}/save", data=body, content_type="text/plain")
    assert resp.status_code >= 400
    assert sirens_rated_path(bench).read_bytes() == saved


def test_partial_submission_before_first_save_creates_no_file(alice, bench):
    """A partial first save must not create a half-filled rated file. AI-generated."""
    payload = full_payload(alice, client_seq=1)
    drop_segment(payload)
    resp = alice.post(f"/api/rate/{SIRENS_ID}/save", json=payload)
    assert resp.status_code == 409
    assert resp.get_json()["error_code"] == "row_mismatch"
    assert not sirens_rated_path(bench).exists()


def test_stale_save_arriving_late_is_dropped(alice, bench):
    """An older autosave landing after a newer one (beacon vs debounce) is ignored. AI-generated."""
    state = open_item(alice)
    state[0]["matches"] = "1"
    state[0]["conf1"] = 2
    old = save_payload(state, client_seq=1000)
    state[0]["matches"] = "0, 3"
    state[0]["conf1"] = 5
    new = save_payload(state, client_seq=2000)

    assert alice.post(f"/api/rate/{SIRENS_ID}/save", json=new).status_code == 200
    resp = alice.post(f"/api/rate/{SIRENS_ID}/save", json=old)
    assert resp.get_json().get("skipped") == "stale"

    df = read_cells(sirens_rated_path(bench))
    assert df.loc[0, "story_segments"] == "0, 3"
    assert df.loc[0, "confidence_1"] == "5"


def test_concurrent_saves_newest_wins_and_file_is_consistent(alice, bench):
    """Many simultaneous saves (two tabs, beacon + autosave) leave the newest whole snapshot. AI-generated."""
    base = open_item(alice)
    n_threads = 12
    clients = [login("alice") for _ in range(n_threads)]
    barrier = threading.Barrier(n_threads)
    statuses = []

    def worker(seq, client):
        state = [dict(r) for r in base]
        for r in state:
            r["comment"] = f"version {seq}"
            r["conf1"] = seq % 5 + 1
        payload = save_payload(state, client_seq=seq)
        barrier.wait()
        statuses.append(client.post(f"/api/rate/{SIRENS_ID}/save", json=payload).status_code)

    threads = [threading.Thread(target=worker, args=(seq, c)) for seq, c in enumerate(clients, start=1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert statuses == [200] * n_threads
    df = read_cells(sirens_rated_path(bench))
    assert len(df) == len(base)
    # Every row comes from the same (newest) snapshot: no mixing of versions.
    assert set(df["comment"]) == {f"version {n_threads}"}
    assert not list(sirens_rated_path(bench).parent.glob("*.tmp"))


def test_crash_while_writing_keeps_previous_file(alice, bench, saved, monkeypatch):
    """If writing fails half-way (disk full, killed process) the old file stays intact. AI-generated."""
    def broken_to_csv(self, path, *args, **kwargs):
        with open(path, "w") as f:
            f.write("recall_segment,recall_te")
        raise OSError("No space left on device")

    with monkeypatch.context() as m:
        m.setattr(pd.DataFrame, "to_csv", broken_to_csv)
        resp = alice.post(f"/api/rate/{SIRENS_ID}/save", json=full_payload(alice, client_seq=200))
    assert resp.status_code == 500
    assert sirens_rated_path(bench).read_bytes() == saved
    assert not list(sirens_rated_path(bench).parent.glob("*.tmp"))

    # The failed save did not advance the stale-guard: a retry with the same seq lands.
    payload = full_payload(alice, client_seq=200)
    payload["segments"][0]["comment"] = "retried"
    assert alice.post(f"/api/rate/{SIRENS_ID}/save", json=payload).status_code == 200
    assert read_cells(sirens_rated_path(bench)).loc[0, "comment"] == "retried"


def test_source_file_changed_under_rater_is_refused(alice, bench):
    """If the admin re-segments the recall after the rater opened it, the old-shape save is refused. AI-generated."""
    state = open_item(alice)
    state[0]["matches"] = "0"
    state[0]["conf1"] = 5
    source = bench / "unrated" / "narraters-training-matching" / "sirens" / "matches" / "sub-0001-recall-sirens-matched.csv"
    write_csv(source, [["recall_segment", "recall_text", "story_segments"],
                       ["0", "A completely new first segment here.", ""]])

    resp = save(alice, state, client_seq=1)
    assert resp.status_code == 409
    assert resp.get_json()["error_code"] == "row_mismatch"
    assert not sirens_rated_path(bench).exists()


def test_save_without_further_ratings_flag_keeps_existing_ratings(alice, bench, saved):
    """A payload from an older client (no further_ratings) must not wipe confidence/highlights. AI-generated."""
    payload = full_payload(alice, client_seq=200)
    del payload["further_ratings"]
    assert alice.post(f"/api/rate/{SIRENS_ID}/save", json=payload).status_code == 200

    # Values are carried over from the previous file, cell for cell.
    df = read_cells(sirens_rated_path(bench))
    assert df.loc[0, "confidence_1"] == "5"
    assert df.loc[0, "story_segments"] == "0"
    assert df.loc[1, "factual_error"] == "4-8"
    assert df.loc[0, "first-pass-rated"] == "TRUE"


@pytest.mark.parametrize("comment", [
    "N/A",
    "NA",
    "None",
    "null",
    "nan",
    "-",
    "n/a, unclear",
])
def test_comments_that_look_like_missing_values_survive(alice, bench, comment):
    """Short comments pandas would parse as NaN ("N/A", "None", ...) survive reload + autosave. AI-generated."""
    state = open_item(alice)
    state[0]["comment"] = comment
    state[0]["conf1"] = 3
    save(alice, state, client_seq=1)
    # The page is reopened and autosaves what it loaded.
    save(alice, open_item(alice), client_seq=2)
    assert read_cells(sirens_rated_path(bench)).loc[0, "comment"] == comment


def test_one_based_segment_numbers_are_not_renumbered(alice, bench):
    """The source's recall_segment ids are copied, not replaced by row positions. AI-generated."""
    source = bench / "unrated" / "narraters-training-matching" / "sirens" / "matches" / "sub-0001-recall-sirens-matched.csv"
    write_csv(source, [["recall_segment", "recall_text", "story_segments"],
                       ["1", "So, this story is about a person called Nico,", ""],
                       ["2", "and then the sirens stopped for good.", ""]])
    state = open_item(alice)
    state[0]["conf1"] = 3
    save(alice, state, client_seq=1)
    assert list(read_cells(sirens_rated_path(bench))["recall_segment"]) == ["1", "2"]
