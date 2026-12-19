# rBench rating tool

**This is an adaptation of [narRaters](https://github.com/xianNeuro/narRaters) by Xian Li ([doi:10.5281/zenodo.20486080](https://doi.org/10.5281/zenodo.20486080)). It keeps only narRaters' benchmark rating mode (`narraters serve --benchmark`) from the `dev` branch and is distributed under the original narRaters Research and Non-Commercial License. If you use it, please cite narRaters (see [Citation](#citation)).**


**This adaptation is 99.8% AI-generated.**


A small web app in which human raters match recall segments to story segments
and rate them, in two passes:

1. **First pass (matching):** for each recall segment, mark which story segments it
   recalls, flag *Broad summary* / *Meta*, and give a 1–5 confidence.
2. **Second pass (rating):** additionally mark text spans as *Distortion*,
   *Factual error*, *Confabulation*, *Inference* or *Opinion*, with a second
   confidence.

Ratings autosave to one CSV per rater and recall file. An admin account manages
raters, releases batches of files, switches raters between passes, tracks active
time and checks training recalls against answer keys.

## Install

Requires Python 3.10+.

```bash
pip install rbench-rating-tool        # from PyPI (once published)
# or
uv tool install rbench-rating-tool    # as a standalone command with uv
```

From a local checkout:

```bash
git clone https://github.com/GabrielKP/rBench-rating-tool
cd rBench-rating-tool
uv sync                  # creates .venv with the package installed (editable)
uv run rbench --help
# or, without uv:
pip install .
```

## Quick start

Put the files to rate in a `benchmark/unrated/` folder:

```
benchmark/
├── unrated/
│   └── <datasource-dir>/                      # e.g. narraters-alice-matching
│       └── <story>/
│           ├── story-<story>-segmented.csv     # story segments: event, story_text
│           └── matches/
│               └── <sub>-recall-<story>-matched.csv   # recall_segment, recall_text, story_segments, ...
└── rated/                                      # written by the tool
```

`rbench serve` always requires login and is served by Waitress. Create the
accounts first, then start it from the folder that contains `benchmark/`:

```bash
rbench users add admin            # the admin panel account
rbench users add alice            # one account per rater
rbench serve                      # then open http://127.0.0.1:5000/
rbench serve --benchmark-dir /path/to/benchmark
```

When hosted, put it behind a TLS reverse proxy; see [HOSTING.md](HOSTING.md)
for a full VPS setup (systemd + Caddy, rsync of data).

## Where results go

Each rater's work is written to

```
benchmark/rated/<user>/<user>-<datasource>-matching/<story>/matches/<sub>-recall-<story>-matched.csv              # first pass
benchmark/rated/<user>/<user>-<datasource>-matching/<story>/matches/<sub>-recall-<story>-matched_second-pass.csv  # second pass
```

keeping the input columns and adding `summary`, `factual_error`, `confabulation`,
`opinion`, `distortion`, `inference`, `meta`, `comment`, `confidence`,
`confidence_1` (first pass), their `_ts` timestamps, and the
`first-pass-rated` / `second-pass-rated` progress flags. Highlight columns hold
character ranges into `recall_text` (e.g. `12-47;50-80`).

## Admin

Log in as `admin` to reach `/admin`:

- add and remove raters, reset passwords;
- switch each rater between first and second pass;
- show or hide batches per rater (batches are defined in `BENCHMARK_BATCHES` in
  `src/rbench_rating_tool/server.py`; only the first is visible by default);
- see per-rater progress and active time;
- `/admin/check`: compare raters' training recalls against the answer keys
  bundled in `src/rbench_rating_tool/training_key/` (override with a
  `training_key/` folder inside the benchmark dir).

The same account and pass settings are available on the command line:

```bash
rbench users list
rbench users passwd alice
rbench users remove alice          # rated files are kept
rbench users second-pass alice
rbench users first-pass alice
```

Accounts and settings live in `~/.rbench_rating_tool/` (override with
`RBENCH_RATING_TOOL_DATA_DIR`).

## Development

```bash
uv sync
uv run rbench serve
uv run ruff check src/
uv build                           # sdist + wheel in dist/
```

Releases go to PyPI through `.github/workflows/python-publish.yml` (uv build +
trusted publishing), triggered by publishing a GitHub Release; see the comments
at the top of that file for the one-time PyPI setup.

## Citation

Please cite the original software this tool is adapted from:

> Li, X. (2026). *narRaters: Naturalistic narratives processing platform* (Version 0.3.19) [Computer software]. https://doi.org/10.5281/zenodo.20486080

See also [CITATION.cff](CITATION.cff).

## License

narRaters Research and Non-Commercial License; see [LICENSE](LICENSE).
Copyright (c) 2026 Xian Li. Commercial use requires a separate agreement with
the licensor.
