"""
Clean up handwriting that was stored on a coarse grid.

Connect keeps pen points on the screen's pixel grid, so small writing over a document
comes back stair-stepped once the page is rendered large. A small network, trained on
real lecture strokes, looks at the 8 points on each side of a point and predicts where
the pen really was inside its grid cell. A point never moves more than one grid step,
so it can steady a letter but cannot turn it into another one.
"""
from __future__ import annotations

import os

REACH = 8
_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ink_model.npz")
_weights = None


def _load():
    global _weights
    if _weights is None:
        try:
            import numpy as np
            with np.load(_MODEL) as z:
                _weights = {k: z[k].astype(np.float32) for k in z.files}
        except (ImportError, OSError):
            _weights = {}                        # strokes are then drawn as recorded
    return _weights


def refine(pts: list) -> list:
    """Return the stroke with its grid jitter removed, in the same units."""
    net = _load()
    if not net or len(pts) < 4:
        return pts
    import numpy as np
    a = np.asarray(pts, dtype=np.float64)
    if not np.isfinite(a).all():
        return pts
    a = a[np.r_[True, np.abs(np.diff(a, axis=0)).max(1) > 1e-3]]
    steps = np.abs(np.diff(a, axis=0)).ravel()
    steps = steps[steps > 0.05]
    if len(a) < 4 or not len(steps):
        return pts
    grid = float(np.clip(np.percentile(steps, 5), 0.2, 2))
    u, n = a / grid, len(a)
    near = np.arange(n)[:, None] + np.r_[-REACH:0, 1:REACH + 1][None]
    real = (near >= 0) & (near < n)
    rel = (u[near.clip(0, n - 1)] - u[:, None]) * real[..., None]
    x = np.concatenate([rel, real[..., None]], 2).reshape(n, -1).astype(np.float32) / 4
    x = np.maximum(x @ net["a_weight"].T + net["a_bias"], 0)
    x = np.maximum(x @ net["b_weight"].T + net["b_bias"], 0)
    return [tuple(p) for p in ((u + np.tanh(x @ net["c_weight"].T + net["c_bias"])) * grid).tolist()]
