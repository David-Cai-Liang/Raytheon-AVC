"""ROS-free pure pursuit math for chasing a single target point.

Frame convention (vehicle / rear-axle frame, REP-103):
    x forward, y left, origin at the rear axle.
Camera optical frame: z forward, x right, y down.
"""
import math
from dataclasses import dataclass


@dataclass
class PursuitParams:
    wheelbase: float = 0.3302      # m, RoboRacer 1/10 scale
    max_steer: float = 0.4189      # rad (~24 deg)
    lookahead_min: float = 0.5     # m
    lookahead_max: float = 2.0     # m
    lookahead_gain: float = 0.5    # s, Ld = gain * speed, clamped
    stop_distance: float = 0.5     # m, stop when target is this close (from rear axle)
    max_speed: float = 1.5         # m/s
    min_speed: float = 0.4         # m/s, floor while still approaching
    speed_kp: float = 1.0          # 1/s, speed = kp * (dist - stop_distance)
    curve_slowdown: float = 0.6    # 0..1, fraction of speed removed at full lock


def optical_to_vehicle(x_opt, z_opt, cam_x=0.0, cam_y=0.0):
    """Camera optical (x right, z forward) -> vehicle (x forward, y left).

    cam_x / cam_y: camera position in the vehicle frame (m).
    Planar only: camera pitch is assumed small (depth is a slant range, the
    height difference between camera and cube is ignored).
    """
    return z_opt + cam_x, -x_opt + cam_y


def lookahead_distance(speed, p: PursuitParams):
    return min(max(p.lookahead_gain * speed, p.lookahead_min), p.lookahead_max)


def pure_pursuit_steer(gx, gy, p: PursuitParams, speed=None):
    """Return (steering_angle, lookahead_point) toward the target (gx, gy).

    The path is the straight segment rear-axle -> target. If the target is
    farther than the lookahead distance, the goal point is the point on that
    segment at distance Ld; otherwise the target itself is the goal.
        curvature = 2 * y_goal / Ld_actual^2
        delta     = atan(wheelbase * curvature)
    """
    dist = math.hypot(gx, gy)
    if dist < 1e-6:
        return 0.0, (gx, gy)
    ld = lookahead_distance(speed if speed is not None else p.max_speed, p)
    if dist > ld:
        s = ld / dist
        lx, ly = gx * s, gy * s
        ld_actual = ld
    else:
        lx, ly = gx, gy
        ld_actual = dist
    curvature = 2.0 * ly / (ld_actual ** 2)
    delta = math.atan(p.wheelbase * curvature)
    delta = max(-p.max_steer, min(p.max_steer, delta))
    return delta, (lx, ly)


def target_speed(dist, steer, p: PursuitParams):
    """Proportional approach speed, slowed in tight turns, 0 inside stop_distance."""
    err = dist - p.stop_distance
    if err <= 0.0:
        return 0.0
    v = min(p.max_speed, max(p.min_speed, p.speed_kp * err))
    scale = 1.0 - p.curve_slowdown * min(1.0, abs(steer) / p.max_steer)
    return v * scale


def pixel_to_optical(u, v, depth, fx, fy, cx, cy):
    """Back-project a pixel with metric depth (z) to the camera optical frame."""
    return (u - cx) * depth / fx, (v - cy) * depth / fy, depth


def range_from_size(pixel_size, real_size, fx):
    """Pinhole range estimate from apparent size (used when no depth stream)."""
    return fx * real_size / max(pixel_size, 1e-6)
