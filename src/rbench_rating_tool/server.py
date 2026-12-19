"""Flask app for rating benchmark recall files (overview, two-pass rater view, admin).

Raters pick a recall file under ``benchmark/unrated/`` and rate it; results are
written under ``benchmark/rated/<username>/``. Adapted from the narRaters web
interface (server/web-interface.py), keeping only its benchmark mode.
Partly AI-generated.
"""

import json
import os
import re
import secrets
import shutil
import threading
import time as _time
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

import pandas as pd
from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_user,
    logout_user,
)

from rbench_rating_tool import __version__
from rbench_rating_tool.accounts import (
    account_data_dir,
    add_user,
    get_batch_visibility,
    get_benchmark_pass,
    is_safe_username,
    load_users,
    remove_user,
    sanitize_username,
    set_batch_visible,
    set_benchmark_pass,
    set_password,
    verify_user,
)
from rbench_rating_tool.flexible_io import (
    _NON_RATING_COL_NAMES,
    _norm_name,
    detect_parsed_recall_columns,
    normalize_story_events_df,
    read_parsed_recall_file,
    read_tabular,
)

PACKAGE_DIR = Path(__file__).resolve().parent

app = Flask(__name__)


def _load_or_create_session_secret() -> bytes:
    """Persist the Flask session secret so users aren't logged out on every restart.

    Stored as a 0600 file in the account data dir. If the directory isn't writable
    (rare — readonly $HOME), fall back to a process-lifetime random key.
    """
    secret_dir = account_data_dir()
    secret_path = secret_dir / "session_secret"
    try:
        if secret_path.exists():
            data = secret_path.read_bytes().strip()
            if len(data) >= 32:
                return data
        secret_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        token = secrets.token_hex(32).encode("ascii")
        secret_path.write_bytes(token)
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
        return token
    except OSError:
        return secrets.token_hex(32).encode("ascii")


app.secret_key = _load_or_create_session_secret()

# HTTPS-only session cookie: hosted instances run behind a TLS proxy.
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
)


# --- App-level authentication (Flask-Login) ---------------------------------
#
# Password login is always required. Accounts live in users.json (see
# accounts.py); manage them with `rbench users add/passwd/remove/list` or the
# /admin page.
login_manager = LoginManager(app)
login_manager.login_view = "login_page"


class User(UserMixin):
    """A logged-in account. ``id`` is the username (the key in users.json)."""

    def __init__(self, username):
        self.id = username


@login_manager.user_loader
def _load_user(user_id):
    # Restore the session only if the account still exists (handles deletions).
    if user_id and user_id in load_users():
        return User(user_id)
    return None


def _safe_next(target):
    """Return ``target`` only if it is a safe local path (blocks open redirects)."""
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return None


# Endpoints reachable without logging in (the login page and static assets).
_AUTH_EXEMPT_ENDPOINTS = {"login_page", "static", "favicon"}


@app.before_request
def _require_login():
    """Blanket auth gate: every request must be logged in except the exempt endpoints."""
    if current_user.is_authenticated:
        return None
    if request.endpoint in _AUTH_EXEMPT_ENDPOINTS:
        return None
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Authentication required"}), 401
    from urllib.parse import quote
    return redirect("/login?next=" + quote(request.full_path))


@app.context_processor
def inject_template_globals():
    """Values every template may use."""
    return {
        'logged_in_username': session.get('username', ''),
        'version': __version__,
    }


@app.route('/login', methods=['GET', 'POST'])
def login_page():
    """Password login."""
    if current_user.is_authenticated:
        return redirect(_safe_next(request.args.get('next')) or '/')

    error = None
    if request.method == 'POST':
        data = request.get_json(silent=True) or request.form
        username = (data.get('username') or '').strip()
        password = data.get('password') or ''
        nxt = _safe_next(data.get('next') or request.args.get('next'))
        if username and verify_user(username, password):
            login_user(User(username))
            session['username'] = username
            try:
                log_user_login(username)
            except Exception as e:
                print(f"login: log_user_login failed (non-fatal): {e}")
            target = nxt or '/'
            if request.is_json:
                return jsonify({'success': True, 'redirect': target})
            return redirect(target)
        error = 'Invalid username or password.'
        if request.is_json:
            return jsonify({'success': False, 'error': error}), 401

    return render_template(
        'login.html', error=error, next=_safe_next(request.args.get('next')) or ''
    )


@app.route('/api/logout', methods=['POST'])
def api_logout():
    """Log out: end the Flask-Login session and clear the rater state."""
    logout_user()
    session.clear()
    return jsonify({'success': True, 'message': 'Logged out'})


@app.route('/favicon.ico')
def favicon():
    """Favicon at the root path browsers request automatically."""
    return send_from_directory(PACKAGE_DIR / 'static' / 'favicon', 'favicon.ico')


# --- Admin account -----------------------------------------------------------
#
# The account named "admin" gets the admin panel (/admin) instead of the rating
# overview.
ADMIN_USERNAME = 'admin'


def _is_admin():
    """True when the current request comes from the admin account."""
    return current_user.is_authenticated and current_user.get_id() == ADMIN_USERNAME


def admin_required(f):
    """Server-side admin gate for /api/admin/* (UI hiding alone is not enough)."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not _is_admin():
            return jsonify({'success': False, 'error': 'Admin access required'}), 403
        return f(*args, **kwargs)
    return wrapper


# --- Login / edit records and activity heartbeats ----------------------------
MANAGE_DIR = account_data_dir() / "manage"


# Per-user window-activity heartbeats for the admin activity panel: append-only
# JSONL, one file per user (activity/<username>.jsonl, lines {"t": unix, "p": page}).
# Written by /api/activity/ping, aggregated by /api/admin/activity.
ACTIVITY_DIR = MANAGE_DIR / "activity"
ACTIVITY_HEARTBEAT_SECONDS = 60
# Pings further apart than this belong to different sessions (2.5x heartbeat).
ACTIVITY_GAP_SECONDS = 150
_ACTIVITY_LOCK = threading.Lock()
# Last appended ping time per user (in-memory, resets on restart). Bounds the
# append rate when visibilitychange fires in bursts (tab flipping).
_ACTIVITY_LAST = {}


def _summarize_activity(timestamps):
    """Sessionize a sorted list of heartbeat unix timestamps.

    Returns ``(total_seconds, session_count, per_day)`` where ``per_day`` maps
    ISO local dates to seconds. Adjacent pings <= ACTIVITY_GAP_SECONDS apart
    extend a session and credit their delta to the earlier ping's day; every
    session's final ping adds one heartbeat interval (so a lone ping counts as
    one heartbeat, not zero)."""
    total = 0
    sessions = 0
    per_day = {}

    def credit(t, seconds):
        nonlocal total
        day = datetime.fromtimestamp(t).date().isoformat()
        per_day[day] = per_day.get(day, 0) + seconds
        total += seconds

    prev = None
    for t in timestamps:
        if prev is None or t - prev > ACTIVITY_GAP_SECONDS:
            if prev is not None:
                credit(prev, ACTIVITY_HEARTBEAT_SECONDS)
            sessions += 1
        else:
            credit(prev, t - prev)
        prev = t
    if prev is not None:
        credit(prev, ACTIVITY_HEARTBEAT_SECONDS)
    return total, sessions, per_day


def get_user_records():
    """Load user records from the per-user manage folder."""
    records_file = MANAGE_DIR / "user_records.json"
    if records_file.exists():
        try:
            with open(records_file, "r") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_user_records(records):
    """Save user records to the per-user manage folder (owner-only permissions)."""
    try:
        MANAGE_DIR.mkdir(parents=True, exist_ok=True)
        records_file = MANAGE_DIR / "user_records.json"
        with open(records_file, "w") as f:
            json.dump(records, f, indent=2)
        try:
            os.chmod(records_file, 0o600)
        except OSError:
            pass
    except Exception as e:
        print(f"Error saving user records: {e}")


def log_user_login(username):
    """Log a user login event to manage folder."""
    records = get_user_records()
    if username not in records:
        records[username] = {
            'username': username,
            'password_hash': '',
            'created_at': datetime.now().isoformat(),
            'logins': [],
            'edits': []
        }
    records[username]['logins'].append({
        'timestamp': datetime.now().isoformat()
    })
    save_user_records(records)


def log_user_edit(username, edit_type, subject_id, filename):
    """Log a user edit event to manage folder."""
    records = get_user_records()
    if username not in records:
        records[username] = {
            'username': username,
            'password_hash': '',
            'created_at': datetime.now().isoformat(),
            'logins': [],
            'edits': []
        }
    records[username]['edits'].append({
        'timestamp': datetime.now().isoformat(),
        'type': edit_type,
        'subject': subject_id,
        'file': filename
    })
    save_user_records(records)


# --- Benchmark data -----------------------------------------------------------
# Recall files to rate live under benchmark/unrated/; each rater's results go to
# benchmark/rated/<username>/. RBENCH_RATING_TOOL_BENCHMARK_DIR (set by
# `rbench serve --benchmark-dir` or the systemd unit) moves that tree; default is
# ./benchmark in the directory the server is started from.
BENCHMARK_DIR = Path(
    os.environ.get('RBENCH_RATING_TOOL_BENCHMARK_DIR') or (Path.cwd() / 'benchmark')
).expanduser().resolve()
BENCHMARK_UNRATED_DIR = BENCHMARK_DIR / 'unrated'
BENCHMARK_RATED_DIR = BENCHMARK_DIR / 'rated'

# Answer keys for the training recalls (see /admin/check): rated-schema CSVs
# whose filenames match unrated benchmark items (sub-X-recall-Y-matched.csv).
# A training_key/ folder inside the benchmark dir overrides the copy bundled
# with the package.
BENCHMARK_TRAINING_KEY_BUNDLED_DIR = PACKAGE_DIR / 'training_key'
BENCHMARK_TRAINING_KEY_LOCAL_DIR = BENCHMARK_DIR / 'training_key'
BENCHMARK_TRAINING_KEY_BUNDLED = not BENCHMARK_TRAINING_KEY_LOCAL_DIR.is_dir()
BENCHMARK_TRAINING_KEY_DIR = (BENCHMARK_TRAINING_KEY_BUNDLED_DIR if BENCHMARK_TRAINING_KEY_BUNDLED
                              else BENCHMARK_TRAINING_KEY_LOCAL_DIR)


# Per-segment "further ratings" columns, in display/export order. Must match the
# BENCH_PILLS categories in templates/rate.html.
FURTHER_RATING_COLS = ('summary', 'error', 'confabulation', 'opinion', 'distortion', 'inference', 'meta')

# Benchmark CSV column names. The unrated benchmark files carry a richer schema
# than the canonical two-column rated files: confidence (per pass) + (when the
# rater has started) two per-segment progress flags. The frontend rating key
# `error` is stored under the file column `factual_error`; every other key maps
# to itself. Both passes rate confidence: the first pass writes `confidence_1`,
# the second pass writes `confidence`; the `comment` column is shared.
BENCH_CONFIDENCE_COL = 'confidence'
BENCH_CONFIDENCE1_COL = 'confidence_1'
# Unix timestamp (seconds) of when each pass's confidence was assigned. Stamped
# server-side on save: refreshed when the confidence value is newly set or
# changed, preserved while it stays the same, cleared with the value.
BENCH_CONFIDENCE_TS_COL = 'confidence_ts'
BENCH_CONFIDENCE1_TS_COL = 'confidence_1_ts'
BENCH_FIRST_PASS_COL = 'first-pass-rated'
BENCH_SECOND_PASS_COL = 'second-pass-rated'
_BENCH_RATING_FILE_COL = {'error': 'factual_error'}

# Rater-input columns beyond the rating categories, in saved-column order.
BENCH_EXTRA_COLS = ('comment',
                    BENCH_CONFIDENCE_COL, BENCH_CONFIDENCE_TS_COL,
                    BENCH_CONFIDENCE1_COL, BENCH_CONFIDENCE1_TS_COL,
                    BENCH_FIRST_PASS_COL, BENCH_SECOND_PASS_COL)

# Last-accepted client save sequence per rated file path (in-memory; resets on
# server restart). Used to drop stale out-of-order benchmark saves (#6).
_BENCH_SAVE_SEQ = {}

# Per-rated-path lock so the staleness check -> read seed -> build df -> atomic
# write -> _BENCH_SAVE_SEQ update sequence runs atomically. Without it, two
# concurrent saves for the same file (debounced autosave racing the
# beforeunload beacon, or two tabs) can both pass the staleness check before
# either updates _BENCH_SAVE_SEQ, and the one that os.replace()s last wins
# regardless of which carried the newer client_seq (lost update). Matters under
# `rbench serve`, where Waitress serves requests on multiple threads.
_BENCH_SAVE_LOCKS = {}
_BENCH_SAVE_LOCKS_GUARD = threading.Lock()


def _bench_save_lock(seq_key):
    """Return the (process-wide) lock for a rated path, creating it on first use."""
    with _BENCH_SAVE_LOCKS_GUARD:
        lock = _BENCH_SAVE_LOCKS.get(seq_key)
        if lock is None:
            lock = threading.Lock()
            _BENCH_SAVE_LOCKS[seq_key] = lock
        return lock


def _bench_file_col(key):
    """Map a frontend rating key to its benchmark-CSV column name."""
    return _BENCH_RATING_FILE_COL.get(key, key)


# Benchmark-only highlight cells encode spans as integer offset ranges into the
# segment's recall_text, e.g. '12-47' or '12-47;50-80' (one range per highlight).
# This is intentionally NOT the shared _parse_rating_cell format above (which the
# non-benchmark span editor uses); the two paths diverge by design.
_BENCH_RANGE_CELL_RE = re.compile(r'^\s*\d+\s*-\s*\d+(\s*;\s*\d+\s*-\s*\d+)*\s*$')


def _parse_benchmark_rating_cell(value):
    """(checked, ranges) where ranges = [{'start','end'}, ...] offsets into
    recall_text. Only the 'a-b;c-d' format is understood."""
    s = str(value or '').strip()
    if not s or s.lower() == 'nan':
        return False, []
    if s.lower() in ('true', '1', 'yes', 'x'):
        return True, []
    if _BENCH_RANGE_CELL_RE.match(s):
        ranges = []
        for pair in s.split(';'):
            a, b = pair.split('-')
            start, end = int(a), int(b)
            if 0 <= start < end:
                ranges.append({'start': start, 'end': end})
        return True, ranges
    # Unrecognized non-empty cell: checked, no locatable span (don't lose it).
    return True, []


def _format_benchmark_rating_cell(checked, ranges):
    """'a-b;c-d' for ranges; 'TRUE' if checked with none; '' if unchecked."""
    if not checked:
        return ''
    pairs = [f"{int(r['start'])}-{int(r['end'])}"
             for r in (ranges or [])
             if r and r.get('start') is not None and r.get('end') is not None]
    return ';'.join(pairs) if pairs else 'TRUE'


def _read_story_events_dataframe(df):
    """Build event list from a story-events DataFrame; accepts story_texts or story_text (case-insensitive)."""
    if df is None or getattr(df, 'empty', True):
        return None
    cols_lower = {str(c).strip().lower(): c for c in df.columns}
    event_col = cols_lower.get('event')
    text_col = cols_lower.get('story_texts') or cols_lower.get('story_text')
    if not event_col or not text_col:
        return None
    events = []
    for _, row in df.iterrows():
        event_num = row.get(event_col, '')
        story_text = row.get(text_col, '')
        if pd.notna(event_num) and pd.notna(story_text):
            try:
                evn = int(event_num)
            except (TypeError, ValueError):
                try:
                    evn = int(float(event_num))
                except (TypeError, ValueError):
                    continue
            events.append({
                'event': evn,
                'text': str(story_text).strip()
            })
    return sorted(events, key=lambda x: x['event']) if events else None


def _capture_tabular_schema(path):
    """Read an existing tabular file's header and classify column roles, so a save can
    write back in the SAME shape (preserving e.g. ``recall_segment, recall_text,
    story_segments, summary…``) instead of collapsing to the canonical two columns.
    Returns {'columns', 'index_col', 'recall_col', 'matches_col'} or None.
    """
    try:
        raw = read_tabular(path)
        cols = [str(c) for c in raw.columns]
        det = detect_parsed_recall_columns(raw)
        recall_col = det[1] if det else None
        matches_col = det[0] if (det and det[0] != det[1]) else None
        index_col = None
        _comment_rating = {"comment", "comments", "note", "notes",
                           "summary", "error", "confabulation", "inference", "opinion",
                           "distortion", "meta"}
        for c in cols:
            if c in (recall_col, matches_col):
                continue
            nm = _norm_name(c)
            if nm in _NON_RATING_COL_NAMES and nm not in _comment_rating:
                index_col = c
                break
        return {'columns': cols, 'index_col': index_col, 'recall_col': recall_col, 'matches_col': matches_col}
    except Exception:
        return None


_BENCH_MATCHED_RE = re.compile(
    r'^(?P<sub>.+?)-recall-(?P<story>.+)-matched\.(?:csv|tsv|xlsx)$', re.IGNORECASE
)


# Benchmark items are grouped into hardcoded batches, released to raters one
# batch at a time (the admin shows/hides batches per rater on /admin; only the
# FIRST batch is visible by default). Batches also define the display order.
#
# Each batch lists matchers; an item belongs to the first batch with a matcher
# it satisfies (all keys of a matcher must match). Matchers are also listed in
# display order: within a batch, items sort by the position of the matcher they
# hit (georgiou before alice below), then by datasource/story/sub_id. Matcher
# keys:
#   'name'       — matches the story folder name OR the datasource name
#   'datasource' — datasource name (`narraters-<datasource>-matching`)
#   'story'      — story folder name
#   'sub_ids'    — list of subject ids; lets one story's subjects be split
#                  across batches, e.g. {'story': 'sirens2', 'sub_ids': [...]}
#                  in an early batch and {'story': 'sirens2'} in a later one.
#   'order'      — optional int overriding the matcher's list position for
#                  sorting (lower first), when list order isn't the sort order.
# Items matching no batch fall into an implicit trailing 'other' batch.
BENCHMARK_BATCHES = [
    {'name': '0 - training',                    'match': [{'name': 'training'}]},
    {'name': '1 - short & medium reading',      'match': [{'name': 'georgiou'}, {'name': 'alice'}]},
    {'name': '2 - long movie',                  'match': [{'name': 'sherlock'}]},
    {'name': '3 - medium listening',            'match': [{'name': 'flashfiction'}, {'name': 'pieman'}]},
    {'name': '4 - long reading & short movies', 'match': [{'name': 'monthiversary'}, {'name': 'memsearch'}]},
    {'name': '5 - long movie 2',                'match': [{'name': 'eternal_sunshine'}]},
    {'name': '6 - long listening',              'match': [{'name': 'emomem'}]},
    {'name': '7 - short listening',             'match': [{'name': 'short_librivox'}]},
    {'name': '8 - medium movie',                'match': [{'name': 'filmfest'}]},
]
BENCHMARK_OTHER_BATCH = 'other'


def _benchmark_matcher_hits(matcher, item):
    """Whether one batch matcher matches one scanned item (all keys must hold)."""
    if 'name' in matcher and matcher['name'] not in (item['story'], item['datasource']):
        return False
    if 'datasource' in matcher and matcher['datasource'] != item['datasource']:
        return False
    if 'story' in matcher and matcher['story'] != item['story']:
        return False
    if 'sub_ids' in matcher and item['sub_id'] not in matcher['sub_ids']:
        return False
    return True


def _benchmark_batch_for(item):
    """Batch name + within-batch rank for ``item``.

    The batch is the first one in BENCHMARK_BATCHES with a matcher ``item``
    satisfies; the rank is that matcher's position in the batch's 'match' list
    (or its explicit 'order' key), so items sort in the order their matchers are
    listed, e.g. [{'name': 'georgiou'}, {'name': 'alice'}] puts georgiou first.
    """
    for batch in BENCHMARK_BATCHES:
        for i, matcher in enumerate(batch['match']):
            if _benchmark_matcher_hits(matcher, item):
                return batch['name'], matcher.get('order', i)
    return BENCHMARK_OTHER_BATCH, 0


def _benchmark_batch_index(batch_name):
    """Position of a batch in the display order ('other' sorts last)."""
    for i, batch in enumerate(BENCHMARK_BATCHES):
        if batch['name'] == batch_name:
            return i
    return len(BENCHMARK_BATCHES)


def _benchmark_batch_names(items=None):
    """Batch names in display order; 'other' appended only when some scanned
    item actually falls into it. Pass ``items`` to reuse an existing scan."""
    names = [b['name'] for b in BENCHMARK_BATCHES]
    if items is None:
        items = _benchmark_scan()
    if any(it['batch'] == BENCHMARK_OTHER_BATCH for it in items):
        names.append(BENCHMARK_OTHER_BATCH)
    return names


def _benchmark_datasource_name(ds_dir_name):
    """`narraters-monthiversary-matching` -> `monthiversary`."""
    name = ds_dir_name
    if name.startswith('narraters-'):
        name = name[len('narraters-'):]
    if name.endswith('-matching'):
        name = name[:-len('-matching')]
    return name or ds_dir_name


def _benchmark_find_segmented(story_dir):
    """Locate the `story-<story>-segmented.*` file in a story folder."""
    for pattern in ('story-*-segmented.*', '*-segmented.*'):
        hits = sorted(p for p in story_dir.glob(pattern) if p.is_file())
        if hits:
            return hits[0]
    return None


def _benchmark_scan():
    """Discover all recall files to rate under benchmark/unrated/.

    Layout: unrated/<ds_dir>/<story>/matches/<sub>-recall-<story>-matched.csv
    Returns a list of item dicts (id, ds_dir, datasource, story, sub_id, batch,
    matched_file, segmented_file, batch_rank), ordered by BENCHMARK_BATCHES,
    then by matcher order within the batch, then by datasource, story, sub_id.
    """
    items = []
    if not BENCHMARK_UNRATED_DIR.is_dir():
        return items
    for ds_dir in sorted(p for p in BENCHMARK_UNRATED_DIR.iterdir() if p.is_dir()):
        datasource = _benchmark_datasource_name(ds_dir.name)
        for story_dir in sorted(p for p in ds_dir.iterdir() if p.is_dir()):
            matches_dir = story_dir / 'matches'
            if not matches_dir.is_dir():
                continue
            segmented = _benchmark_find_segmented(story_dir)
            for mf in sorted(p for p in matches_dir.iterdir() if p.is_file()):
                m = _BENCH_MATCHED_RE.match(mf.name)
                if not m:
                    continue
                sub_id = m.group('sub')
                story = story_dir.name
                item = {
                    'id': f"bench__{ds_dir.name}__{story}__{sub_id}",
                    'ds_dir': ds_dir.name,
                    'datasource': datasource,
                    'story': story,
                    'sub_id': sub_id,
                    'matched_file': mf,
                    'segmented_file': segmented,
                }
                item['batch'], item['batch_rank'] = _benchmark_batch_for(item)
                items.append(item)

    items.sort(key=lambda it: (_benchmark_batch_index(it['batch']),
                               it['batch_rank'],
                               it['datasource'], it['story'], it['sub_id']))
    return items


def _benchmark_item_for_id(slug):
    """Resolve a benchmark slug (bench__<ds>__<story>__<sub>) to its item dict."""
    if not slug or not str(slug).startswith('bench__'):
        return None
    for item in _benchmark_scan():
        if item['id'] == slug:
            return item
    return None


def _benchmark_username():
    """Rater name for the rated/ folder + greeting: the logged-in account."""
    return current_user.get_id()


def _benchmark_username_error():
    """Block reading/writing benchmark data if the active rater name isn't
    filesystem-safe (the name is used as a directory + filename prefix).

    Returns a Flask ``(response, status)`` error tuple to surface, or ``None``
    when the name is safe. Defense in depth: account creation already rejects
    unsafe names (`rbench users add`), so this only catches legacy accounts
    created before that check existed."""
    username = _benchmark_username()
    if sanitize_username(username) != username:
        return jsonify({
            'error': 'Your account name contains characters that are not allowed '
                     'for saving ratings. Please take a screenshot of this message '
                     'and email it to the admin. Do not continue rating.',
            'error_code': 'bad_username',
        }), 409
    return None


def _benchmark_active_pass(username):
    """Which pass this rater is locked to (1 = matching, 2 = rating). Admin-set
    via `rbench users second-pass/first-pass <name>`; defaults to 1."""
    try:
        return get_benchmark_pass(username)
    except Exception:
        return 1


def _benchmark_default_batch_visible(batch_name):
    """Server default for batches the admin has not explicitly toggled: only
    the first hardcoded batch is visible."""
    return bool(BENCHMARK_BATCHES) and batch_name == BENCHMARK_BATCHES[0]['name']


def _benchmark_visible_batches(username, items=None):
    """Set of batch names ``username`` may see. Admin-set overrides come from
    benchmark_batches.json; unset batches use the default (first batch only).
    The admin account sees every batch."""
    names = _benchmark_batch_names(items)
    if _is_admin():
        return set(names)
    try:
        overrides = get_batch_visibility(username)
    except Exception:
        overrides = {}
    return {n for n in names
            if overrides.get(n, _benchmark_default_batch_visible(n))}


def _benchmark_item_blocked(item):
    """Whether the current rater may not open/save this item because its batch
    is hidden for them (direct-URL guard behind the overview filter)."""
    username = _benchmark_username()
    return item['batch'] not in _benchmark_visible_batches(username)


def _benchmark_rated_path(item, username, pass_no=1):
    """Destination for a rater's edited matches:
    rated/<user>/<user>-<datasource>-matching/<story>/matches/<same-filename>.
    The two passes live in separate files: pass 1 keeps the unrated filename,
    pass 2 appends `_second-pass` before the extension."""
    name = item['matched_file'].name
    if pass_no == 2:
        p = Path(name)
        name = f"{p.stem}_second-pass{p.suffix}"
    return (
        BENCHMARK_RATED_DIR / username
        / f"{username}-{item['datasource']}-matching"
        / item['story'] / 'matches' / name
    )


def _benchmark_pass_seed(item, username, pass_no):
    """The file a rater's view/save of ``pass_no`` starts from: that pass's own
    rated file if present; for the second pass, otherwise the first-pass rated
    file (so pass 2 opens pre-populated with the rater's first-pass work);
    otherwise the unrated source file."""
    rated_path = _benchmark_rated_path(item, username, pass_no)
    if rated_path.exists():
        return rated_path
    if pass_no == 2:
        first_path = _benchmark_rated_path(item, username, 1)
        if first_path.exists():
            return first_path
    return item['matched_file']


def _benchmark_read_segments(path):
    """Read a matched CSV into the `rated_texts` shape the matching UI expects
    (mirrors get_rated_texts: text, matched_event, further-rating cols, comment)."""
    df = read_parsed_recall_file(path)
    try:
        raw_df = read_tabular(path).reset_index(drop=True)
    except Exception:
        raw_df = None
    # (frontend rating key, file column) pairs actually present in the file.
    rating_cols = [(k, _bench_file_col(k)) for k in FURTHER_RATING_COLS
                   if raw_df is not None and _bench_file_col(k) in raw_df.columns]
    has_comment_col = raw_df is not None and 'comment' in raw_df.columns
    has_conf_col = raw_df is not None and BENCH_CONFIDENCE_COL in raw_df.columns
    has_conf1_col = raw_df is not None and BENCH_CONFIDENCE1_COL in raw_df.columns
    has_first_col = raw_df is not None and BENCH_FIRST_PASS_COL in raw_df.columns
    has_second_col = raw_df is not None and BENCH_SECOND_PASS_COL in raw_df.columns

    def _truthy_cell(v):
        return str(v).strip().lower() in ('true', '1', 'yes', 'x')

    segments = []
    for pos, (_, row) in enumerate(df.iterrows()):
        parsed = row.get('recall_in_temporal_order', '')
        matched = row.get('recalled_events', '')
        if not pd.notna(parsed):
            continue
        matched_str = ''
        if pd.notna(matched) and str(matched).strip() not in ['', 'nan']:
            matched_str = str(matched).strip()
            try:
                if ',' in matched_str:
                    parts = [str(int(float(p.strip()))) for p in matched_str.split(',') if p.strip()]
                    matched_str = ','.join(parts)
                else:
                    matched_str = str(int(float(matched_str)))
            except (ValueError, AttributeError):
                pass
        # No .strip(): highlight offsets index into the verbatim recall_text, and
        # recall_in_temporal_order is a verbatim copy of it (flexible_io.py).
        seg = {'text': str(parsed), 'matched_event': matched_str}
        if raw_df is not None and pos < len(raw_df):
            raw_row = raw_df.iloc[pos]
            for key, filecol in rating_cols:
                checked, ranges = _parse_benchmark_rating_cell(raw_row.get(filecol, ''))
                seg[key] = checked
                seg[key + '_ranges'] = ranges
            if has_comment_col:
                cv = raw_row.get('comment', '')
                seg['comment'] = '' if (cv is None or str(cv).strip().lower() == 'nan') else str(cv).strip()
            if has_conf_col:
                cv = raw_row.get(BENCH_CONFIDENCE_COL, '')
                try:
                    seg['confidence'] = int(float(str(cv).strip()))
                except (ValueError, TypeError):
                    seg['confidence'] = ''
            if has_conf1_col:
                cv = raw_row.get(BENCH_CONFIDENCE1_COL, '')
                try:
                    seg['confidence_1'] = int(float(str(cv).strip()))
                except (ValueError, TypeError):
                    seg['confidence_1'] = ''
            if has_first_col:
                seg['first_pass'] = _truthy_cell(raw_row.get(BENCH_FIRST_PASS_COL, ''))
            if has_second_col:
                seg['second_pass'] = _truthy_cell(raw_row.get(BENCH_SECOND_PASS_COL, ''))
        segments.append(seg)
    return segments


def _benchmark_story_events(path):
    """Read a segmented story CSV into the `story_events` list shape ({event, text})."""
    if not path or not Path(path).exists():
        return []
    try:
        df = normalize_story_events_df(read_tabular(path))
        return _read_story_events_dataframe(df) or []
    except Exception as e:
        print(f"benchmark: error reading story events {path}: {e}")
        return []


def _benchmark_subject_payload(item):
    """Build the /api/rate payload for a benchmark item. Partly AI-generated."""
    username = _benchmark_username()
    active_pass = _benchmark_active_pass(username)
    source = _benchmark_pass_seed(item, username, active_pass)
    try:
        rated_texts = _benchmark_read_segments(source)
    except Exception as e:
        print(f"benchmark: error reading segments {source}: {e}")
        rated_texts = []
    return {
        'subject_id': item['id'],
        'username': username,
        'benchmark_pass': active_pass,
        'rated_texts': rated_texts,
        'story_events': _benchmark_story_events(item['segmented_file']),
    }


def _benchmark_save_rated(item, data):
    """Save edited matches for a benchmark item into benchmark/rated/<user>/."""
    err = _benchmark_username_error()
    if err:
        return err

    segments = data.get('segments', [])
    if not segments:
        return jsonify({'error': 'No segments provided'}), 400

    # The active pass is resolved server-side, so a client can only ever write
    # the pass file it is locked to.
    username = _benchmark_username()
    active_pass = _benchmark_active_pass(username)
    rated_path = _benchmark_rated_path(item, username, active_pass)
    rated_path.parent.mkdir(parents=True, exist_ok=True)

    # Drop stale writes: a debounced save built from an older snapshot must not
    # land after a newer one (e.g. the beforeunload beacon). client_seq is a
    # monotonic-ish client timestamp; only strictly-newer writes are accepted.
    seq_key = str(rated_path)
    client_seq = data.get('client_seq')
    if client_seq is not None:
        try:
            client_seq = float(client_seq)
        except (TypeError, ValueError):
            client_seq = None
    # Hold a per-rated-path lock across the whole staleness-check -> read ->
    # build -> atomic-write -> seq-update sequence so concurrent saves for the
    # same file can't both pass the staleness check and lose an update (#3).
    with _bench_save_lock(seq_key):
        if client_seq is not None and client_seq <= _BENCH_SAVE_SEQ.get(seq_key, float('-inf')):
            return jsonify({'success': True, 'skipped': 'stale'})

        # For the second pass's first save this seeds from the first-pass rated
        # file (pre-populating it); afterwards the two pass files stay separate.
        seed_file = _benchmark_pass_seed(item, username, active_pass)
        df = read_parsed_recall_file(seed_file)
        if 'recall_in_temporal_order' not in df.columns:
            return jsonify({'error': 'Invalid file format'}), 400

        # Raw read of the seed file (all original columns, before normalization
        # collapses df to recalled_events + recall_in_temporal_order). Used below
        # to carry through extra/admin columns that aren't part of df (#1).
        try:
            raw_seed = read_tabular(seed_file)
        except Exception:
            raw_seed = None

        # Abort (without writing) unless the rater's segment indices are exactly
        # the file's row set {0..len(df)-1} — no gaps, no duplicates. A mismatch
        # means either the unrated file changed under the rater (aligning by
        # integer index would silently drop/misplace data) or the client sent a
        # partial/duplicated index list (a duplicate index would silently
        # overwrite another row's data without raising).
        indices = [s.get('index') for s in segments]
        if (any(not isinstance(i, int) for i in indices)
                or sorted(indices) != list(range(len(df)))):
            return jsonify({
                'error': 'The recall file changed since you opened it, so your latest '
                         'edits were NOT saved. Please take a screenshot of this message '
                         'and email it to the admin.',
                'error_code': 'row_mismatch',
            }), 409

        # Preserve the original benchmark CSV schema (recall_segment, recall_text,
        # story_segments, summary, …) so the rated file matches the unrated shape.
        preserve_schema = None
        sch = _capture_tabular_schema(seed_file)
        if sch and not (set(c.lower() for c in sch['columns']) <= {'recalled_events', 'recall_in_temporal_order'}):
            preserve_schema = sch

        # Apply matched events.
        for segment in segments:
            idx = segment.get('index')
            matched_event = segment.get('matched_event', segment.get('recalled_events', '')).strip()
            if idx is None or not (0 <= idx < len(df)):
                continue
            if matched_event:
                try:
                    parts = [str(int(float(p.strip()))) for p in matched_event.split(',') if p.strip()]
                    matched_event = ', '.join(parts) if parts else ''
                except (ValueError, AttributeError):
                    matched_event = matched_event.strip()
            else:
                matched_event = ''
            df.at[idx, 'recalled_events'] = matched_event

        # Per-segment "further ratings" + comment (only when the toggle is on).
        rating_cols = FURTHER_RATING_COLS
        further_ratings = bool(data.get('further_ratings'))

        def _format_conf(value):
            try:
                return str(int(float(str(value).strip())))
            except (ValueError, TypeError):
                return ''

        if further_ratings:
            rating_by_idx = {r: {} for r in rating_cols}
            comment_by_idx = {}
            conf_by_idx = {}
            conf1_by_idx = {}
            first_by_idx = {}
            second_by_idx = {}
            for segment in segments:
                idx = segment.get('index')
                for r in rating_cols:
                    rating_by_idx[r][idx] = _format_benchmark_rating_cell(bool(segment.get(r)), segment.get(r + '_ranges'))
                comment_by_idx[idx] = str(segment.get('comment') or '').strip()
                conf_by_idx[idx] = _format_conf(segment.get(BENCH_CONFIDENCE_COL))
                conf1_by_idx[idx] = _format_conf(segment.get(BENCH_CONFIDENCE1_COL))
                first_by_idx[idx] = 'TRUE' if segment.get(BENCH_FIRST_PASS_COL) else ''
                second_by_idx[idx] = 'TRUE' if segment.get(BENCH_SECOND_PASS_COL) else ''
            # When each confidence was assigned (unix seconds), judged against the
            # previously saved file: unchanged values keep their old timestamp,
            # newly set / changed values are stamped now, cleared values lose it.
            # Rows saved before the ts columns existed stay blank until their
            # value changes (unknown beats a misleading save-time stamp).
            now_ts = str(int(_time.time()))
            prior_ok = raw_seed is not None and len(raw_seed) == len(df)

            def _prior_col(col, fmt):
                if prior_ok and col in raw_seed.columns:
                    return [fmt(v) for v in raw_seed[col]]
                return None

            for conf_col, ts_col, conf_map in (
                    (BENCH_CONFIDENCE_COL, BENCH_CONFIDENCE_TS_COL, conf_by_idx),
                    (BENCH_CONFIDENCE1_COL, BENCH_CONFIDENCE1_TS_COL, conf1_by_idx)):
                prior_conf = _prior_col(conf_col, _format_conf)
                prior_ts = _prior_col(ts_col, _format_conf)
                cells = []
                for i in range(len(df)):
                    new = conf_map.get(i, '')
                    if not new:
                        cells.append('')
                    elif prior_conf is not None and new == prior_conf[i]:
                        cells.append(prior_ts[i] if prior_ts is not None else '')
                    else:
                        cells.append(now_ts)
                df[ts_col] = cells

            # Rating cats are stored under their benchmark-CSV column name (error -> factual_error).
            for r in rating_cols:
                df[_bench_file_col(r)] = [rating_by_idx[r].get(i, '') for i in range(len(df))]
            df['comment'] = [comment_by_idx.get(i, '') for i in range(len(df))]
            df[BENCH_CONFIDENCE_COL] = [conf_by_idx.get(i, '') for i in range(len(df))]
            df[BENCH_CONFIDENCE1_COL] = [conf1_by_idx.get(i, '') for i in range(len(df))]
            df[BENCH_FIRST_PASS_COL] = [first_by_idx.get(i, '') for i in range(len(df))]
            df[BENCH_SECOND_PASS_COL] = [second_by_idx.get(i, '') for i in range(len(df))]
        else:
            drop = [_bench_file_col(r) for r in rating_cols if _bench_file_col(r) in df.columns]
            for extra in BENCH_EXTRA_COLS:
                if extra in df.columns:
                    drop.append(extra)
            if drop:
                df = df.drop(columns=drop)

        for col in df.columns:
            df[col] = df[col].fillna('').astype(str).replace('nan', '')
        df = df.fillna('')

        if 'recalled_events' in df.columns and 'recall_in_temporal_order' in df.columns:
            cols = ['recalled_events', 'recall_in_temporal_order']
            for r in FURTHER_RATING_COLS:
                if _bench_file_col(r) in df.columns:
                    cols.append(_bench_file_col(r))
            for extra in BENCH_EXTRA_COLS:
                if extra in df.columns:
                    cols.append(extra)
            df = df[cols]

        out_ext = rated_path.suffix.lower()
        csv_sep = '\t' if out_ext == '.tsv' else ','
        if preserve_schema:
            out_df = pd.DataFrame()
            for col in preserve_schema['columns']:
                if col == preserve_schema.get('index_col'):
                    out_df[col] = list(range(len(df)))
                elif col == preserve_schema.get('recall_col'):
                    out_df[col] = df['recall_in_temporal_order'].values
                elif col == preserve_schema.get('matches_col'):
                    out_df[col] = df['recalled_events'].values
                elif col in df.columns:
                    out_df[col] = df[col].values
                elif (raw_seed is not None and col in raw_seed.columns
                      and len(raw_seed) == len(df)):
                    # Carry through extra source columns (e.g. admin/reference
                    # metadata) that normalization dropped from df, so they
                    # aren't silently blanked on save (#1).
                    out_df[col] = (raw_seed[col].fillna('').astype(str)
                                   .replace('nan', '').values)
                else:
                    out_df[col] = [''] * len(df)
            # Append any rater-input column the unrated schema didn't include (rating
            # categories, comment, confidence, progress flags) so nothing the rater
            # entered is silently dropped on files whose header lacked that column.
            rater_extras = ([_bench_file_col(r) for r in FURTHER_RATING_COLS]
                            + list(BENCH_EXTRA_COLS))
            for extra in rater_extras:
                if extra not in out_df.columns and extra in df.columns:
                    out_df[extra] = df[extra].values
            df = out_df

        # Atomic write: build the file under a sibling temp name, then os.replace so a
        # crash / killed beforeunload-beacon can never leave a truncated rated file.
        tmp_path = rated_path.with_name(rated_path.name + '.tmp')
        try:
            df.to_csv(tmp_path, index=False, sep=csv_sep, encoding='utf-8', na_rep='')
            os.replace(tmp_path, rated_path)
        except Exception:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
        if client_seq is not None:
            _BENCH_SAVE_SEQ[seq_key] = client_seq

    # Copy the segmented story alongside so each rated datasource is self-contained.
    seg_src = item.get('segmented_file')
    if seg_src and Path(seg_src).exists():
        dest_seg = rated_path.parent.parent / Path(seg_src).name
        if not dest_seg.exists():
            try:
                shutil.copy2(seg_src, dest_seg)
            except Exception as e:
                print(f"benchmark: failed to copy segmented story: {e}")

    log_user_edit(username, 'save-rated', item['id'], rated_path.name)
    return jsonify({
        'success': True,
        'message': 'Rated events saved successfully',
        'updated_data': {'rated_texts': _benchmark_read_segments(rated_path)},
    })


def _benchmark_pass_col_state(rated_path, col):
    """Completion of one pass, from its tracking column in one rated file:
    'complete' (every non-blank segment done), 'partial' (some but not all
    done), or 'none' (nothing done / missing file / unreadable or absent
    column)."""
    if not rated_path.exists():
        return 'none'
    try:
        raw = read_tabular(rated_path).reset_index(drop=True)
        if len(raw) == 0 or col not in raw.columns:
            return 'none'

        def _truthy(v):
            return str(v).strip().lower() in ('true', '1', 'yes', 'x')

        flags = raw[col].map(_truthy).reset_index(drop=True)

        # Blank recall rows are kept for display but are never rated; exclude them
        # from the completion check so an item that's fully rated apart from
        # blank/trailing rows can still count as done.
        try:
            parsed = read_parsed_recall_file(rated_path).reset_index(drop=True)
            text = parsed['recall_in_temporal_order'].astype(str).str.strip()
            mask = (text != '') & (text.str.lower() != 'nan')
        except Exception:
            mask = None
        if mask is not None and len(mask) == len(flags):
            if not mask.any():
                return 'none'
            flags = flags[mask]

        if flags.all():
            return 'complete'
        return 'partial' if flags.any() else 'none'
    except Exception as e:
        print(f"benchmark: error reading status {rated_path}: {e}")
        return 'none'


def _benchmark_pass_status(item, username):
    """Per-pass completion of a rater's work on a benchmark item. Each pass is
    read from its own rated file (pass 1 = unrated filename, pass 2 =
    `_second-pass` suffix). Returns {'exists', 'first', 'second'}: 'exists' is
    whether either rated file is present; 'first'/'second' are each one of
    'complete', 'partial', or 'none' (see _benchmark_pass_col_state)."""
    first_path = _benchmark_rated_path(item, username, 1)
    second_path = _benchmark_rated_path(item, username, 2)
    return {
        'exists': first_path.exists() or second_path.exists(),
        'first': _benchmark_pass_col_state(first_path, BENCH_FIRST_PASS_COL),
        'second': _benchmark_pass_col_state(second_path, BENCH_SECOND_PASS_COL),
    }


def _benchmark_rated_status(item, username):
    """Overall progress string for a benchmark item: 'not_rated' (no file),
    'rated' (every segment done in both passes), or 'in_progress' otherwise."""
    st = _benchmark_pass_status(item, username)
    if not st['exists']:
        return 'not_rated'
    return 'rated' if (st['first'] == 'complete' and st['second'] == 'complete') else 'in_progress'


# --- Training check (admin) ------------------------------------------------
# /admin/check compares each rater's first-pass work on the training recalls
# against answer keys under BENCHMARK_TRAINING_KEY_DIR. A key file pairs with
# the unrated item of the same filename and uses the same rated-CSV schema, so
# both sides go through _benchmark_read_segments unchanged.

def _check_match_set(matched_str):
    """Parse a matched_event string ('0, 1') into a set of ints."""
    out = set()
    for part in str(matched_str or '').split(','):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(float(part)))
        except ValueError:
            pass
    return out


def _check_confidence(seg):
    """First-pass confidence of a segment, as a display string ('' if unset).
    Prefers `confidence_1` (the first-pass column) but falls back to
    `confidence` so keys written during a second pass still show a value."""
    for col in (BENCH_CONFIDENCE1_COL, BENCH_CONFIDENCE_COL):
        val = seg.get(col, '')
        if val != '' and val is not None:
            return str(val)
    return ''


def _check_key_items():
    """Training-key files paired with their unrated benchmark item (matched by
    filename). Returns (pairs, orphans): pairs are (key_path, item) in filename
    order; orphans are key filenames with no matching unrated item."""
    if not BENCHMARK_TRAINING_KEY_DIR.is_dir():
        return [], []
    by_name = {it['matched_file'].name: it for it in _benchmark_scan()}
    pairs, orphans = [], []
    for key_path in sorted(BENCHMARK_TRAINING_KEY_DIR.iterdir()):
        if not key_path.is_file() or not _BENCH_MATCHED_RE.match(key_path.name):
            continue
        item = by_name.get(key_path.name)
        if item:
            pairs.append((key_path, item))
        else:
            orphans.append(key_path.name)
    return pairs, orphans


def _check_user_item(username, item, key_segments):
    """Compare one rater's first-pass file for ``item`` against the key.

    Per segment: 'pending' (not first-pass-rated yet), 'correct' (matches and
    tag set equal the key), 'ambiguous' (differs, but the key lists 2+ matches
    so the admin must judge), or 'incorrect'. Tags compare presence only —
    highlight span offsets are freeform and deliberately ignored."""
    rated_path = _benchmark_rated_path(item, username, 1)
    if not rated_path.exists():
        return {'started': False, 'segments': [], 'counts': {}}
    try:
        rater_segments = _benchmark_read_segments(rated_path)
    except Exception as e:
        print(f"admin check: error reading {rated_path}: {e}")
        return {'started': False, 'segments': [], 'counts': {}}

    rows = []
    counts = {'correct': 0, 'ambiguous': 0, 'incorrect': 0, 'pending': 0}
    for i, key_seg in enumerate(key_segments):
        text = str(key_seg.get('text', '')).strip()
        if not text or text.lower() == 'nan':
            continue  # blank recall rows are never rated
        rater_seg = rater_segments[i] if i < len(rater_segments) else {}
        # Comparison aligns rows by position, which is only meaningful while
        # both files segment the recall identically. A text mismatch means the
        # key or the unrated source changed after the other was written —
        # refuse to compare rather than show garbage.
        if str(rater_seg.get('text', '')).strip() != text:
            return {'started': True, 'mismatch': True,
                    'segments': [], 'counts': {}}
        key_matches = _check_match_set(key_seg.get('matched_event'))
        rater_matches = _check_match_set(rater_seg.get('matched_event'))
        key_tags = [k for k in FURTHER_RATING_COLS if key_seg.get(k)]
        rater_tags = [k for k in FURTHER_RATING_COLS if rater_seg.get(k)]
        if not rater_seg.get('first_pass'):
            status = 'pending'
        elif rater_matches == key_matches and rater_tags == key_tags:
            status = 'correct'
        elif len(key_matches) > 1:
            status = 'ambiguous'
        else:
            status = 'incorrect'
        counts[status] += 1
        rated = status != 'pending'
        rows.append({
            'index': i,
            'text': text,
            'status': status,
            'rater_matches': sorted(rater_matches),
            'key_matches': sorted(key_matches),
            'matches_differ': rated and rater_matches != key_matches,
            'rater_tags': rater_tags,
            'key_tags': key_tags,
            'tags_differ': rated and rater_tags != key_tags,
            # Shown for context only — never folded into the status/score.
            'rater_confidence': _check_confidence(rater_seg),
            'key_confidence': _check_confidence(key_seg),
            'rater_comment': rater_seg.get('comment', ''),
            'key_comment': key_seg.get('comment', ''),
        })
    return {'started': True, 'segments': rows, 'counts': counts}


# --- Rater pages ---------------------------------------------------------------

@app.route('/')
def index():
    """Landing page: admin panel for the admin, the overview for everyone else."""
    return redirect('/admin' if _is_admin() else '/benchmark')


@app.route('/benchmark')
def benchmark_overview():
    """Benchmark overview: the recall files to rate (and which are done)."""
    if _is_admin():
        return redirect('/admin')
    return render_template('benchmark.html', username=_benchmark_username())


@app.route('/api/benchmark/files')
def api_benchmark_files():
    """List benchmark recall files with their rated status for the overview.
    Only items in batches visible to the current rater are returned."""
    username = _benchmark_username()
    items = _benchmark_scan()
    visible = _benchmark_visible_batches(username, items)
    files = []
    for item in items:
        if item['batch'] not in visible:
            continue
        st = _benchmark_pass_status(item, username)
        rated = st['first'] == 'complete' and st['second'] == 'complete'
        status = 'not_rated' if not st['exists'] else ('rated' if rated else 'in_progress')
        files.append({
            'id': item['id'],
            'datasource': item['datasource'],
            'story': item['story'],
            'sub_id': item['sub_id'],
            'batch': item['batch'],
            'status': status,
            'rated': rated,
            'first_pass': st['first'],
            'second_pass': st['second'],
        })
    return jsonify({'username': username, 'files': files,
                    'active_pass': _benchmark_active_pass(username)})


# Returned when a slug no longer resolves: the unrated file was likely moved or
# renamed under the rater, so fail loudly instead of guessing.
_ITEM_UNRESOLVED = {
    'error': 'Could not locate this benchmark item. The recall file may '
             'have been moved or renamed — please return to the overview '
             'and pick a file again.',
    'error_code': 'item_unresolved',
}


@app.route('/rate/<item_id>')
def rate_page(item_id):
    """Two-pass rater view for one benchmark item. AI-generated."""
    item = _benchmark_item_for_id(item_id)
    if item is None or _benchmark_item_blocked(item):
        return redirect('/benchmark')
    return render_template(
        'rate.html',
        item_id=item_id,
        meta={'datasource': item['datasource'], 'story': item['story'], 'sub_id': item['sub_id']},
        item_file=item['matched_file'].relative_to(BENCHMARK_UNRATED_DIR).as_posix(),
    )


@app.route('/api/rate/<item_id>')
def api_rate_item(item_id):
    """Story events + the rater's current segments for one benchmark item. Partly AI-generated."""
    item = _benchmark_item_for_id(item_id)
    if item is None:
        print(f"benchmark: read failed — could not resolve item for slug {item_id!r}")
        return jsonify(_ITEM_UNRESOLVED), 409
    err = _benchmark_username_error()
    if err:
        return err
    if _benchmark_item_blocked(item):
        return jsonify({
            'error': 'This item is not available to you (its batch is '
                     'hidden). Please return to the overview.',
            'error_code': 'batch_hidden',
        }), 403
    return jsonify(_benchmark_subject_payload(item))


@app.route('/api/rate/<item_id>/save', methods=['POST'])
def api_rate_item_save(item_id):
    """Save the rater's segments for one benchmark item. Partly AI-generated."""
    item = _benchmark_item_for_id(item_id)
    if item is None:
        print(f"benchmark: save failed — could not resolve item for slug {item_id!r}")
        return jsonify(_ITEM_UNRESOLVED), 409
    if _benchmark_item_blocked(item):
        return jsonify({
            'error': 'This item is not available to you (its batch '
                     'is hidden) — your changes were not saved.',
            'error_code': 'batch_hidden',
        }), 403
    # The beforeunload beacon posts with a non-JSON content type; force-parse it.
    return _benchmark_save_rated(item, request.get_json(force=True))


# --- Admin panel ---------------------------------------------------------
#
# User management for the account named ADMIN_USERNAME ("admin"): add/remove
# raters, change passwords, and switch a rater between pass 1 and pass 2.
# Every endpoint enforces the admin identity server-side (@admin_required);
# account logic lives in accounts.py. Removing an account never touches
# the user's rated data or their benchmark_passes.json entry.

@app.route('/admin')
def admin_page():
    """Admin panel page; non-admins are sent back to the overview."""
    if not _is_admin():
        return redirect('/benchmark')
    return render_template('admin.html', username=ADMIN_USERNAME)


@app.route('/admin/check')
def admin_check_page():
    """Training-check page: every rater's first-pass work on the training
    recalls compared segment-by-segment against the answer keys (see
    _check_user_item). Fully server-rendered; no API endpoint."""
    if not _is_admin():
        return redirect('/benchmark')
    pairs, orphans = _check_key_items()
    items = []
    for key_path, item in pairs:
        try:
            key_segments = _benchmark_read_segments(key_path)
        except Exception as e:
            print(f"admin check: error reading key {key_path}: {e}")
            orphans.append(key_path.name)
            continue
        items.append((item, key_segments))
    checks = []
    for username in sorted(load_users()):
        if username == ADMIN_USERNAME:
            continue
        user_items = []
        totals = {'correct': 0, 'ambiguous': 0, 'incorrect': 0, 'pending': 0}
        for item, key_segments in items:
            result = _check_user_item(username, item, key_segments)
            result.update(sub_id=item['sub_id'], story=item['story'])
            user_items.append(result)
            for k, v in result['counts'].items():
                totals[k] += v
        # Overall score: % correct of the segments the rater has actually rated.
        rated_total = totals['correct'] + totals['ambiguous'] + totals['incorrect']
        score = round(100 * totals['correct'] / rated_total) if rated_total else None
        checks.append({'username': username, 'items': user_items,
                       'totals': totals, 'rated_total': rated_total,
                       'score': score,
                       'has_mismatch': any(it.get('mismatch') for it in user_items)})
    return render_template('admin_check.html', username=ADMIN_USERNAME,
                           checks=checks, orphans=orphans,
                           key_dir=str(BENCHMARK_TRAINING_KEY_DIR),
                           key_dir_bundled=BENCHMARK_TRAINING_KEY_BUNDLED,
                           key_dir_local=str(BENCHMARK_TRAINING_KEY_LOCAL_DIR))


@app.route('/api/admin/users')
@admin_required
def api_admin_list_users():
    """All accounts with their created date and active benchmark pass."""
    users = []
    for name, record in sorted(load_users().items()):
        created = record.get('created', '') if isinstance(record, dict) else ''
        users.append({
            'username': name,
            'created': created,
            'pass': get_benchmark_pass(name),
            'is_admin': name == ADMIN_USERNAME,
        })
    return jsonify({'success': True, 'users': users})


@app.route('/api/admin/users', methods=['POST'])
@admin_required
def api_admin_add_user():
    """Create an account: {username, password}."""
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    if not is_safe_username(username):
        return jsonify({'success': False,
                        'error': 'Invalid username: use letters, digits, and underscores only (max 32).'}), 400
    if not password.strip():
        return jsonify({'success': False, 'error': 'Password must not be empty.'}), 400
    if not add_user(username, password):
        if username in load_users():
            return jsonify({'success': False, 'error': f'User "{username}" already exists.'}), 409
        return jsonify({'success': False, 'error': 'Could not save the users file.'}), 500
    return jsonify({'success': True})


@app.route('/api/admin/users/<username>', methods=['DELETE'])
@admin_required
def api_admin_remove_user(username):
    """Delete an account. The user's rated data files are left untouched."""
    if not is_safe_username(username):
        return jsonify({'success': False, 'error': 'Invalid username.'}), 400
    if username == ADMIN_USERNAME:
        return jsonify({'success': False, 'error': 'Cannot remove the admin account.'}), 400
    if not remove_user(username):
        if username not in load_users():
            return jsonify({'success': False, 'error': f'User "{username}" not found.'}), 404
        return jsonify({'success': False, 'error': 'Could not save the users file.'}), 500
    return jsonify({'success': True})


@app.route('/api/admin/users/<username>/password', methods=['POST'])
@admin_required
def api_admin_set_password(username):
    """Change an account's password: {password}."""
    if not is_safe_username(username):
        return jsonify({'success': False, 'error': 'Invalid username.'}), 400
    data = request.get_json(silent=True) or {}
    password = data.get('password') or ''
    if not password.strip():
        return jsonify({'success': False, 'error': 'Password must not be empty.'}), 400
    if not set_password(username, password):
        if username not in load_users():
            return jsonify({'success': False, 'error': f'User "{username}" not found.'}), 404
        return jsonify({'success': False, 'error': 'Could not save the users file.'}), 500
    return jsonify({'success': True})


@app.route('/api/admin/users/<username>/pass', methods=['POST'])
@admin_required
def api_admin_set_pass(username):
    """Lock a rater to benchmark pass 1 or 2: {pass: 1|2}."""
    if not is_safe_username(username):
        return jsonify({'success': False, 'error': 'Invalid username.'}), 400
    data = request.get_json(silent=True) or {}
    pass_no = data.get('pass')
    if isinstance(pass_no, bool) or pass_no not in (1, 2):
        return jsonify({'success': False, 'error': 'pass must be 1 or 2.'}), 400
    if not set_benchmark_pass(username, pass_no):
        return jsonify({'success': False, 'error': 'Could not save the passes file.'}), 500
    return jsonify({'success': True, 'pass': pass_no})


@app.route('/api/admin/batches')
@admin_required
def api_admin_batches():
    """Batch overview for the admin page: the batches in order (with item
    counts) and, per non-admin account, each batch's visibility and that
    rater's per-pass progress within it."""
    items = _benchmark_scan()
    batch_names = _benchmark_batch_names(items)
    totals = {name: 0 for name in batch_names}
    for item in items:
        totals[item['batch']] += 1

    users = []
    for name in sorted(load_users()):
        if name == ADMIN_USERNAME:
            continue
        overrides = get_batch_visibility(name)
        progress = {bn: {'visible': overrides.get(bn, _benchmark_default_batch_visible(bn)),
                         'total': totals[bn],
                         'first_done': 0, 'first_partial': 0,
                         'second_done': 0, 'second_partial': 0}
                    for bn in batch_names}
        for item in items:
            st = _benchmark_pass_status(item, name)
            cell = progress[item['batch']]
            if st['first'] == 'complete':
                cell['first_done'] += 1
            elif st['first'] == 'partial':
                cell['first_partial'] += 1
            if st['second'] == 'complete':
                cell['second_done'] += 1
            elif st['second'] == 'partial':
                cell['second_partial'] += 1
        users.append({'username': name, 'pass': get_benchmark_pass(name),
                      'batches': progress})

    return jsonify({'success': True,
                    'batches': [{'name': bn, 'total_items': totals[bn]}
                                for bn in batch_names],
                    'users': users})


@app.route('/api/admin/users/<username>/batches', methods=['POST'])
@admin_required
def api_admin_set_batch(username):
    """Show or hide one benchmark batch for a rater: {batch, visible}."""
    if not is_safe_username(username):
        return jsonify({'success': False, 'error': 'Invalid username.'}), 400
    if username not in load_users():
        return jsonify({'success': False, 'error': f'User "{username}" not found.'}), 404
    data = request.get_json(silent=True) or {}
    batch = data.get('batch')
    visible = data.get('visible')
    if batch not in _benchmark_batch_names():
        return jsonify({'success': False, 'error': 'Unknown batch.'}), 400
    if not isinstance(visible, bool):
        return jsonify({'success': False, 'error': 'visible must be true or false.'}), 400
    if not set_batch_visible(username, batch, visible):
        return jsonify({'success': False, 'error': 'Could not save the batches file.'}), 500
    return jsonify({'success': True, 'batch': batch, 'visible': visible})


@app.route('/api/activity/ping', methods=['POST'])
def api_activity_ping():
    """Heartbeat from open rater windows (subject + overview pages), roughly
    once a minute per visible tab. Appends a unix timestamp to the caller's
    activity JSONL for the admin activity panel. Telemetry only: always
    answers success so a failure here can never disturb a rater."""
    try:
        username = _benchmark_username()
        if not username or sanitize_username(username) != username:
            return jsonify({'success': True, 'skipped': 'bad_username'})
        data = request.get_json(silent=True) or {}
        page = data.get('page')
        if page not in ('subject', 'overview'):
            page = 'other'
        now = int(_time.time())
        with _ACTIVITY_LOCK:
            if now - _ACTIVITY_LAST.get(username, 0) < ACTIVITY_HEARTBEAT_SECONDS // 2:
                return jsonify({'success': True, 'skipped': 'debounced'})
            _ACTIVITY_LAST[username] = now
            ACTIVITY_DIR.mkdir(parents=True, exist_ok=True)
            with open(ACTIVITY_DIR / f'{username}.jsonl', 'a', encoding='utf-8') as f:
                f.write(json.dumps({'t': now, 'p': page}) + '\n')
    except Exception as e:
        print(f"Warning: could not record activity ping: {e}")
    return jsonify({'success': True})


@app.route('/api/admin/activity')
@admin_required
def api_admin_activity():
    """Active-time overview for the admin page, aggregated from the heartbeat
    JSONL files via _summarize_activity. ``days`` (default 14) bounds the
    per-day breakdown; totals and session counts are all-time."""
    try:
        days = max(1, min(90, int(request.args.get('days', 14))))
    except (TypeError, ValueError):
        days = 14
    today = datetime.now().date()
    day_labels = [(today - timedelta(days=d)).isoformat()
                  for d in range(days - 1, -1, -1)]

    users = []
    if ACTIVITY_DIR.is_dir():
        for path in sorted(ACTIVITY_DIR.glob('*.jsonl')):
            timestamps = []
            try:
                with open(path, encoding='utf-8') as f:
                    for line in f:
                        try:
                            t = json.loads(line).get('t')
                        except (ValueError, AttributeError):
                            continue
                        if isinstance(t, (int, float)) and not isinstance(t, bool):
                            timestamps.append(int(t))
            except OSError:
                continue
            if not timestamps:
                continue
            timestamps.sort()
            total, sessions, per_day = _summarize_activity(timestamps)
            users.append({
                'username': path.stem,
                'total_seconds': total,
                'session_count': sessions,
                'last_active': timestamps[-1],
                'days': {d: per_day[d] for d in day_labels if d in per_day},
            })
    users.sort(key=lambda u: u['last_active'], reverse=True)

    return jsonify({'success': True,
                    'heartbeat_seconds': ACTIVITY_HEARTBEAT_SECONDS,
                    'gap_seconds': ACTIVITY_GAP_SECONDS,
                    'day_labels': day_labels,
                    'users': users})
