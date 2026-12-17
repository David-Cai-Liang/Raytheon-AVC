#!/usr/bin/env python3
"""YOLO yellow-cube detector + pure pursuit controller for RoboRacer (ROS 2).

Pipeline: color image -> YOLO -> best "cube" box -> 3D point (depth image, or
pinhole size estimate if no depth) -> vehicle frame -> pure pursuit ->
AckermannDriveStamped on /drive.
"""
import math
import random
import time

import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Image, CameraInfo, LaserScan
from ackermann_msgs.msg import AckermannDriveStamped
from geometry_msgs.msg import PointStamped
from cv_bridge import CvBridge

from cube_pursuit.pure_pursuit import (
    PursuitParams, optical_to_vehicle, pure_pursuit_steer, target_speed,
    pixel_to_optical, range_from_size,
)
from cube_pursuit.color import COLOR_NAMES, central_crop, classify, color_fraction


class CubePursuit(Node):
    def __init__(self):
        super().__init__('cube_pursuit')
        d = self.declare_parameter
        # --- perception ---
        d('model_path', 'yellow_cube.pt')
        d('target_class', -1)            # -1 = accept any class (single-class model)
        d('conf', 0.5)
        d('imgsz', 640)
        d('device', '')                  # '' = auto, 'cuda:0' on Jetson
        d('image_topic', '/camera/color/image_raw')
        d('depth_topic', '/camera/aligned_depth_to_color/image_raw')  # '' = size-based range
        d('camera_info_topic', '/camera/color/camera_info')
        d('target_color', '')            # '' = any; else e.g. 'red' or 'red,blue'
        d('color_min_fraction', 0.25)    # min share of box pixels matching the color
        d('color_crop', 0.6)             # central fraction of the box that is checked
        d('cube_size', 0.05)             # m, cube edge length (for size-based range)
        d('depth_scale', 0.001)          # 16UC1 mm -> m (ignored for 32FC1)
        d('publish_debug', True)
        # --- camera mounting in the vehicle (rear-axle) frame ---
        d('cam_x', 0.25)                 # m forward of rear axle
        d('cam_y', 0.0)                  # m left of centerline
        # --- control ---
        d('drive_topic', '/drive')
        d('wheelbase', 0.3302)
        d('max_steer', 0.4189)
        d('lookahead_min', 0.5)
        d('lookahead_max', 2.0)
        d('lookahead_gain', 0.5)
        d('stop_distance', 0.6)
        d('max_speed', 1.5)
        d('min_speed', 0.4)
        d('speed_kp', 1.0)
        d('curve_slowdown', 0.6)
        d('lost_timeout', 0.5)           # s without detection -> stop
        d('smoothing', 0.5)              # EMA weight on newest target (1 = none)
        # --- random search when the cube is lost ---
        d('search_enabled', True)
        d('search_delay', 1.5)           # s without detection before searching starts
        d('search_speed', 0.4)           # m/s while searching
        d('search_timeout', 0.0)         # s of searching before giving up (0 = search forever)
        d('search_turn_min', 2.0)        # s, each random arc lasts between these
        d('search_turn_max', 4.0)
        d('scan_topic', '/scan')         # LaserScan for obstacle avoidance; '' = search blind
        d('obstacle_distance', 0.6)      # m, back up when something is closer than this
        d('obstacle_half_fov', 35.0)     # deg, half-width of the front/rear check cone
        d('backup_time', 1.0)            # s of reversing after an obstacle
        # --- arrival: cube directly in front -> park (stop pursuing AND searching) ---
        d('arrive_margin', 0.1)          # m beyond stop_distance that counts as arrived
        d('arrive_angle', 10.0)          # deg, max bearing of the cube to count as "in front"
        d('release_margin', 0.3)         # m beyond stop_distance before it counts as left
        d('release_angle', 25.0)         # deg, bearing at which it counts as left
        d('park_clear_distance', 1.0)    # m; parked + cube out of view: front clear beyond this = cube gone
        d('park_gone_delay', 2.0)        # s the front must stay clear before searching resumes
        d('near_lost_margin', 0.4)       # m beyond stop_distance: losing the cube closer than this = it is right in front
        d('near_lost_angle', 20.0)       # deg: ...if its last bearing was within this
        d('near_lost_delay', 0.25)       # s without detection before assuming it is parked in front

        g = lambda n: self.get_parameter(n).value
        self.p = PursuitParams(
            wheelbase=g('wheelbase'), max_steer=g('max_steer'),
            lookahead_min=g('lookahead_min'), lookahead_max=g('lookahead_max'),
            lookahead_gain=g('lookahead_gain'), stop_distance=g('stop_distance'),
            max_speed=g('max_speed'), min_speed=g('min_speed'),
            speed_kp=g('speed_kp'), curve_slowdown=g('curve_slowdown'))
        self.cam_x, self.cam_y = g('cam_x'), g('cam_y')
        self.cube_size, self.depth_scale = g('cube_size'), g('depth_scale')
        self.conf, self.imgsz, self.device = g('conf'), g('imgsz'), g('device')
        self.target_class = g('target_class')
        self.lost_timeout, self.alpha = g('lost_timeout'), g('smoothing')
        self.publish_debug = g('publish_debug')
        self.colors = [c.strip().lower() for c in str(g('target_color')).split(',') if c.strip()]
        bad = [c for c in self.colors if c not in COLOR_NAMES]
        if bad:
            raise ValueError(f'unknown target_color {bad}; choose from {COLOR_NAMES}')
        self.color_min, self.color_crop = g('color_min_fraction'), g('color_crop')
        self.search_enabled = g('search_enabled')
        self.search_delay, self.search_speed = g('search_delay'), g('search_speed')
        self.search_timeout = g('search_timeout')
        self.turn_min, self.turn_max = g('search_turn_min'), g('search_turn_max')
        self.obs_dist, self.obs_fov = g('obstacle_distance'), g('obstacle_half_fov')
        self.backup_time = g('backup_time')
        self.use_scan = bool(g('scan_topic'))
        self.arrive_margin = g('arrive_margin')
        self.arrive_angle = math.radians(g('arrive_angle'))
        self.release_margin = g('release_margin')
        self.release_angle = math.radians(g('release_angle'))
        self.park_clear, self.park_gone_delay = g('park_clear_distance'), g('park_gone_delay')
        self.near_margin = g('near_lost_margin')
        self.near_angle = math.radians(g('near_lost_angle'))
        self.near_delay = g('near_lost_delay')

        from ultralytics import YOLO  # imported late so the node fails with a clear error
        self.model = YOLO(g('model_path'))

        self.bridge = CvBridge()
        self.K = None                    # fx, fy, cx, cy
        self.depth = None
        self.goal = None                 # smoothed (x, y) in vehicle frame
        self.last_seen = time.monotonic()   # search starts search_delay after startup too
        self.last_speed = 0.0
        # search state
        self.arrived = False             # cube directly in front: parked, no search
        self.clear_since = None          # when the lidar front cone became clear (parked)
        self.assumed = False             # parked because the cube vanished up close (a guess)
        self.last_dist = None            # range / bearing of the most recent detection
        self.last_bearing = 0.0
        self.backing = False             # reversing from an obstacle
        self.searching = False
        self.search_started = None
        self.search_dir = 1              # +1 = steer left, -1 = steer right
        self.search_steer = 0.0
        self.search_until = 0.0
        self.backup_until = 0.0
        self.last_side = 1               # side (+1 left) where the cube was last seen
        self.front_min = float('inf')
        self.rear_min = float('inf')
        self.scan_stamp = 0.0

        self.create_subscription(CameraInfo, g('camera_info_topic'), self.on_info, 10)
        self.use_depth = bool(g('depth_topic'))
        if self.use_depth:
            self.create_subscription(Image, g('depth_topic'), self.on_depth,
                                     qos_profile_sensor_data)
        self.create_subscription(Image, g('image_topic'), self.on_image,
                                 qos_profile_sensor_data)
        if self.use_scan:
            self.create_subscription(LaserScan, g('scan_topic'), self.on_scan,
                                     qos_profile_sensor_data)
        elif self.search_enabled:
            self.get_logger().warn('scan_topic is empty: searching WITHOUT obstacle avoidance')
        self.drive_pub = self.create_publisher(AckermannDriveStamped, g('drive_topic'), 10)
        self.goal_pub = self.create_publisher(PointStamped, 'cube_pursuit/goal', 10)
        self.dbg_pub = self.create_publisher(Image, 'cube_pursuit/debug', 1)
        self.create_timer(0.05, self.watchdog)   # 20 Hz safety stop
        self.get_logger().info('cube_pursuit ready')

    # ---------------- callbacks ----------------
    def on_info(self, msg):
        k = msg.k
        self.K = (k[0], k[4], k[2], k[5])

    def on_depth(self, msg):
        img = self.bridge.imgmsg_to_cv2(msg, desired_encoding='passthrough')
        img = img.astype(np.float32)
        if msg.encoding != '32FC1':
            img *= self.depth_scale
        self.depth = img

    def on_scan(self, msg):
        r = np.asarray(msg.ranges, dtype=np.float32)
        ang = msg.angle_min + np.arange(r.size) * msg.angle_increment
        ok = np.isfinite(r) & (r > max(msg.range_min, 0.05)) & (r < msg.range_max)
        half = math.radians(self.obs_fov)

        def cone_min(center):
            diff = np.abs(np.arctan2(np.sin(ang - center), np.cos(ang - center)))
            sel = ok & (diff <= half)
            return float(r[sel].min()) if sel.any() else float('inf')

        self.front_min, self.rear_min = cone_min(0.0), cone_min(math.pi)
        self.scan_stamp = time.monotonic()

    def on_image(self, msg):
        if self.K is None:
            return
        frame = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
        res = self.model.predict(frame, conf=self.conf, imgsz=self.imgsz,
                                 device=self.device or None, verbose=False)[0]
        best = self.pick_best(res, frame)
        self.get_logger().info(
            f'yolo boxes={0 if res.boxes is None else len(res.boxes)} '
            f'picked={best is not None} searching={self.searching}',
            throttle_duration_sec=1.0)
        if best is None:
            if self.publish_debug:
                self.debug_none(res.plot(), msg.header)
            return
        x1, y1, x2, y2, conf = best
        pt = self.locate(x1, y1, x2, y2)
        if pt is None:
            if self.publish_debug:
                self.debug_none(res.plot(), msg.header)
            return
        gx, gy = optical_to_vehicle(pt[0], pt[2], self.cam_x, self.cam_y)
        if self.goal is None:
            self.goal = (gx, gy)
        else:
            a = self.alpha
            self.goal = (a * gx + (1 - a) * self.goal[0], a * gy + (1 - a) * self.goal[1])
        self.last_seen = time.monotonic()
        # cube found: leave search mode and remember which side it was on
        if self.searching:
            self.get_logger().info('cube found, search stopped')
        self.searching = False
        self.search_started = None
        self.search_until = self.backup_until = 0.0
        self.backing = False
        if abs(gy) > 0.02:
            self.last_side = 1 if gy > 0 else -1
        self.control(msg.header.stamp)
        if self.publish_debug:
            self.debug(frame, (x1, y1, x2, y2), conf, msg.header)

    # ---------------- perception helpers ----------------
    def color_ok(self, frame, box):
        """True if no color filter is set or the box matches any target color."""
        if not self.colors:
            return True
        crop = central_crop(frame, *box, keep=self.color_crop)
        return any(color_fraction(crop, c) >= self.color_min for c in self.colors)

    def pick_best(self, res, frame):
        if res.boxes is None or len(res.boxes) == 0:
            return None
        best, best_conf = None, -1.0
        for b in res.boxes:
            if self.target_class >= 0 and int(b.cls) != self.target_class:
                continue
            c = float(b.conf)
            if c > best_conf:
                box = [float(v) for v in b.xyxy[0]]
                if not self.color_ok(frame, box):
                    continue
                best_conf = c
                best = (*box, c)
        return best

    def locate(self, x1, y1, x2, y2):
        """Return (x, y, z) of the cube centre in the camera optical frame."""
        fx, fy, cx, cy = self.K
        u, v = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        z = None
        if self.use_depth and self.depth is not None:
            h, w = self.depth.shape
            # central 50% of the box, robust to background pixels at the edges
            bw, bh = (x2 - x1) * 0.25, (y2 - y1) * 0.25
            r = self.depth[max(0, int(v - bh)):min(h, int(v + bh) + 1),
                           max(0, int(u - bw)):min(w, int(u + bw) + 1)]
            r = r[np.isfinite(r) & (r > 0.1)]
            if r.size >= 5:
                z = float(np.median(r)) + self.cube_size / 2.0   # front face -> centre
        if z is None:                       # fallback: pinhole from box height
            z = range_from_size(y2 - y1, self.cube_size, fy)
        return pixel_to_optical(u, v, z, fx, fy, cx, cy)

    # ---------------- control ----------------
    def control(self, stamp):
        gx, gy = self.goal
        dist = math.hypot(gx, gy)
        bearing = math.atan2(gy, gx)
        self.last_dist, self.last_bearing = dist, abs(bearing)
        if self.assumed:                       # parked on a guess: judge again from this real detection
            self.assumed = False
            self.arrived = False
        if self.arrived:                       # leave only when clearly no longer in front
            if (dist > self.p.stop_distance + self.release_margin
                    or abs(bearing) > self.release_angle):
                self.arrived = False
                self.get_logger().info('cube no longer directly in front: pursuing again')
        elif (dist <= self.p.stop_distance + self.arrive_margin
                and abs(bearing) <= self.arrive_angle):
            self.arrived = True
            self.get_logger().info('cube directly in front: parked, search stopped')
        if self.arrived:                       # parked: hold still
            self.last_speed = 0.0
            self.send(0.0, 0.0)
            pm = PointStamped()
            pm.header.stamp, pm.header.frame_id = stamp, 'base_link'
            pm.point.x, pm.point.y = gx, gy
            self.goal_pub.publish(pm)
            return
        steer, (lx, ly) = pure_pursuit_steer(gx, gy, self.p, self.last_speed)
        speed = target_speed(dist, steer, self.p)
        self.last_speed = speed
        self.send(speed, steer if speed > 0.0 else 0.0)
        pm = PointStamped()
        pm.header.stamp, pm.header.frame_id = stamp, 'base_link'
        pm.point.x, pm.point.y = lx, ly
        self.goal_pub.publish(pm)

    def send(self, speed, steer):
        m = AckermannDriveStamped()
        m.header.stamp = self.get_clock().now().to_msg()
        m.header.frame_id = 'base_link'
        m.drive.speed = float(speed)
        m.drive.steering_angle = float(steer)
        self.drive_pub.publish(m)

    def watchdog(self):
        now = time.monotonic()
        lost = now - self.last_seen
        if self.arrived:
            state = 'PARKED'
        elif lost <= self.lost_timeout:
            state = 'PURSUING'
        elif self.searching or (self.search_enabled and lost >= self.search_delay):
            state = 'SEARCHING'
        else:
            state = 'LOST-STOPPED'
        goal = ('none' if self.goal is None else
                f'{math.hypot(*self.goal):.2f}m@{math.degrees(math.atan2(self.goal[1], self.goal[0])):.0f}deg')
        self.get_logger().info(
            f'status={state} since_last_detection={lost:.1f}s goal={goal} '
            f'K={"ok" if self.K is not None else "MISSING"} scan_age={now - self.scan_stamp:.1f}s',
            throttle_duration_sec=1.0)
        if (not self.arrived and self.last_dist is not None and lost > self.near_delay
                and self.last_dist <= self.p.stop_distance + self.near_margin
                and self.last_bearing <= self.near_angle):
            self.arrived = self.assumed = True  # vanished up close, straight ahead: it is in front of us
            self.goal = None                    # next detection starts a fresh estimate
            self.get_logger().info(f'cube lost at {self.last_dist:.2f} m straight ahead: parked, not searching')
        if self.arrived:
            if lost > self.lost_timeout and self.parked_cube_gone(now):
                self.arrived = False           # lidar says nothing is ahead any more
                self.assumed = False
                self.last_dist = None          # forget it, or the park would re-trigger
                self.clear_since = None
                self.get_logger().info('parked, but nothing ahead any more: searching again')
            else:                              # stay parked, even if the cube left the camera view
                self.searching = False
                self.search_started = None
                self.last_speed = 0.0
                self.send(0.0, 0.0)
                return
        if lost <= self.lost_timeout:
            return
        self.last_speed = 0.0
        self.goal = None
        if self.search_enabled and lost >= self.search_delay:
            self.searching = True
            self.search_step(now)
        else:
            self.searching = False
            self.search_started = None
            self.send(0.0, 0.0)

    def parked_cube_gone(self, now):
        """Parked and the cube is out of view. Resume searching only if the lidar
        has seen nothing in front for park_gone_delay; with no lidar, stay parked."""
        if not self.use_scan or now - self.scan_stamp > 0.5:
            self.clear_since = None
            return False
        if self.front_min <= self.park_clear:
            self.clear_since = None
            return False
        if self.clear_since is None:
            self.clear_since = now
        return now - self.clear_since >= self.park_gone_delay

    def search_step(self, now):
        """Random search: drive random arcs, back up from obstacles (needs /scan)."""
        if self.search_started is None:
            self.search_started = now
            self.get_logger().info('cube lost: starting random search')
        if self.search_timeout > 0 and now - self.search_started > self.search_timeout:
            self.get_logger().warn('search timed out, stopped', throttle_duration_sec=5.0)
            self.send(0.0, 0.0)
            return
        if self.use_scan and now - self.scan_stamp > 0.5:
            self.get_logger().warn('no recent /scan data: not searching (stopped)',
                                   throttle_duration_sec=5.0)
            self.send(0.0, 0.0)
            return
        ms = self.p.max_steer
        # reversing away from an obstacle (steer opposite so the heading turns toward search_dir)
        if self.backing:
            clear = self.front_min >= self.obs_dist + 0.2
            if self.rear_min < self.obs_dist:
                self.backing = False
                self.backup_until = 0.0
                self.send(0.0, 0.0)
                return
            if (now >= self.backup_until and clear) or now >= self.backup_until + 2.0:
                self.backing = False           # done: carry on forward below
            else:
                self.send(-self.search_speed, -self.search_dir * ms)
                return
        if self.front_min < self.obs_dist:
            if self.rear_min < self.obs_dist:  # boxed in: wait instead of flip-flopping
                self.get_logger().warn('boxed in by obstacles, waiting', throttle_duration_sec=5.0)
                self.send(0.0, 0.0)
                return
            self.search_dir = random.choice((-1, 1))
            self.backing = True
            self.backup_until = now + self.backup_time
            self.search_until = self.backup_until + random.uniform(self.turn_min, self.turn_max)
            self.search_steer = random.uniform(0.6, 1.0) * ms
            self.send(-self.search_speed, -self.search_dir * ms)
            return
        if now >= self.search_until:                  # pick a new random arc
            if self.search_until == 0.0:              # first arc: toward where it was last seen
                self.search_dir = self.last_side
            else:
                self.search_dir = random.choice((-1, 1))
            self.search_steer = random.uniform(0.6, 1.0) * ms
            self.search_until = now + random.uniform(self.turn_min, self.turn_max)
        self.send(self.search_speed, self.search_dir * self.search_steer)

    def debug(self, frame, box, conf, header):
        import cv2
        x1, y1, x2, y2 = map(int, box)
        name, _ = classify(central_crop(frame, x1, y1, x2, y2, keep=self.color_crop))
        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 255), 2)
        cv2.putText(frame, f'{name} {conf:.2f} d={math.hypot(*self.goal):.2f}m', (x1, max(15, y1 - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
        out = self.bridge.cv2_to_imgmsg(frame, 'bgr8')
        out.header = header
        self.dbg_pub.publish(out)

    def debug_none(self, annotated, header):
        import cv2
        label = 'NO TARGET - SEARCHING' if self.searching else 'NO TARGET'
        if self.arrived:
            label = 'ARRIVED - VIBRATING'
        cv2.putText(annotated, label, (10, 25), cv2.FONT_HERSHEY_SIMPLEX,
                    0.7, (0, 0, 255), 2)
        out = self.bridge.cv2_to_imgmsg(annotated, 'bgr8')
        out.header = header
        self.dbg_pub.publish(out)


def main():
    rclpy.init()
    node = CubePursuit()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.send(0.0, 0.0)
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
