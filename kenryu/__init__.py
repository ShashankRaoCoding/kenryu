"""kenryu: a node editor for Python functions.

Write plain, type-hinted functions; kenryu turns each into a node you can
wire up in the browser, run with caching, preview, and export as a script.
"""

from .registry import node

__all__ = ["node"]
__version__ = "0.3.0"

# The version of what kenkyu relies on: --kenkyu, cache keys and dpi in
# runs, relative page addresses and the ?flow= canvas. kenkyu reads it from
# /api/info before using a kenryu it finds running.
KENKYU_PROTOCOL = 1
