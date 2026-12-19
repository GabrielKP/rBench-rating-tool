"""Second pass seeds from the first without touching it; timestamps and progress are right.
AI-generated.
"""

from types import SimpleNamespace

from conftest import (
    SIRENS_ID,
    login,
    open_item,
    read_cells,
    save,
    sirens_rated_path,
    write_csv,
)

from rbench_rating_tool import accounts, server


def finish_first_pass(client, client_seq=1):
    """Rate every non-blank sirens segment in the first pass. AI-generated."""
    state = open_item(client)
    state[0]["matches"] = "0"
    state[0]["on"] = ["summary"]
    state[1]["matches"] = "1, 2"
    state[1]["highlights"] = [{"cat": "error", "start": 4, "end": 8}]
    state[1]["comment"] = "first-pass note"
    for i, conf in ((0, 5), (1, 3), (3, 4), (4, 2)):
        state[i]["conf1"] = conf
    assert save(client, state, client_seq=client_seq).status_code == 200
    return state


def test_second_pass_starts_from_first_pass_and_leaves_it_untouched(alice, bench):
    """Pass 2 opens pre-filled with pass-1 work; saving it writes a separate file. AI-generated."""
    finish_first_pass(alice)
    first_bytes = sirens_rated_path(bench, pass_no=1).read_bytes()
    accounts.set_benchmark_pass("alice", 2)

    state = open_item(alice)
    assert [r["matches"] for r in state] == ["0", "1,2", "", "4", "5"]
    assert state[1]["highlights"] == [{"cat": "error", "start": 4, "end": 8}]
    assert state[1]["comment"] == "first-pass note"

    # Second pass: change a match, add an opinion span, rate confidence.
    state[0]["matches"] = "0, 3"
    state[3]["highlights"] = [{"cat": "opinion", "start": 2, "end": 11}]
    for i in (0, 1, 3, 4):
        state[i]["conf"] = 4
    assert save(alice, state, client_seq=2).status_code == 200

    assert sirens_rated_path(bench, pass_no=1).read_bytes() == first_bytes
    second = read_cells(sirens_rated_path(bench, pass_no=2))
    assert second.loc[0, "story_segments"] == "0, 3"
    assert second.loc[3, "opinion"] == "2-11"
    assert list(second["confidence_1"]) == ["5", "3", "", "4", "2"]
    assert list(second["confidence"]) == ["4", "4", "", "4", "4"]
    assert list(second["second-pass-rated"]) == ["TRUE", "TRUE", "", "TRUE", "TRUE"]

    # Switching back shows the untouched first pass, not the second-pass edits.
    accounts.set_benchmark_pass("alice", 1)
    assert open_item(alice)[0]["matches"] == "0"


def test_confidence_timestamps_track_when_each_value_was_set(alice, bench, monkeypatch):
    """Unchanged confidence keeps its time, a changed one is re-stamped, a cleared one blanked. AI-generated."""
    clock = SimpleNamespace(time=lambda: 1_000)
    monkeypatch.setattr(server, "_time", clock)
    state = open_item(alice)
    state[0]["conf1"] = 5
    state[1]["conf1"] = 3
    state[3]["conf1"] = 4
    save(alice, state, client_seq=1)

    clock.time = lambda: 2_000
    state = open_item(alice)
    state[1]["conf1"] = 1     # changed
    state[3]["conf1"] = None  # cleared
    state[4]["conf1"] = 2     # newly set
    save(alice, state, client_seq=2)

    df = read_cells(sirens_rated_path(bench))
    assert list(df["confidence_1_ts"]) == ["1000", "2000", "", "", "2000"]

    # Entering pass 2 carries the first-pass timestamps over unchanged.
    clock.time = lambda: 3_000
    accounts.set_benchmark_pass("alice", 2)
    state = open_item(alice)
    state[0]["conf"] = 4
    save(alice, state, client_seq=3)
    second = read_cells(sirens_rated_path(bench, pass_no=2))
    assert list(second["confidence_1_ts"]) == ["1000", "2000", "", "", "2000"]
    assert list(second["confidence_ts"]) == ["3000", "", "", "", ""]


def test_progress_counts_only_non_blank_segments(alice, bench):
    """The overview marks a pass complete when every non-blank segment is rated. AI-generated."""
    def first_pass_status():
        files = alice.get("/api/benchmark/files").get_json()["files"]
        return next(f["first_pass"] for f in files if f["id"] == SIRENS_ID)

    assert first_pass_status() == "none"
    state = open_item(alice)
    state[0]["conf1"] = 5
    save(alice, state, client_seq=1)
    assert first_pass_status() == "partial"

    finish_first_pass(alice, client_seq=2)  # rates all but the blank row 2
    assert first_pass_status() == "complete"


def test_training_check_grades_against_answer_key(bench):
    """The admin's training check marks matching segments correct and differing ones incorrect. AI-generated."""
    alice = login("alice")
    finish_first_pass(alice)
    key = bench / "training_key" / "sub-0001-recall-sirens-matched.csv"
    rated = read_cells(sirens_rated_path(bench))
    rated.loc[1, "story_segments"] = "1"       # key disagrees on segment 1 (single match)
    rated.loc[4, "summary"] = "TRUE"           # key disagrees on segment 4's tags
    key.parent.mkdir(parents=True)
    rated.to_csv(key, index=False)

    item = server._benchmark_item_for_id(SIRENS_ID)
    key_segments = server._benchmark_read_segments(key)
    result = server._check_user_item("alice", item, key_segments)
    statuses = {row["index"]: row["status"] for row in result["segments"]}
    assert statuses == {0: "correct", 1: "incorrect", 3: "correct", 4: "incorrect"}

    # Bob has not started: nothing is graded for him.
    assert server._check_user_item("bob", item, key_segments)["started"] is False


def test_training_check_refuses_to_compare_resegmented_recall(bench):
    """If the key's segments no longer line up with the rater's, no grades are given. AI-generated."""
    alice = login("alice")
    finish_first_pass(alice)
    key = bench / "training_key" / "sub-0001-recall-sirens-matched.csv"
    write_csv(key, [["recall_segment", "recall_text", "story_segments", "first-pass-rated"],
                    ["0", "A differently segmented first part,", "0", "TRUE"]])

    item = server._benchmark_item_for_id(SIRENS_ID)
    result = server._check_user_item("alice", item, server._benchmark_read_segments(key))
    assert result.get("mismatch") is True
    assert result["segments"] == []
