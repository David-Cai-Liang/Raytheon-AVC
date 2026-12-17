"""ROS-free HSV color classification for picking a die/cube of a given color.

OpenCV HSV convention: H in 0..179, S and V in 0..255. Input crops are BGR.
Chromatic colors need enough saturation and brightness; white and black are
defined by low saturation / extreme brightness instead of hue.
"""
import cv2
import numpy as np

SAT_MIN = 80    # chromatic colors: minimum saturation
VAL_MIN = 60    # chromatic colors: minimum brightness

# name -> list of (h_lo, h_hi) inclusive hue bands
HUE_BANDS = {
    'red': [(0, 9), (170, 179)],
    'orange': [(10, 21)],
    'yellow': [(22, 35)],
    'green': [(36, 85)],
    'blue': [(90, 130)],
    'purple': [(131, 169)],
}
ACHROMATIC = ('white', 'black')
COLOR_NAMES = tuple(HUE_BANDS) + ACHROMATIC


def color_mask(bgr, name):
    """Boolean mask of pixels in bgr that match the named color."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    if name == 'white':
        return (s < 40) & (v > 180)
    if name == 'black':
        return v < 60
    if name not in HUE_BANDS:
        raise ValueError(f'unknown color {name!r}; choose from {COLOR_NAMES}')
    m = np.zeros(h.shape, dtype=bool)
    for lo, hi in HUE_BANDS[name]:
        m |= (h >= lo) & (h <= hi)
    return m & (s >= SAT_MIN) & (v >= VAL_MIN)


def color_fraction(bgr, name):
    """Fraction (0..1) of pixels in the crop that match the named color."""
    if bgr is None or bgr.size == 0:
        return 0.0
    return float(color_mask(bgr, name).mean())


def classify(bgr):
    """Return (name, fraction) of the dominant color in the crop."""
    fracs = {n: color_fraction(bgr, n) for n in COLOR_NAMES}
    name = max(fracs, key=fracs.get)
    return name, fracs[name]


def central_crop(frame, x1, y1, x2, y2, keep=0.6):
    """Central `keep` fraction of a box, clipped to the frame. Trims background
    at the edges and keeps mostly the die's top/front faces."""
    h, w = frame.shape[:2]
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    hw, hh = (x2 - x1) * keep / 2.0, (y2 - y1) * keep / 2.0
    return frame[max(0, int(cy - hh)):min(h, int(cy + hh) + 1),
                 max(0, int(cx - hw)):min(w, int(cx + hw) + 1)]
