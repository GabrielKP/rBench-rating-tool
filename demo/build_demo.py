"""Build the static rater-view demo (Pieman, first recall) for GitHub Pages.

Renders templates/rate.html with the server's own readers, swaps the server
API for demo_shim.js (ratings stay in the browser) and writes a self-contained
site to _site/. Run: uv run demo/build_demo.py
AI-generated.
"""

import json
import shutil
from pathlib import Path

from flask import render_template

from rbench_rating_tool.server import (
    PACKAGE_DIR,
    _benchmark_read_segments,
    _benchmark_story_events,
    app,
)

DEMO_DIR = Path(__file__).resolve().parent
STORY_DIR = DEMO_DIR / "data" / "narraters-pieman-matching" / "pieman"
SEGMENTED_FILE = STORY_DIR / "story-pieman-segmented.csv"
MATCHED_FILE = STORY_DIR / "matches" / "sub-P1-recall-pieman-matched.csv"
ITEM_ID = "bench__narraters-pieman-matching__pieman__sub-P1"

DEMO_BANNER = """
    <div class="rbench-demo-banner">
        <span><b>Demo of the rBench rating tool</b>
        (<a href="https://github.com/GabrielKP/rBench-rating-tool" target="_blank" rel="noopener">GitHub</a>)<b>:</b> ratings are kept only in this browser.</span>
        <button type="button" class="back-link" onclick="rbenchDemoReset()">Reset demo</button>
    </div>
"""

# Shown under the file path, in the same style.
DEMO_SOURCE = """
            <div class="bench-file-path rbench-demo-source">
                Example story and recall from the
                <a href="https://doi.org/10.1038/s41597-024-04082-6" target="_blank" rel="noopener">Naturalistic Free Recall dataset</a>
                (Raccah et al., 2024; <a href="https://osf.io/h2pkv/" target="_blank" rel="noopener">data on OSF</a>).
            </div>"""

DEMO_CSS = """
    <style>
        /* hangs from the top edge of the window, centered (body has 20px
           padding), only as wide as its text and the Reset button */
        .rbench-demo-banner {
            display: flex; align-items: center; gap: 12px; width: fit-content;
            box-sizing: border-box; height: 48px;
            margin: -20px auto 14px; padding: 0 14px; font-size: .9rem;
            color: var(--t1); background: var(--accbg);
            border: 2px solid var(--red); border-top: none;
            border-radius: 0 0 var(--rad) var(--rad);
        }
        /* -/+ buttons moved down with the "Rating ..." heading:
           banner 48px - 20px pulled up + 14px gap = 42px below the usual 20px */
        .bench-controls { top: 62px; }
        .rbench-demo-banner a { color: var(--acc2); }
        .rbench-demo-banner button { font: inherit; cursor: pointer; padding: 2px 12px; }
        .rbench-demo-source { margin-top: 2px; font-style: italic; }
        .rbench-demo-source a { color: inherit; }
    </style>
"""


def build_demo(out_dir: Path) -> Path:
    """Write the demo site (index.html, static/, data) to out_dir. AI-generated."""
    payload = {
        "subject_id": ITEM_ID,
        "username": "demo",
        "benchmark_pass": 1,
        "rated_texts": _benchmark_read_segments(MATCHED_FILE),
        "story_events": _benchmark_story_events(SEGMENTED_FILE),
    }
    with app.test_request_context():
        html = render_template(
            "rate.html",
            item_id=ITEM_ID,
            meta={"datasource": "pieman", "story": "pieman", "sub_id": "sub-P1"},
            item_file=MATCHED_FILE.relative_to(DEMO_DIR / "data").as_posix(),
        )

    # Each replacement must hit exactly once, so a template change that breaks
    # the demo fails the build instead of shipping a half-working page.
    replacements = [
        # GitHub Pages serves the site under /<repo>/, so absolute paths become relative
        ('href="/static/', 'href="static/'),
        ('src="/static/', 'src="static/'),
        (
            '<script src="static/theme-manager.js">',
            "<script>window.DEMO_PAYLOAD = "
            # "<\/" keeps any "</script>" inside the recall text from closing the tag
            + json.dumps(payload).replace("</", "<\\/")
            + ';</script>\n    <script src="demo_shim.js"></script>\n'
            + '    <script src="static/theme-manager.js">',
        ),
        ("</head>", DEMO_CSS + "</head>"),
        ('<a href="/" class="back-link">← Back to Overview</a>', ""),
        (
            '<button type="button" class="back-link" onclick="benchmarkLogout()" title="Log out">⎋ Log out</button>',
            "",
        ),
        ('<div class="header benchmark-header">', DEMO_BANNER + '    <div class="header benchmark-header">'),
        (
            f'<div class="bench-file-path">{MATCHED_FILE.relative_to(DEMO_DIR / "data").as_posix()}</div>',
            f'<div class="bench-file-path">{MATCHED_FILE.relative_to(DEMO_DIR / "data").as_posix()}</div>'
            + DEMO_SOURCE,
        ),
        # the demo shows the first pass only
        (
            '<button type="button" class="br-ps-btn locked" data-pass="p2" aria-disabled="true">Second pass</button>',
            "",
        ),
        # "Back to overview" after finishing a pass: no overview here, reload instead
        ("window.location.href = '/';", "window.location.reload();"),
    ]
    for old, new in replacements:
        # the static/ paths occur several times; everything else exactly once
        if old.startswith(('href="/static/', 'src="/static/')):
            html = html.replace(old, new)
            continue
        assert html.count(old) == 1, f"demo build: expected one {old!r} in rate.html"
        html = html.replace(old, new)

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    (out_dir / "index.html").write_text(html, encoding="utf-8")
    shutil.copy(DEMO_DIR / "demo_shim.js", out_dir / "demo_shim.js")
    shutil.copytree(PACKAGE_DIR / "static", out_dir / "static")
    # GitHub Pages must not run Jekyll over the files
    (out_dir / ".nojekyll").touch()
    return out_dir


if __name__ == "__main__":
    out = build_demo(DEMO_DIR.parent / "_site")
    print(f"Demo written to {out}/index.html")
