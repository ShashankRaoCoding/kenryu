"""Small previews of node outputs for the browser: a table, a picture or text."""

from __future__ import annotations

import base64
import html
import io
from typing import Any


def summary(value: Any) -> str:
    """A few words shown on the node itself."""
    shape = getattr(value, "shape", None)
    kind = type(value).__name__
    if kind == "Figure":
        return "figure"
    if kind == "AnnData":
        return f"{value.n_obs} × {value.n_vars} AnnData"
    if shape is not None and isinstance(shape, tuple):
        return " × ".join(str(s) for s in shape) + f" {kind}"
    if isinstance(value, (list, tuple, set, dict)):
        return f"{len(value)} items"
    if value is None:
        return "None"
    text = repr(value)
    return text if len(text) <= 28 else text[:27] + "…"


def preview(value: Any, dpi: int = 110) -> dict:
    kind = type(value).__name__
    if kind == "Figure" and hasattr(value, "savefig"):
        buf = io.BytesIO()
        value.savefig(buf, format="png", dpi=dpi, bbox_inches="tight")
        return {"kind": "image", "png": base64.b64encode(buf.getvalue()).decode()}
    if kind in ("DataFrame", "Series") and hasattr(value, "head"):
        df = value.to_frame() if kind == "Series" else value
        shown = df.iloc[:15, :12]
        return {"kind": "table", "shape": list(df.shape),
                "html": shown.to_html(classes="pv-table", border=0, float_format=lambda x: f"{x:.4g}")}
    if kind == "AnnData":
        return {"kind": "text", "text": repr(value)}
    if kind == "ndarray":
        import numpy as np

        with np.printoptions(threshold=200, edgeitems=4, precision=4):
            return {"kind": "text", "text": f"array shape {value.shape} dtype {value.dtype}\n{value!r}"}
    text = repr(value)
    if len(text) > 4000:
        text = text[:4000] + "\n…"
    return {"kind": "text", "text": text}


def error_html(tb: str) -> str:
    return "<pre class='pv-error'>" + html.escape(tb) + "</pre>"
