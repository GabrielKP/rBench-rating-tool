"""A rater can only read and write their own file, for their own pass and released batches.
AI-generated.
"""

import pytest
from conftest import (
    ALICE_ID,
    SIRENS_ID,
    login,
    open_item,
    read_cells,
    save,
    save_payload,
    sirens_rated_path,
)

from rbench_rating_tool import accounts, server


def test_payload_cannot_redirect_write_to_another_rater_or_pass(alice, bench):
    """Username / pass / path fields smuggled into the payload are ignored. AI-generated."""
    payload = save_payload(open_item(alice), client_seq=1)
    payload.update(username="bob", benchmark_pass=2, pass_no=2, rated_path="/tmp/evil.csv")
    for seg in payload["segments"]:
        seg["confidence_1"] = 4
    assert alice.post(f"/api/rate/{SIRENS_ID}/save", json=payload).status_code == 200

    rated_files = sorted(p.relative_to(bench / "rated").as_posix()
                         for p in (bench / "rated").rglob("*-matched*"))
    assert rated_files == ["alice/alice-training-matching/sirens/matches/sub-0001-recall-sirens-matched.csv"]


def test_first_pass_rater_cannot_write_second_pass_file(alice, bench):
    """Only the admin decides the pass; a pass-1 rater sending pass-2 data still writes pass 1. AI-generated."""
    state = open_item(alice)
    state[0]["conf"] = 5  # second-pass confidence
    state[0]["conf1"] = 2
    save(alice, state, client_seq=1)
    assert not sirens_rated_path(bench, pass_no=2).exists()
    assert sirens_rated_path(bench, pass_no=1).exists()


@pytest.mark.parametrize("item_id", [
    "bench__..__..__sub-0001",
    "bench__narraters-training-matching__sirens__..%2F..%2Fetc",
    "bench__narraters-training-matching__sirens__sub-9999",
    "../../../etc/passwd",
])
def test_unknown_or_traversal_item_ids_write_nothing(alice, bench, item_id):
    """Item ids must resolve to a scanned file; anything else is refused. AI-generated."""
    payload = save_payload(open_item(alice), client_seq=1)
    resp = alice.post(f"/api/rate/{item_id}/save", json=payload)
    assert resp.status_code in (404, 409)
    assert not (bench / "rated").exists() or not any((bench / "rated").rglob("*.csv"))


def test_hidden_batch_cannot_be_read_or_saved(alice, bench):
    """Items in batches the admin has not released are blocked server-side. AI-generated."""
    assert alice.get(f"/api/rate/{ALICE_ID}").status_code == 403
    payload = {"further_ratings": True, "client_seq": 1,
               "segments": [{"index": 0, "matched_event": "0", "confidence_1": 3}]}
    assert alice.post(f"/api/rate/{ALICE_ID}/save", json=payload).status_code == 403
    assert not (bench / "rated" / "alice").exists()
    ids = [f["id"] for f in alice.get("/api/benchmark/files").get_json()["files"]]
    assert ids == [SIRENS_ID]


def test_batch_released_by_admin_becomes_saveable(alice, bench):
    """After the admin shows the batch, the same save goes through. AI-generated."""
    admin = login("admin")
    resp = admin.post("/api/admin/users/alice/batches",
                      json={"batch": "1 - short & medium reading", "visible": True})
    assert resp.status_code == 200
    state = open_item(alice, ALICE_ID)
    state[0]["matches"] = "0"
    state[0]["conf1"] = 4
    assert save(alice, state, client_seq=1, item_id=ALICE_ID).status_code == 200


def test_logged_out_or_deleted_rater_cannot_save(alice, bench):
    """Saves need a live session for an existing account. AI-generated."""
    payload = save_payload(open_item(alice), client_seq=1)
    anonymous = server.app.test_client()
    assert anonymous.post(f"/api/rate/{SIRENS_ID}/save", json=payload).status_code == 401

    accounts.remove_user("alice")
    assert alice.post(f"/api/rate/{SIRENS_ID}/save", json=payload).status_code == 401
    assert not sirens_rated_path(bench).exists()


@pytest.mark.parametrize("method, url, body", [
    ("post", "/api/admin/users/alice/pass", {"pass": 2}),
    ("post", "/api/admin/users/alice/batches", {"batch": "1 - short & medium reading", "visible": True}),
    ("post", "/api/admin/users", {"username": "mallory", "password": "x"}),
    ("delete", "/api/admin/users/bob", None),
    ("post", "/api/admin/users/bob/password", {"password": "x"}),
])
def test_rater_cannot_use_admin_api(alice, bench, method, url, body):
    """A rater cannot promote themselves, release batches or touch accounts. AI-generated."""
    resp = getattr(alice, method)(url, json=body)
    assert resp.status_code == 403
    assert accounts.get_benchmark_pass("alice") == 1
    assert accounts.get_batch_visibility("alice") == {}
    assert sorted(accounts.load_users()) == ["admin", "alice", "bob"]


@pytest.mark.parametrize("username", ["../alice", "a/b", "alice/..", "x y", "", ".."])
def test_admin_cannot_create_path_unsafe_usernames(bench, username):
    """Usernames become directory names under rated/, so separators are rejected. AI-generated."""
    admin = login("admin")
    resp = admin.post("/api/admin/users", json={"username": username, "password": "pw"})
    assert resp.status_code == 400
    assert username not in accounts.load_users()


def test_legacy_unsafe_account_cannot_save(bench):
    """An old account whose name is not filesystem-safe is blocked before writing. AI-generated."""
    users = accounts.load_users()
    users["eve.old"] = users["alice"]
    accounts.save_users(users)
    eve = login("eve.old")
    payload = {"further_ratings": True, "client_seq": 1, "segments": [{"index": i} for i in range(5)]}
    resp = eve.post(f"/api/rate/{SIRENS_ID}/save", json=payload)
    assert resp.status_code == 409
    assert resp.get_json()["error_code"] == "bad_username"
    assert not (bench / "rated").exists()


def test_rated_file_content_is_not_readable_cross_user(bench):
    """Bob opening the same item sees the unrated source, not Alice's ratings. AI-generated."""
    alice = login("alice")
    state = open_item(alice)
    state[0]["comment"] = "alice's private note"
    state[0]["conf1"] = 2
    save(alice, state, client_seq=1)

    bob = login("bob")
    assert open_item(bob)[0]["comment"] == ""
    assert read_cells(sirens_rated_path(bench, "alice")).loc[0, "comment"] == "alice's private note"
