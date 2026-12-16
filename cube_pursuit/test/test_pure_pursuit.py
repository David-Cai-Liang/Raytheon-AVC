import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from cube_pursuit.pure_pursuit import (  # noqa: E402
    PursuitParams, optical_to_vehicle, pure_pursuit_steer, target_speed,
    pixel_to_optical, range_from_size)

P = PursuitParams()


def test_straight_ahead_zero_steer():
    d, _ = pure_pursuit_steer(3.0, 0.0, P)
    assert abs(d) < 1e-9


def test_left_target_steers_left_right_target_right():
    assert pure_pursuit_steer(2.0, 0.5, P)[0] > 0
    assert pure_pursuit_steer(2.0, -0.5, P)[0] < 0


def test_symmetry():
    assert math.isclose(pure_pursuit_steer(2.0, 0.4, P)[0],
                        -pure_pursuit_steer(2.0, -0.4, P)[0])


def test_steer_matches_closed_form_inside_lookahead():
    gx, gy = 1.0, 0.3
    d, pt = pure_pursuit_steer(gx, gy, P, speed=3.0)
    ld2 = gx * gx + gy * gy
    assert pt == (gx, gy)
    assert math.isclose(d, math.atan(P.wheelbase * 2 * gy / ld2))


def test_goal_clipped_to_lookahead_on_line():
    _, (lx, ly) = pure_pursuit_steer(10.0, 5.0, P, speed=1.0)  # Ld = 0.5
    assert math.isclose(math.hypot(lx, ly), 0.5)
    assert math.isclose(ly / lx, 0.5)


def test_steer_saturates():
    d, _ = pure_pursuit_steer(0.05, 1.0, P)
    assert d == P.max_steer


def test_frame_conversion():
    # cube 1 m right, 2 m ahead in camera -> y negative (right) in vehicle frame
    x, y = optical_to_vehicle(1.0, 2.0, cam_x=0.25)
    assert math.isclose(x, 2.25) and math.isclose(y, -1.0)


def test_speed_stops_inside_stop_distance():
    assert target_speed(P.stop_distance - 0.01, 0.0, P) == 0.0
    assert target_speed(P.stop_distance, 0.0, P) == 0.0


def test_speed_bounds_and_turn_slowdown():
    assert target_speed(10.0, 0.0, P) == P.max_speed
    assert target_speed(10.0, P.max_steer, P) < P.max_speed
    assert target_speed(P.stop_distance + 0.05, 0.0, P) >= P.min_speed


def test_back_projection_and_range():
    x, y, z = pixel_to_optical(420, 240, 2.0, 600, 600, 320, 240)
    assert math.isclose(x, 0.3333333, rel_tol=1e-4) and y == 0 and z == 2.0
    assert math.isclose(range_from_size(15, 0.05, 600), 2.0)


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
