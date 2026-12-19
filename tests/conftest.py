"""Shared fixtures: a throwaway benchmark tree + account dir, logged-in clients,
and a port of the browser's load/save logic from templates/rate.html.
AI-generated.
"""

import csv
import os
import tempfile

# server.py reads the account dir at import time (session secret, manage dir);
# point it at a temp dir before importing so tests never touch ~/.rbench_rating_tool.
os.environ["RBENCH_RATING_TOOL_DATA_DIR"] = tempfile.mkdtemp(prefix="rbench-test-accounts-")

import pandas as pd
import pytest

from rbench_rating_tool import accounts, server

PASSWORD = "pw-for-tests"

# Mirrors BENCH_PILLS in rate.html: (category, is_highlight_pill).
BENCH_PILLS = [
    ("summary", False),
    ("distortion", True),
    ("error", True),
    ("confabulation", True),
    ("inference", True),
    ("opinion", True),
    ("meta", False),
]

UNRATED_HEADER = [
    "recall_segment", "recall_text", "story_segments", "summary", "meta", "comment",
    "confidence", "confidence_1", "first-pass-rated", "second-pass-rated", "model_note",
]

# Training recall (batch "0 - training", visible by default). The texts carry the
# things CSV round-trips get wrong: commas, quotes, unicode, an embedded newline,
# leading/trailing spaces (highlight offsets index into the verbatim text), and a
# blank row (kept for display, never rated). story_segments holds pre-filled
# suggestions; model_note is an extra column that must survive saves untouched.
SIRENS_ROWS = [
    ["0", "So, this story is about a person called Nico,", "", "", "", "", "", "", "", "", "a"],
    ["1", 'and she said "hi there", then — naïvely — left,', "0, 1", "", "", "", "", "", "", "", "b"],
    ["2", "", "", "", "", "", "", "", "", "", "c"],
    ["3", "  and then,\nafter a while, the sirens stopped.  ", "4", "", "", "", "", "", "", "", "d"],
    ["4", "The end, I think.", "5", "", "", "", "", "", "", "", "e"],
]

SIRENS_STORY = [
    ["event", "story_text"],
    ["0", "Nico walks past the water plant."],
    ["1", "He hears the sirens."],
    ["2", "He visits his friend Iris."],
    ["3", "Iris tells him about the plant."],
    ["4", "A stranger enters."],
    ["5", "The sirens stop."],
]

SIRENS_ID = "bench__narraters-training-matching__sirens__sub-0001"
ALICE_ID = "bench__narraters-alice-matching__alice__sub-0002"


def write_csv(path, rows):
    """Write rows (header first) as a CSV. AI-generated."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)


def read_cells(path):
    """Read a CSV as exact strings (no NaN parsing) to compare cells. AI-generated."""
    return pd.read_csv(path, dtype=str, keep_default_na=False)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """Isolated benchmark dir + account dir with two raters and an admin. AI-generated."""
    account_dir = tmp_path / "accounts"
    monkeypatch.setenv("RBENCH_RATING_TOOL_DATA_DIR", str(account_dir))
    bench_dir = tmp_path / "benchmark"
    monkeypatch.setattr(server, "BENCHMARK_DIR", bench_dir)
    monkeypatch.setattr(server, "BENCHMARK_UNRATED_DIR", bench_dir / "unrated")
    monkeypatch.setattr(server, "BENCHMARK_RATED_DIR", bench_dir / "rated")
    monkeypatch.setattr(server, "MANAGE_DIR", account_dir / "manage")
    monkeypatch.setattr(server, "ACTIVITY_DIR", account_dir / "manage" / "activity")
    monkeypatch.setattr(server, "BENCHMARK_TRAINING_KEY_DIR", bench_dir / "training_key")
    # In-memory per-file save sequence must not leak between tests.
    monkeypatch.setattr(server, "_BENCH_SAVE_SEQ", {})
    # The production cookie is HTTPS-only; the test client speaks plain http.
    monkeypatch.setitem(server.app.config, "SESSION_COOKIE_SECURE", False)

    sirens_dir = bench_dir / "unrated" / "narraters-training-matching" / "sirens"
    write_csv(sirens_dir / "story-sirens-segmented.csv", SIRENS_STORY)
    write_csv(sirens_dir / "matches" / "sub-0001-recall-sirens-matched.csv", [UNRATED_HEADER] + SIRENS_ROWS)

    alice_dir = bench_dir / "unrated" / "narraters-alice-matching" / "alice"
    write_csv(alice_dir / "story-alice-segmented.csv", [["event", "story_text"], ["0", "Alice falls."]])
    write_csv(alice_dir / "matches" / "sub-0002-recall-alice-matched.csv",
              [["recall_segment", "recall_text", "story_segments"], ["0", "Alice fell down a hole.", ""]])

    for name in ("alice", "bob", "admin"):
        accounts.add_user(name, PASSWORD)
    return bench_dir


def login(username):
    """A fresh test client logged in as ``username``. AI-generated."""
    client = server.app.test_client()
    resp = client.post("/login", json={"username": username, "password": PASSWORD})
    assert resp.status_code == 200, resp.get_json()
    return client


@pytest.fixture
def alice(bench):
    """Client logged in as rater alice. AI-generated."""
    return login("alice")


def sirens_rated_path(bench_dir, username="alice", pass_no=1):
    """Where a rater's sirens file is written for a pass. AI-generated."""
    suffix = "" if pass_no == 1 else "_second-pass"
    return (bench_dir / "rated" / username / f"{username}-training-matching" / "sirens"
            / "matches" / f"sub-0001-recall-sirens-matched{suffix}.csv")


def browser_state(rate_json):
    """Port of rate.html's `recall` mapping: the per-segment state the UI holds
    after loading /api/rate/<id>. Each entry is a dict a test can "click" on.
    AI-generated."""
    state = []
    for s in rate_json["rated_texts"]:
        text = s.get("text") or ""
        on = []
        highlights = []
        for cat, is_hl in BENCH_PILLS:
            if not (s.get(cat) is True or str(s.get(cat)).lower() == "true"):
                continue
            if not is_hl:
                on.append(cat)
                continue
            located = False
            for r in s.get(cat + "_ranges") or []:
                start, end = r["start"], r["end"]
                if 0 <= start < end <= len(text):
                    highlights.append({"cat": cat, "start": start, "end": end})
                    located = True
            if not located:
                on.append(cat)
        state.append({
            "text": text,
            "matches": str(s.get("matched_event", "")),
            "on": on,
            "comment": str(s.get("comment", "")),
            "conf": s["confidence"] if s.get("confidence") not in (None, "") else None,
            "conf1": s["confidence_1"] if s.get("confidence_1") not in (None, "") else None,
            "highlights": highlights,
        })
    return state


def save_payload(state, client_seq):
    """Port of rate.html's buildSavePayload(): what every autosave POSTs. AI-generated."""
    segments = []
    for i, r in enumerate(state):
        seg = {
            "index": i,
            "matched_event": r["matches"],
            "comment": r["comment"],
            "confidence": r["conf"],
            "confidence_1": r["conf1"],
            "first-pass-rated": r["conf1"] is not None,
            "second-pass-rated": r["conf"] is not None,
        }
        for cat, is_hl in BENCH_PILLS:
            if is_hl:
                ranges = [{"start": h["start"], "end": h["end"]} for h in r["highlights"] if h["cat"] == cat]
                seg[cat] = bool(ranges) or cat in r["on"]
                seg[cat + "_ranges"] = ranges
            else:
                seg[cat] = cat in r["on"]
        segments.append(seg)
    return {"further_ratings": True, "client_seq": client_seq, "segments": segments}


def open_item(client, item_id=SIRENS_ID):
    """Load an item like the rate page does and return the browser state. AI-generated."""
    resp = client.get(f"/api/rate/{item_id}")
    assert resp.status_code == 200, resp.get_json()
    return browser_state(resp.get_json())


def save(client, state, client_seq, item_id=SIRENS_ID):
    """POST the browser state as an autosave. AI-generated."""
    return client.post(f"/api/rate/{item_id}/save", json=save_payload(state, client_seq))
