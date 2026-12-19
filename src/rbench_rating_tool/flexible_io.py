"""Flexible reading of benchmark CSV/TSV/XLSX files.

Normalizes story-event and matched-recall column layouts, including cases where
recall text and event ratings appear in swapped columns. Adapted from narRaters'
helpers/flexible_io.py (unused loaders removed). Partly AI-generated.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Sequence

import pandas as pd

_EVENT_COL_NAMES = (
    "event",
    "event_number",
    "event_num",
    "event_id",
    "event_no",
    "event #",
    "number",
    "num",
    "idx",
    "index",
    "#",
)
_TEXT_COL_NAMES = (
    "story_texts",
    "story_text",
    "text",
    "segment",
    "content",
    "story",
    "event_text",
    "sentence",
    "clause",
)
_RECALL_TEXT_COL_NAMES = (
    "recall_in_temporal_order",
    "recall_text",
    "recall",
    "text",
    "parsed",
    "temporal_order",
    "segment",
)
_RATING_COL_NAMES = (
    "recalled_events",
    # The matched-events column in some exports / the alternative CSV convention is
    # named after the *story* side, e.g. ``story_segments`` in a recall-matched.csv.
    "story_segments",
    "story-segments",
    "matched_story_segments",
    "story_events",
    "matched",
    "matches",
    "events",
    "event",
    "rating",
    "matched_events",
    "event_match",
    "event_matches",
    "matched_event",
)

# Columns that must NEVER be mistaken for the matched-events column even though they
# look numeric / empty: the recall-segment INDEX (0,1,2…), the per-segment further
# ratings, and the free-text comment.
_NON_RATING_COL_NAMES = frozenset({
    "recall_segment", "recall segment", "recall_segment_number", "segment_number",
    "segment_num", "segment_index", "seg", "seg_num", "index", "idx", "#", "row", "n", "no",
    "comment", "comments", "note", "notes",
    "summary", "error", "confabulation", "inference", "opinion", "distortion", "meta",
})


def _norm_name(name: object) -> str:
    return re.sub(r"\s+", " ", str(name).strip().lower())


def _column_map(df: pd.DataFrame) -> dict[str, str]:
    return {_norm_name(c): c for c in df.columns}


def read_tabular(path: Path | str) -> pd.DataFrame:
    """Read a tabular file into a DataFrame of verbatim strings ('' for empty cells).

    No NaN parsing: a rater's comment "N/A" or "None" must stay text, and
    integers must not turn into floats ("5" -> "5.0") on a save round trip.
    Partly AI-generated.
    """
    p = Path(path)
    ext = p.suffix.lower()
    verbatim = {"dtype": str, "keep_default_na": False}
    if ext == ".csv":
        return pd.read_csv(p, **verbatim)
    if ext == ".tsv":
        return pd.read_csv(p, sep="\t", **verbatim)
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(p, **verbatim)
    if ext == ".txt":
        # Tab-delimited or comma-delimited text tables.
        try:
            return pd.read_csv(p, sep="\t", **verbatim)
        except Exception:
            return pd.read_csv(p, **verbatim)
    raise ValueError(f"Unsupported tabular extension: {ext}")


def _pick_named_column(cols: dict[str, str], candidates: Sequence[str]) -> Optional[str]:
    for name in candidates:
        if name in cols:
            return cols[name]
    return None


def _non_empty(series: pd.Series) -> pd.Series:
    """Drop missing and blank cells (read_tabular reads empty cells as '')."""
    series = series.dropna()
    return series[series.astype(str).str.strip() != ""]


def _series_looks_like_event_numbers(series: pd.Series) -> bool:
    sample = _non_empty(series).head(30)
    if sample.empty:
        return False
    ok = 0
    for val in sample:
        try:
            float(val)
            ok += 1
        except (TypeError, ValueError):
            pass
    return ok / len(sample) >= 0.7


def _series_looks_like_recall_text(series: pd.Series) -> bool:
    sample = _non_empty(series).astype(str).head(30)
    if sample.empty:
        return False
    return sample.str.len().mean() >= 18


def _series_looks_like_event_ratings(series: pd.Series) -> bool:
    sample = _non_empty(series).astype(str).head(30)
    if sample.empty:
        return True
    if sample.str.len().mean() > 24:
        return False
    return sample.str.match(r"^[\d,\s\-]*$").mean() >= 0.5


def detect_story_events_columns(df: pd.DataFrame) -> Optional[tuple[str, str]]:
    if df is None or df.empty:
        return None
    cols = _column_map(df)
    event_col = _pick_named_column(cols, _EVENT_COL_NAMES)
    text_col = _pick_named_column(cols, _TEXT_COL_NAMES)

    numeric_cols = [c for c in df.columns if _series_looks_like_event_numbers(df[c])]
    texty_cols = [c for c in df.columns if _series_looks_like_recall_text(df[c])]

    if not event_col and numeric_cols:
        event_col = numeric_cols[0]
    if not text_col:
        for c in texty_cols:
            if c != event_col:
                text_col = c
                break
    if not text_col and len(df.columns) >= 2:
        c0, c1 = df.columns[0], df.columns[1]
        if event_col == c0:
            text_col = c1
        elif event_col == c1:
            text_col = c0
        elif _series_looks_like_event_numbers(df[c0]):
            event_col, text_col = c0, c1
        else:
            event_col, text_col = c0, c1
    if event_col and text_col:
        return event_col, text_col
    return None


def normalize_story_events_df(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy with canonical columns ``event`` and ``story_texts``."""
    detected = detect_story_events_columns(df)
    if not detected:
        raise ValueError("Could not detect story event columns (event number + text)")
    event_col, text_col = detected
    out = pd.DataFrame(
        {
            "event": df[event_col],
            "story_texts": df[text_col].fillna("").astype(str),
        }
    )
    cleaned = []
    for _, row in out.iterrows():
        ev = row["event"]
        if pd.isna(ev) or str(ev).strip() == "":
            continue
        try:
            evn = int(float(ev))
        except (TypeError, ValueError):
            continue
        cleaned.append({"event": evn, "story_texts": str(row["story_texts"]).strip()})
    return pd.DataFrame(cleaned)


def detect_parsed_recall_columns(df: pd.DataFrame) -> Optional[tuple[str, str]]:
    """Return (rating_col, recall_text_col)."""
    if df is None or df.empty:
        return None
    cols = _column_map(df)
    rating_col = _pick_named_column(cols, _RATING_COL_NAMES)
    recall_col = _pick_named_column(cols, _RECALL_TEXT_COL_NAMES)

    if len(df.columns) == 1:
        only = df.columns[0]
        if _series_looks_like_recall_text(df[only]):
            return only, only  # same column used as placeholder; ratings filled empty below
        return None

    if len(df.columns) >= 2:
        c0, c1 = df.columns[0], df.columns[1]
        if not rating_col and not recall_col:
            s0, s1 = df[c0], df[c1]
            if _series_looks_like_recall_text(s0) and _series_looks_like_event_ratings(s1):
                return c1, c0
            if _series_looks_like_recall_text(s1) and _series_looks_like_event_ratings(s0):
                return c0, c1
            if _series_looks_like_recall_text(s1):
                recall_col = c1
                rating_col = c0
            elif _series_looks_like_recall_text(s0):
                recall_col = c0
                rating_col = c1
        elif rating_col and not recall_col:
            for c in df.columns:
                if c != rating_col and _series_looks_like_recall_text(df[c]):
                    recall_col = c
                    break
        elif recall_col and not rating_col:
            for c in df.columns:
                if (c != recall_col and _norm_name(c) not in _NON_RATING_COL_NAMES
                        and _series_looks_like_event_ratings(df[c])):
                    rating_col = c
                    break

    if recall_col:
        if not rating_col:
            # Only adopt a column that genuinely looks like matched events and isn't a
            # segment index / further-rating / comment column. Otherwise treat the file
            # as "no matches yet" (ratings left empty), rather than loading the recall
            # segment number as the matched event.
            rating_col = next(
                (c for c in df.columns
                 if c != recall_col and _norm_name(c) not in _NON_RATING_COL_NAMES
                 and _series_looks_like_event_ratings(df[c])),
                None,
            )
        if rating_col:
            return rating_col, recall_col
        return recall_col, recall_col  # recall text only; matched-events filled empty
    return None


def normalize_parsed_recall_df(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy with ``recalled_events`` then ``recall_in_temporal_order``."""
    detected = detect_parsed_recall_columns(df)
    if not detected:
        raise ValueError(
            "Could not detect parsed recall columns (recall text + optional event ratings)"
        )
    rating_col, recall_col = detected
    if rating_col == recall_col:
        ratings = pd.Series([''] * len(df), dtype=str)
    else:
        ratings = df[rating_col].fillna("").astype(str).replace("nan", "")
    out = pd.DataFrame(
        {
            "recalled_events": ratings,
            "recall_in_temporal_order": df[recall_col].fillna("").astype(str),
        }
    )
    return order_recall_rating_columns(out)


def order_recall_rating_columns(df: pd.DataFrame) -> pd.DataFrame:
    cols = list(df.columns)
    if "recalled_events" in cols and "recall_in_temporal_order" in cols:
        return df[["recalled_events", "recall_in_temporal_order"]]
    return df


def read_parsed_recall_file(path: Path | str) -> pd.DataFrame:
    df = read_tabular(path)
    return normalize_parsed_recall_df(df)
