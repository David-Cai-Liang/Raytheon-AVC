import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from cube_pursuit.color import central_crop, classify, color_fraction  # noqa: E402

BGR = {'red': (0, 0, 220), 'orange': (0, 140, 255), 'yellow': (0, 230, 230),
       'green': (0, 200, 0), 'blue': (220, 0, 0), 'purple': (200, 0, 150),
       'white': (240, 240, 240), 'black': (10, 10, 10)}


def patch(color, n=20):
    return np.full((n, n, 3), BGR[color], np.uint8)


def test_classify_each_color():
    for name in BGR:
        got, frac = classify(patch(name))
        assert got == name and frac > 0.99, (name, got)


def test_fraction_rejects_other_colors():
    assert color_fraction(patch('red'), 'blue') == 0.0
    assert color_fraction(patch('yellow'), 'orange') == 0.0


def test_pips_do_not_break_white_die():
    img = patch('white', 40)
    img[10:14, 10:14] = BGR['black']          # a pip
    assert color_fraction(img, 'white') > 0.9


def test_central_crop_ignores_background_edges():
    frame = np.zeros((100, 100, 3), np.uint8)
    frame[:] = BGR['green']
    frame[40:60, 40:60] = BGR['red']
    crop = central_crop(frame, 30, 30, 70, 70, keep=0.5)
    assert color_fraction(crop, 'red') > 0.9


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
