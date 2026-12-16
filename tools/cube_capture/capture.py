#!/usr/bin/env python3
"""Local-only RGB capture and single-object YOLO annotation for RoboRacer."""
import argparse
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from zipfile import ZipFile

import numpy as np

TOPICS = ("/camera/camera/color/image_raw", "/camera/color/image_raw")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")


def rgb_image(msg):
    """Decode only color frames. Respect ROS row padding and channel order."""
    enc = msg.encoding.lower()
    if enc not in ("rgb8", "bgr8", "rgba8", "bgra8"):
        raise ValueError("Expected RGB8/BGR8 color, received " + enc)
    n = 4 if "a" in enc else 3
    w, h = msg.width, msg.height
    if min(w, h) < 1 or msg.step < n * w:
        raise ValueError("Invalid image geometry")
    rows = np.frombuffer(msg.data, dtype=np.uint8).reshape(h, msg.step)
    pixels = rows[:, :n*w].reshape(h, w, n)[:, :, :3]
    return (pixels[:, :, ::-1] if enc.startswith("b") else pixels).copy()


try:
    import cv2
except ImportError:
    cv2 = None
    from PIL import Image


def encode(rgb, preview=False):
    if preview and rgb.shape[1] > 840:
        stride = math.ceil(rgb.shape[1] / 840)
        rgb = rgb[::stride, ::stride]
    if cv2 is not None:
        params = [cv2.IMWRITE_JPEG_QUALITY, 84] if preview else [cv2.IMWRITE_PNG_COMPRESSION, 2]
        ok, data = cv2.imencode(".jpg" if preview else ".png", rgb[:, :, ::-1], params)
        if not ok:
            raise ValueError("Image encoding failed")
        return data.tobytes()
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "JPEG" if preview else "PNG", quality=84)
    return buf.getvalue()


class Frames:
    def __init__(self):
        self.changed = threading.Condition()
        self.frame = None
        self.error = "等待相机彩色图，请检查 ROS 2 驱动和话题"

    def put(self, rgb, topic, stamp_ns):
        with self.changed:
            if self.frame:
                _, old_topic, old_stamp, _ = self.frame
                # Lock to one stream. Never alternate cameras or reuse one timestamp.
                if topic != old_topic or (stamp_ns and stamp_ns <= old_stamp):
                    return
            self.frame = (rgb, topic, stamp_ns, time.monotonic())
            self.error = ""
            self.changed.notify_all()

    def latest(self, after=None, timeout=2.5):
        with self.changed:
            if after is not None:
                ready = self.changed.wait_for(
                    lambda: self.frame and self.frame[3] >= after, timeout)
                if not ready:
                    raise ValueError("没有收到新的彩色帧，未保存。请检查相机。")
            if self.frame is None or time.monotonic() - self.frame[3] > 1.0:
                raise ValueError(self.error or "相机画面已停更，暂停采集")
            return self.frame


def ros_camera(frames, topic, stop):
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from sensor_msgs.msg import Image as RosImage

    rclpy.init(args=[])
    node = rclpy.create_node("cube_rgb_collector_" + secrets.token_hex(3))
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT,
                     durability=DurabilityPolicy.VOLATILE)

    def receive(msg, source):
        try:
            ts = msg.header.stamp
            frames.put(rgb_image(msg), source, ts.sec * 10**9 + ts.nanosec)
        except (ValueError, TypeError) as exc:
            frames.error = str(exc)

    try:
        for source in (TOPICS if topic == "auto" else (topic,)):
            node.create_subscription(RosImage, source, lambda msg, s=source: receive(msg, s), qos)
        while rclpy.ok() and not stop.is_set():
            rclpy.spin_once(node, timeout_sec=0.25)
    except ExternalShutdownException:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


def demo_camera(frames, stop):
    # An explicitly synthetic feed, stored under a different dataset root.
    y, x = np.indices((480, 640))
    base = np.clip(240 - y * 0.055 + x * 0.012, 0, 255).astype(np.uint8)
    base = np.repeat(base[:, :, None], 3, axis=2)
    base[((x-331)/152)**2 + ((y-352)/30)**2 < 1] = [179, 181, 186]
    base[140:348, 218:426] = [39, 43, 48]
    for cx, cy in ((262, 184), (382, 184), (322, 244), (262, 304), (382, 304)):
        base[(x-cx)**2 + (y-cy)**2 < 16**2] = [223, 227, 231]
    while not stop.is_set():
        frames.put(np.roll(base, int(12 * math.sin(time.monotonic())), axis=1),
                   "DEMO", time.time_ns())
        stop.wait(0.08)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + "." + secrets.token_hex(6))
    try:
        with tmp.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def label_text(shot, class_id):
    if shot["label"] is None:
        raise ValueError("仍有照片未标注，请画框或明确选择空背景")
    if shot["label"] == []:
        return ""
    x1, y1, x2, y2 = shot["label"]
    return f"{class_id} {(x1+x2)/2:.8f} {(y1+y2)/2:.8f} {x2-x1:.8f} {y2-y1:.8f}\n"


class Dataset:
    def __init__(self, root, frames, classes, target, demo=False, delay=0.35):
        self.root = Path(root).expanduser().resolve()
        self.frames, self.delay = frames, delay
        self.lock = threading.Lock()
        self.path = self.root / "capture.json"
        self.root.mkdir(parents=True, exist_ok=True)
        self.schema = {"classes": classes, "target": target, "demo": demo}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf8"))
            if self.state["schema"] != self.schema:
                raise ValueError("Dataset schema differs. Reuse the original --classes/--target or change --output.")
            for session in self.state["sessions"].values():
                for shot in session["shots"].values():
                    self.image_path(shot)
        else:
            self.state = {"schema": self.schema, "sessions": {}, "version": 0, "active": ""}
            self.new(self.state, "white_01", "train", 10)
            self.commit(self.state)

    def image_path(self, shot):
        f = (self.root / shot["file"]).resolve()
        if not f.is_relative_to(self.root) or f.suffix != ".png" or not f.is_file():
            raise ValueError("Missing or invalid image: " + shot["file"])
        return f

    def commit(self, state):
        state["version"] += 1
        atomic(self.path, json.dumps(state, ensure_ascii=False, indent=2).encode())
        self.state = state

    def new(self, state, name, split, step):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("组名请用英文字母、数字、下划线或短横线，最多 48 个字符")
        if name.casefold() in {n.casefold() for n in state["sessions"]}:
            raise ValueError("组名已存在，请切换到该组或换个名字")
        if split not in ("train", "val") or type(step) is not int or step <= 0 or 360 % step:
            raise ValueError("角度步长必须为可整除 360 的正整数")
        state["sessions"][name] = {"split": split, "step": step, "shots": {}}
        state["active"] = name

    def change(self, req):
        # One writer at a time. An old tab or repeated request cannot advance the angle.
        with self.lock:
            if req.get("version") != self.state["version"]:
                raise ValueError("进度已更新，请核对当前角度后再操作")
            state = json.loads(json.dumps(self.state))
            action = req["action"]
            if action == "new":
                self.new(state, req["name"], req["split"], req["step"])
            elif action == "select":
                if req["name"] not in state["sessions"]:
                    raise ValueError("未找到该组")
                state["active"] = req["name"]
            else:
                name = state["active"]
                group = state["sessions"][name]
                shots = group["shots"]
                angles = range(0, 360, group["step"])
                angle = req["angle"]
                if type(angle) is not int or angle not in angles:
                    raise ValueError("角度不在本组范围内")
                key = str(angle)
                old = shots.get(key)
                if action in ("capture", "retake"):
                    if action == "capture":
                        if old or angle != next((a for a in angles if str(a) not in shots), None):
                            raise ValueError("请按提示的角度拍摄")
                    elif not old:
                        raise ValueError("此角度尚未拍摄")
                    rgb, source, stamp, _ = self.frames.latest(
                        after=time.monotonic() + self.delay, timeout=self.delay + 2.5)
                    h, w = rgb.shape[:2]
                    path = f"originals/{name}_{angle:03d}_{secrets.token_hex(6)}.png"
                    atomic(self.root / path, encode(rgb))
                    shots[key] = dict(file=path, source=source, stamp_ns=stamp,
                                      captured=datetime.now(timezone.utc).isoformat(),
                                      width=w, height=h, label=None)
                elif action == "label" and old:
                    box = req["box"]
                    if not isinstance(box, list) or len(box) not in (0, 4):
                        raise ValueError("无效的标注")
                    if box:
                        if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in box):
                            raise ValueError("标注超出图片范围")
                        if ((box[2]-box[0])*old["width"] < 3 or
                                (box[3]-box[1])*old["height"] < 3):
                            raise ValueError("框太小，请重新画框")
                    old["label"] = box
                else:
                    raise ValueError("无效操作")
            self.commit(state)
            return state

    def archive(self, out, yolo):
        # Rewrite only the exported copy of the manifest to match the ZIP layout.
        state = json.loads(json.dumps(self.state))
        cid = self.schema["classes"].index(self.schema["target"])
        positives = set()
        count = 0
        with ZipFile(out, "w") as z:
            for name, session in state["sessions"].items():
                split = session["split"]
                for angle, shot in session["shots"].items():
                    count += 1
                    stem = f"{name}_{int(angle):03d}"
                    if yolo:
                        label = label_text(shot, cid)
                        if label:
                            positives.add(split)
                        z.writestr(f"labels/{split}/{stem}.txt", label)
                        path = f"images/{split}/{stem}.png"
                        z.write(self.image_path(shot), path)
                        shot["file"] = path
                    else:
                        z.write(self.image_path(shot), shot["file"])
            if not count:
                raise ValueError("还没有照片")
            if yolo:
                if positives != {"train", "val"}:
                    raise ValueError("训练组和验证组各需要至少一张有框照片")
                z.writestr("data.yaml", "train: images/train\nval: images/val\nnames: " +
                           json.dumps(self.schema["classes"], ensure_ascii=False) + "\n")
            z.writestr("capture.json", json.dumps(state, ensure_ascii=False, indent=2))


def handler(dataset, review_only=False):
    page = Path(__file__).with_name("index.html").read_bytes()

    class LocalUI(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def send_data(self, data, mime="application/json", status=200, **headers):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if isinstance(data, bytes):
                self.wfile.write(data)
            else:
                shutil.copyfileobj(data, self.wfile)

        def reply(self, obj, code=200):
            self.send_data(json.dumps(obj, ensure_ascii=False).encode(), status=code)

        def do_GET(self):
            try:
                host = self.headers.get("Host", "")
                if host.split(":")[0] not in ("localhost", "127.0.0.1"):
                    return self.reply({"error": "Local access only"}, 403)
                path = urlsplit(self.path).path
                if self.command == "POST":
                    origin = self.headers.get("Origin")
                    if (path != "/change" or self.headers.get("Content-Type") != "application/json"
                            or (origin and origin != "http://" + host)):
                        return self.reply({"error": "Invalid origin or request"}, 403)
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 4096:
                        raise ValueError("Invalid request size")
                    req = json.loads(self.rfile.read(size))
                    if not isinstance(req, dict):
                        raise ValueError("Invalid request")
                    if review_only and req.get("action") not in ("select", "label"):
                        return self.reply({"error": "离线模式仅支持标注已有照片"}, 403)
                    return self.reply(dict(dataset.change(req), offline=review_only))
                if path == "/":
                    return self.send_data(page, "text/html; charset=utf-8")
                if path == "/state":
                    return self.reply(dict(dataset.state, offline=review_only))
                if path == "/frame":
                    rgb, source, _, _ = dataset.frames.latest()
                    return self.send_data(encode(rgb, True), "image/jpeg",
                                          **{"X-Source": source, "X-Size": f"{rgb.shape[1]} x {rgb.shape[0]}"})
                if path.startswith("/image/"):
                    state = dataset.state
                    _, _, name, key = path.split("/")
                    shot = state["sessions"][name]["shots"][key]
                    return self.send_data(dataset.image_path(shot).read_bytes(), "image/png")
                if path in ("/yolo.zip", "/raw.zip"):
                    filename = ("demo-" if dataset.schema["demo"] else "") + "cube-" + path[1:]
                    with tempfile.TemporaryFile(dir=dataset.root) as out:
                        dataset.archive(out, path == "/yolo.zip")
                        size = out.tell()
                        out.seek(0)
                        return self.send_data(out, "application/zip",
                                              **{"Content-Disposition": "attachment; filename=" + filename,
                                                 "Content-Length": str(size)})
                self.reply({"error": "Not found"}, 404)
            except (ConnectionError, TimeoutError):
                pass
            except (KeyError, TypeError, ValueError, OSError) as exc:
                self.reply({"error": str(exc)}, 400)

        do_POST = do_GET

    return LocalUI


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--topic", default="auto", help="ROS 2 color Image topic, default auto")
    cli.add_argument("--output", default="~/cube_photos", help="Dataset root outside the repository")
    cli.add_argument("--port", default=8765, type=int)
    cli.add_argument("--delay", default=0.35, type=float, help="Seconds to wait before a fresh frame")
    cli.add_argument("--classes", default="black_cube", help="Comma-separated class names in model order")
    cli.add_argument("--target", default="black_cube", help="Name of the one target to label")
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="Synthetic feed in a separate directory")
    modes.add_argument("--review", action="store_true", help="Label an extracted raw archive without ROS")
    args = cli.parse_args()
    classes = [s.strip() for s in args.classes.split(",")]
    if (len(classes) != len(set(classes)) or not all(classes) or args.target not in classes
            or not 0 <= args.delay <= 15 or not 1 <= args.port <= 65535):
        cli.error("Check --classes, --target, --delay (0..15) and --port")
    root = Path(args.output).expanduser()
    demo = args.demo
    if args.demo:
        root = root / "_demo"
    if args.review:
        manifest = root / "capture.json"
        if not manifest.is_file():
            cli.error("--review needs --output pointing to the folder containing capture.json")
        schema = json.loads(manifest.read_text(encoding="utf8"))["schema"]
        classes, args.target, demo = schema["classes"], schema["target"], schema["demo"]
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".collector.lock").open("a+b") as guard:
        if os.name == "posix":
            import fcntl
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                cli.error("This dataset is already open in another collector.")
        if not args.demo and not args.review:
            try:
                import rclpy  # noqa: F401
            except ImportError:
                cli.error("ROS 2 not found. Run source /opt/ros/humble/setup.bash on the Jetson or use --demo.")
        frames, stop = Frames(), threading.Event()
        dataset = Dataset(root, frames, classes, args.target, demo, args.delay)
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler(dataset, args.review)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            print(f"Open http://127.0.0.1:{args.port}/   Photos: {dataset.root}", flush=True)
            try:
                if args.review:
                    while not stop.wait(0.5):
                        pass
                elif args.demo:
                    demo_camera(frames, stop)
                else:
                    ros_camera(frames, args.topic, stop)
            except KeyboardInterrupt:
                pass
            finally:
                stop.set()
                server.shutdown()


if __name__ == "__main__":
    main()
