"""ROS-free detection of small, isolated, cube-sized objects in a 2D laser scan.

A candidate is a short run of neighbouring beams that
  * forms a tight cluster (consecutive points closer than a range-dependent gap),
  * is about as wide as the cube (principal extent between 0.4x and 2.4x its edge),
  * has at least `min_points` hits, and
  * stands out in depth: the beams just left and right of it are either empty or at
    least `step_min` farther away. This rejects pieces of walls (whose neighbours are
    at about the same range) while keeping a cube standing in front of a wall.

Coordinates are in the lidar frame: x forward, y left.
"""
import math

import numpy as np


def find_candidates(ranges, angle_min, angle_inc, range_min, range_max, cube_size,
                    max_range=4.0, min_points=3, step_min=0.06,
                    gap_base=0.03, gap_k=2.5):
    r = np.asarray(ranges, dtype=np.float64)
    n = r.size
    if n < 5:
        return []
    valid = np.isfinite(r) & (r >= max(range_min, 0.05)) & (r <= range_max)
    idx = np.flatnonzero(valid)
    if idx.size < min_points:
        return []

    ang = angle_min + idx * angle_inc
    ri = r[idx]
    x = ri * np.cos(ang)
    y = ri * np.sin(ang)

    # split into clusters where the beams are not adjacent or the points are far apart
    step = np.hypot(np.diff(x), np.diff(y))
    gap = np.maximum(gap_base, gap_k * ri[:-1] * abs(angle_inc))
    brk = (np.diff(idx) > 2) | (step > gap)
    starts = np.concatenate(([0], np.flatnonzero(brk) + 1))
    ends = np.concatenate((starts[1:], [idx.size]))

    wmin, wmax = 0.4 * cube_size, 2.4 * cube_size
    out = []
    for s, e in zip(starts, ends):
        if e - s < min_points:
            continue
        rc = float(np.median(ri[s:e]))
        if rc > max_range:
            continue
        px, py = x[s:e], y[s:e]
        pts = np.column_stack((px - px.mean(), py - py.mean()))
        _, _, vt = np.linalg.svd(pts, full_matrices=False)
        proj = pts @ vt.T
        extent = float(np.ptp(proj[:, 0]))
        thick = float(np.ptp(proj[:, 1]))
        if not (wmin <= extent <= wmax) or thick > wmax:
            continue
        left, right = idx[s] - 1, idx[e - 1] + 1
        if left < 0 or right >= n:
            continue
        # depth step to both neighbours (an empty / invalid beam counts as open space)
        if not all((not valid[j]) or r[j] >= rc + step_min for j in (left, right)):
            continue
        cx, cy = float(px.mean()), float(py.mean())
        out.append({'x': cx, 'y': cy, 'range': math.hypot(cx, cy),
                    'bearing': math.atan2(cy, cx), 'width': extent, 'n': int(e - s)})
    return out
