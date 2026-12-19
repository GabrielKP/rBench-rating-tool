"""rBench rating tool: two-pass web UI for rating recall-to-story matches.

Adapted from narRaters (https://github.com/xianNeuro/narRaters) by Xian Li.
Start it with ``rbench serve``. Partly AI-generated.
"""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _version

try:
    __version__ = _version("rbench-rating-tool")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"
