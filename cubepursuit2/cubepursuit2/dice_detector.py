"""Color-based dice / cone detector that localizes detections in the SLAM map.

Pipeline: HSV threshold per color -> contours -> shape filter -> range from the
known object height (pinhole model) -> depth-image cross-check -> back-project
into the camera optical frame -> TF into `map` -> merge into landmarks ->
confirm (multi-frame + depth).

A landmark is only published once it has been
  1. seen in `confirm_hits` separate frames, at least `confirm_interval_s`
     apart (so a single frame of the same blob is not counted five times), and
  2. backed by the depth image in at least `depth_min_hits` of those counted
     sightings: the measured depth inside the detection box must agree with the
     range predicted from the object's known size. Flat floor shadows, wall
     patches and tape do not.
Unconfirmed landmarks that are not re-observed for `prune_s` are discarded.

The depth image must be registered to the color image (same frame and
intrinsics, e.g. RealSense `aligned_depth_to_color`). If its resolution differs
from the color image the box is scaled automatically.

Topics
  in : <image_topic>, <info_topic>, <depth_topic>,
       /target_color (std_msgs/String)
  out: /dice_detector/image_annotated  annotated camera image ('?' = unconfirmed)
       /dice_detector/markers          MarkerArray of CONFIRMED landmarks in `map`
       /dice_detector/detections       JSON summary (std_msgs/String)

The HSV ranges are tuned for the simulator. On the real car, swap this for the
Akida/YOLO model and keep the same output topics.
"""
import json
import math

import cv2
from cv_bridge import CvBridge
from geometry_msgs.msg import PointStamped
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CameraInfo, Image
from std_msgs.msg import String
import tf2_ros
from tf2_geometry_msgs import do_transform_point
from visualization_msgs.msg import Marker, MarkerArray

DIE_SIZE = 6 * 0.0254
CONE_HEIGHT = 0.45

# OpenCV HSV (H 0-179). Saturation separates cones from cardboard boxes and
# is mostly lighting-invariant.
COLOR_RANGES = {
    'red': [((0, 150, 60), (6, 255, 255)), ((172, 150, 60), (179, 255, 255))],
    'yellow': [((20, 150, 100), (35, 255, 255))],
    'blue': [((100, 150, 50), (130, 255, 255))],
    'black': [((0, 0, 0), (179, 255, 40))],
    'cone': [((8, 190, 120), (18, 255, 255))],
}
DICE = ('blue', 'red', 'yellow', 'black')
DRAW_BGR = {'red': (0, 0, 255), 'yellow': (0, 220, 255), 'blue': (255, 80, 0),
            'black': (200, 200, 200), 'cone': (0, 140, 255)}
MARKER_RGB = {'red': (1.0, 0.1, 0.1), 'yellow': (1.0, 0.9, 0.0),
              'blue': (0.1, 0.3, 1.0), 'black': (0.15, 0.15, 0.15),
              'cone': (1.0, 0.5, 0.0)}


def parse_target(text):
    """Pull a dice color out of free text, e.g. 'Retrieve the blue box'."""
    words = text.lower().replace(',', ' ').replace('.', ' ').split()
    for word in words:
        if word in DICE:
            return word
    return ''


def stamp_sec(stamp):
    return Time.from_msg(stamp).nanoseconds * 1e-9


class DiceDetector(Node):

    def __init__(self):
        super().__init__('dice_detector')
        self.map_frame = self.declare_parameter('map_frame', 'map').value
        self.min_area = self.declare_parameter('min_area_px', 60).value
        self.max_range = self.declare_parameter('max_range_m', 6.0).value
        self.merge_radius = self.declare_parameter('merge_radius_m', 0.6).value
        self.target = parse_target(self.declare_parameter('target_color', '').value)

        # Multi-frame confirmation.
        self.confirm_hits = self.declare_parameter('confirm_hits', 3).value
        self.confirm_interval = self.declare_parameter('confirm_interval_s', 0.3).value
        self.prune_s = self.declare_parameter('prune_s', 5.0).value

        # Depth verification.
        depth_topic = self.declare_parameter(
            'depth_topic', '/camera/camera/aligned_depth_to_color/image_raw').value
        self.depth_verify = self.declare_parameter('depth_verify', True).value
        self.depth_min_hits = self.declare_parameter('depth_min_hits', 2).value
        self.depth_tol = self.declare_parameter('depth_tol_m', 0.15).value
        self.depth_tol_rel = self.declare_parameter('depth_tol_rel', 0.10).value
        self.max_depth_skew = self.declare_parameter('max_depth_skew_s', 0.3).value
        self.min_valid_frac = self.declare_parameter('min_valid_frac', 0.3).value
        # Scale for 16UC1 depth (RealSense: millimetres -> 0.001). 32FC1 is
        # assumed to already be metres.
        self.depth_scale = self.declare_parameter('depth_scale', 0.001).value
        # Use the measured depth (instead of the pinhole estimate) as the range
        # when the check passes. More accurate localization.
        self.use_depth_range = self.declare_parameter('use_depth_range', True).value

        # Camera inputs. Override if your driver uses other names, e.g. RealSense:
        #   -p image_topic:=/camera/camera/color/image_raw
        #   -p info_topic:=/camera/camera/color/camera_info
        image_topic = self.declare_parameter('image_topic', '/camera/camera/color/image_raw').value
        info_topic = self.declare_parameter('info_topic', '/camera/camera/color/camera_info').value
        self.image_topic, self.info_topic = image_topic, info_topic
        self.depth_topic = depth_topic
        self.got_image = self.got_info = False

        self.bridge = CvBridge()
        self.fx = self.fy = self.cx = self.cy = None
        self.depth = None  # (stamp_sec, float32 metres array)
        # color -> list of dicts: x, y, n (observations, for averaging),
        # hits (time-gated sightings), depth (hits backed by the depth image),
        # counted/seen (timestamps), confirmed (latched).
        self.landmarks = {c: [] for c in COLOR_RANGES}
        self.kernel = np.ones((5, 5), np.uint8)

        self.tf_buffer = tf2_ros.Buffer()
        self.tf_listener = tf2_ros.TransformListener(self.tf_buffer, self)

        self.create_subscription(CameraInfo, info_topic, self.info_cb,
                                 qos_profile_sensor_data)
        self.create_subscription(Image, image_topic, self.image_cb,
                                 qos_profile_sensor_data)
        self.create_subscription(Image, depth_topic, self.depth_cb,
                                 qos_profile_sensor_data)
        self.create_subscription(String, '/target_color', self.target_cb, 10)
        self.image_pub = self.create_publisher(Image, '/dice_detector/image_annotated', 5)
        self.marker_pub = self.create_publisher(MarkerArray, '/dice_detector/markers', 5)
        self.json_pub = self.create_publisher(String, '/dice_detector/detections', 10)
        self.create_timer(5.0, self.watchdog)
        self.get_logger().info(
            f'Dice detector up; target="{self.target or "none"}", '
            f'confirm={self.confirm_hits} frames, '
            f'depth={"on (" + depth_topic + ")" if self.depth_verify else "off"}')

    def info_cb(self, msg):
        self.got_info = True
        self.fx, self.fy, self.cx, self.cy = msg.k[0], msg.k[4], msg.k[2], msg.k[5]

    def watchdog(self):
        """Name whichever input is silent; the image callback exits quietly without them."""
        if not self.got_image:
            self.get_logger().warn(f'No image received on {self.image_topic}')
        if not self.got_info:
            self.get_logger().warn(f'No CameraInfo received on {self.info_topic}; '
                                   'no annotated image can be published without it')
        if self.depth_verify and self.depth is None:
            self.get_logger().warn(f'No depth image received on {self.depth_topic}; '
                                   'nothing can be confirmed')

    def depth_cb(self, msg):
        try:
            arr = self.bridge.imgmsg_to_cv2(msg, 'passthrough')
        except Exception as exc:  # cv_bridge raises CvBridgeError
            self.get_logger().warn(f'Cannot decode depth image: {exc}',
                                   throttle_duration_sec=10.0)
            return
        if arr.dtype == np.uint16:
            arr = arr.astype(np.float32) * self.depth_scale
        else:
            arr = arr.astype(np.float32)
        self.depth = (stamp_sec(msg.header.stamp), arr)

    def target_cb(self, msg):
        target = parse_target(msg.data)
        if target:
            self.target = target
            self.get_logger().info(f'Leader intent "{msg.data}" -> target {target}')
        else:
            self.get_logger().warn(f'No dice color found in "{msg.data}"')

    def detect(self, bgr):
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        height, width = hsv.shape[:2]
        found = []
        for color, ranges in COLOR_RANGES.items():
            mask = np.zeros((height, width), np.uint8)
            for lo, hi in ranges:
                mask |= cv2.inRange(hsv, np.array(lo), np.array(hi))
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self.kernel)
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self.kernel)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for contour in contours:
                area = cv2.contourArea(contour)
                if area < self.min_area:
                    continue
                x, y, w, h = cv2.boundingRect(contour)
                # Dice are solid blobs; rejects L-shaped corners of the blue tape.
                if color != 'cone' and area / float(w * h) < 0.6:
                    continue
                # Partially visible objects give bad range estimates.
                if x <= 2 or y <= 2 or x + w >= width - 2 or y + h >= height - 2:
                    continue
                aspect = h / float(w)
                if color == 'cone':
                    if not 0.9 <= aspect <= 4.0:
                        continue
                elif not 0.5 <= aspect <= 1.8:  # dice; rejects tape strips
                    continue
                found.append((color, x, y, w, h))
        return found

    def depth_check(self, x, y, w, h, rng, t_img, img_shape):
        """Compare measured depth in the box with the size-based range `rng`.

        Returns (ok, measured_m). ok is True when the median depth over the
        central half of the box matches `rng`, False when it disagrees, and
        None when it cannot be judged (no depth frame, stale frame, or too few
        valid pixels, e.g. a black surface that returned no stereo/IR depth).
        None is never counted as a confirmation.
        """
        if self.depth is None:
            return None, None
        t_depth, d = self.depth
        if abs(t_depth - t_img) > self.max_depth_skew:
            return None, None
        # Depth may have a different resolution than the color image.
        sy = d.shape[0] / float(img_shape[0])
        sx = d.shape[1] / float(img_shape[1])
        x0, x1 = int((x + 0.25 * w) * sx), int((x + 0.75 * w) * sx)
        y0, y1 = int((y + 0.25 * h) * sy), int((y + 0.75 * h) * sy)
        patch = d[y0:max(y1, y0 + 1), x0:max(x1, x0 + 1)]
        if patch.size == 0:
            return None, None
        valid = patch[np.isfinite(patch) & (patch > 0.1) & (patch < 10.0)]
        if valid.size < self.min_valid_frac * patch.size:
            return None, None
        measured = float(np.median(valid))
        tol = self.depth_tol + self.depth_tol_rel * rng
        # bool() because fy comes from a numpy array, making this a numpy bool
        # that json.dumps rejects.
        return bool(abs(measured - rng) <= tol), measured

    def to_map(self, header, u, v, rng):
        x_opt = (u - self.cx) * rng / self.fx
        y_opt = (v - self.cy) * rng / self.fy
        point = PointStamped()
        point.header = header
        point.point.x, point.point.y, point.point.z = x_opt, y_opt, rng
        for stamp in (Time.from_msg(header.stamp), Time()):
            try:
                tf = self.tf_buffer.lookup_transform(self.map_frame, header.frame_id, stamp)
                return do_transform_point(point, tf).point
            except tf2_ros.TransformException:
                continue
        return None

    def add_landmark(self, color, x, y, t, depth_ok):
        """Merge an observation; returns the landmark (confirmed or pending)."""
        lm = None
        for cand in self.landmarks[color]:
            if math.hypot(cand['x'] - x, cand['y'] - y) < self.merge_radius:
                n = min(cand['n'], 20)
                cand['x'] = (cand['x'] * n + x) / (n + 1)
                cand['y'] = (cand['y'] * n + y) / (n + 1)
                cand['n'] += 1
                lm = cand
                break
        if lm is None:
            lm = {'x': x, 'y': y, 'n': 1, 'hits': 0, 'depth': 0,
                  'counted': -math.inf, 'seen': t, 'confirmed': False}
            self.landmarks[color].append(lm)
        lm['seen'] = t

        # Only count a sighting once per confirm_interval so that consecutive
        # frames of the same view are not treated as independent evidence.
        if t - lm['counted'] < self.confirm_interval:
            return lm
        lm['counted'] = t
        lm['hits'] += 1
        if lm['confirmed']:
            return lm

        if self.depth_verify and depth_ok:
            lm['depth'] += 1
        depth_enough = not self.depth_verify or lm['depth'] >= self.depth_min_hits
        if lm['hits'] >= self.confirm_hits and depth_enough:
            lm['confirmed'] = True
            label = 'TARGET ' if color == self.target else ''
            self.get_logger().info(
                f'Confirmed {label}{color} at ({lm["x"]:.2f}, {lm["y"]:.2f}) in '
                f'{self.map_frame} ({lm["hits"]} sightings, {lm["depth"]} depth)')
        return lm

    def prune(self, t):
        """Drop unconfirmed landmarks that were not re-observed recently."""
        for color, lms in self.landmarks.items():
            self.landmarks[color] = [
                lm for lm in lms if lm['confirmed'] or t - lm['seen'] <= self.prune_s]

    def image_cb(self, msg):
        self.got_image = True
        if self.fx is None:
            return
        t = stamp_sec(msg.header.stamp)
        bgr = self.bridge.imgmsg_to_cv2(msg, 'bgr8')
        visible = []
        for color, x, y, w, h in self.detect(bgr):
            real_h = CONE_HEIGHT if color == 'cone' else DIE_SIZE
            rng = self.fy * real_h / h
            confirmed = False
            depth_ok = None
            if rng <= self.max_range:
                depth_ok, measured = self.depth_check(x, y, w, h, rng, t, bgr.shape)
                if self.use_depth_range and depth_ok:
                    rng = measured
                p = self.to_map(msg.header, x + w / 2, y + h / 2, rng)
                if p is not None:
                    confirmed = self.add_landmark(color, p.x, p.y, t, depth_ok)['confirmed']
            is_target = color == self.target
            cv2.rectangle(bgr, (x, y), (x + w, y + h), DRAW_BGR[color], 4 if is_target else 2)
            cv2.putText(bgr, f'{"TARGET " if is_target else ""}{color} {rng:.1f}m'
                             f'{"" if confirmed else " ?"}',
                        (x, max(12, y - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        DRAW_BGR[color], 2 if is_target else 1)
            visible.append({'color': color, 'bbox': [x, y, w, h], 'range_m': round(rng, 2),
                            'depth_ok': depth_ok, 'confirmed': confirmed})
        self.prune(t)

        cv2.putText(bgr, f'target: {self.target or "none"}', (10, 22),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        out = self.bridge.cv2_to_imgmsg(bgr, 'bgr8')
        out.header = msg.header
        self.image_pub.publish(out)
        self.publish_markers(msg.header.stamp)
        self.json_pub.publish(String(data=json.dumps({
            'target': self.target,
            'visible': visible,
            'landmarks': [{'color': c, 'x': round(lm['x'], 2), 'y': round(lm['y'], 2),
                           'hits': lm['hits'], 'depth_hits': lm['depth']}
                          for c, lms in self.landmarks.items() for lm in lms
                          if lm['confirmed']],
            'pending': [{'color': c, 'x': round(lm['x'], 2), 'y': round(lm['y'], 2),
                         'hits': lm['hits'], 'depth_hits': lm['depth']}
                        for c, lms in self.landmarks.items() for lm in lms
                        if not lm['confirmed']],
        })))

    def publish_markers(self, stamp):
        markers = MarkerArray()
        # Pruning shifts indices, so wipe the old set before republishing.
        clear = Marker()
        clear.action = Marker.DELETEALL
        markers.markers.append(clear)
        idx = 0
        for color, lms in self.landmarks.items():
            for lm in lms:
                if not lm['confirmed']:
                    continue
                x, y, hits = lm['x'], lm['y'], lm['hits']
                is_target = color == self.target
                body = Marker()
                body.header.frame_id = self.map_frame
                body.header.stamp = stamp
                body.ns, body.id = 'objects', idx
                if color == 'cone':
                    body.type = Marker.CYLINDER
                    body.scale.x = body.scale.y = 0.25
                    body.scale.z = CONE_HEIGHT
                else:
                    body.type = Marker.CUBE
                    body.scale.x = body.scale.y = body.scale.z = DIE_SIZE * (3 if is_target else 2)
                body.pose.position.x, body.pose.position.y = x, y
                body.pose.position.z = body.scale.z / 2
                body.pose.orientation.w = 1.0
                body.color.r, body.color.g, body.color.b = MARKER_RGB[color]
                body.color.a = 1.0

                text = Marker()
                text.header = body.header
                text.ns, text.id = 'labels', idx
                text.type = Marker.TEXT_VIEW_FACING
                text.pose.position.x, text.pose.position.y = x, y
                text.pose.position.z = body.scale.z + 0.25
                text.pose.orientation.w = 1.0
                text.scale.z = 0.25
                text.color.r = text.color.g = text.color.b = text.color.a = 1.0
                text.text = f'{"TARGET " if is_target else ""}{color} ({hits})'
                markers.markers += [body, text]
                idx += 1
        self.marker_pub.publish(markers)


def main(args=None):
    rclpy.init(args=args)
    node = DiceDetector()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()