"""Offline tests. No camera, ROS, or robot network is required."""
import io
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

import numpy as np

from capture import Dataset, Frames, ThreadingHTTPServer, encode, handler, rgb_image


class CameraTests(unittest.TestCase):
    def test_color_order_and_padding(self):
        msg = SimpleNamespace(width=1, height=2, step=5, encoding="bgra8",
                              data=bytes([3, 2, 1, 9, 0, 6, 5, 4, 9, 0]))
        self.assertEqual(rgb_image(msg).tolist(), [[[1, 2, 3]], [[4, 5, 6]]])
        msg.encoding = "16UC1"
        with self.assertRaises(ValueError):
            rgb_image(msg)

    def test_stale_duplicate_reordered_or_other_stream_is_rejected(self):
        frames = Frames()
        with self.assertRaises(ValueError):
            frames.latest()
        frames.put("original", "rgb", 10)
        cutoff = frames.latest()[3] + 0.001
        for topic, stamp in [("rgb", 10), ("other", 11), ("rgb", 9)]:
            frames.put("discard", topic, stamp)
        self.assertEqual(frames.latest()[0], "original")
        with self.assertRaises(ValueError):
            frames.latest(after=cutoff, timeout=0.01)
        frames.put("new", "rgb", 11)
        self.assertEqual(frames.latest(after=cutoff, timeout=0.1)[0], "new")


class DatasetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rgb = np.zeros((40, 80, 3), dtype=np.uint8)
        self.rgb[10:30, 20:60] = [3, 65, 133]
        self.frames = Mock()
        self.frames.latest.return_value = (self.rgb, "rgb", 1234, time.monotonic())
        self.dataset = self.reopen()

    def reopen(self):
        return Dataset(self.root, self.frames, ["yellow_cube", "black_cube"], "black_cube")

    def change(self, action, angle=0, **kwargs):
        return self.dataset.change(dict(version=self.dataset.state["version"],
                                        action=action, angle=angle, **kwargs))

    def archive(self, yolo=True):
        out = io.BytesIO()
        self.dataset.archive(out, yolo)
        with ZipFile(out) as z:
            return {key: z.read(key) for key in z.namelist()}

    def test_complete_360_sweep_and_resume(self):
        version = self.dataset.state["version"]
        with self.assertRaises(ValueError):
            self.change("capture", 10)
        for angle in range(0, 360, 10):
            if angle == 120:
                self.dataset = self.reopen()
            state = self.change("capture", angle)
        self.assertEqual(len(state["sessions"]["white_01"]["shots"]), 36)
        self.assertEqual(len(self.archive(False)), 37)
        for angle in (0, 355, 360):
            with self.assertRaises(ValueError):
                self.change("capture", angle)
        with self.assertRaises(ValueError):
            self.dataset.change(dict(version=version, action="retake", angle=0))
        self.assertEqual(self.frames.latest.call_count, 36)

    def test_timeout_never_advances(self):
        old = self.dataset.state
        self.frames.latest.side_effect = ValueError("offline")
        self.dataset.delay = 4
        with self.assertRaises(ValueError):
            self.change("capture")
        self.assertEqual(self.frames.latest.call_args.kwargs["timeout"], 6.5)
        self.assertEqual(self.reopen().state, old)

    def test_retake_keeps_original_and_resets_label(self):
        old = self.change("capture")["sessions"]["white_01"]["shots"]["0"]
        self.change("label", box=[0.1, 0.1, 0.8, 0.9])
        new = self.change("retake")["sessions"]["white_01"]["shots"]["0"]
        self.assertIsNone(new["label"])
        self.assertNotEqual(new["file"], old["file"])
        self.assertTrue((self.root / old["file"]).exists())
        self.assertNotIn(old["file"], self.archive(False))
        self.assertEqual(self.archive(False)[new["file"]], encode(self.rgb))

    def test_export_requires_labels_and_positive_validation_group(self):
        self.change("capture")
        with self.assertRaises(ValueError):
            self.archive()
        self.change("label", box=[0.25, 0.25, 0.75, 0.75])
        self.change("new", name="dark", split="val", step=10)
        self.change("capture")
        self.change("label", box=[])
        with self.assertRaises(ValueError):
            self.archive()
        self.change("capture", 10)
        self.change("label", 10, box=[0.2, 0, 0.8, 1])
        data = self.archive()
        self.assertEqual(data["labels/train/white_01_000.txt"],
                         b"1 0.50000000 0.50000000 0.50000000 0.50000000\n")
        self.assertEqual(data["labels/val/dark_000.txt"], b"")
        self.assertIn(b'names: ["yellow_cube", "black_cube"]', data["data.yaml"])
        for files in (data, self.archive(False)):
            for group in json.loads(files["capture.json"])["sessions"].values():
                for shot in group["shots"].values():
                    self.assertEqual(files[shot["file"]], encode(self.rgb))
        self.assertEqual(self.dataset.state, self.reopen().state)

    def test_reject_invalid_boxes_session_names_and_changed_class_ids(self):
        self.change("capture")
        for box in (None, [0, 0, 1], [0, 0, 0.01, 1], [-1, 0, 1, 1], [0, 1, 1, 0]):
            with self.assertRaises(ValueError):
                self.change("label", box=box)
        for name in ("../val", "WHITE_01"):
            with self.assertRaises(ValueError):
                self.change("new", name=name, split="train", step=10)
        with self.assertRaises(ValueError):
            Dataset(self.root, self.frames, ["black_cube"], "black_cube")

    def test_local_http_snapshot_and_original(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), handler(self.dataset)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/", timeout=3) as r:
                    self.assertIn(b"Cube Studio", r.read())
                with urlopen(base + "/frame", timeout=3) as r:
                    self.assertEqual(r.headers["X-Size"], "80 x 40")
                    self.assertTrue(r.read().startswith(b"\xff\xd8"))
                body = dict(action="capture", angle=0, version=self.dataset.state["version"])
                req = Request(base + "/change", json.dumps(body).encode(),
                              {"Content-Type": "application/json", "Origin": base})
                with urlopen(req, timeout=3) as r:
                    self.assertIn("0", json.load(r)["sessions"]["white_01"]["shots"])
                with urlopen(base + "/image/white_01/0", timeout=3) as r:
                    self.assertEqual(r.read(), encode(self.rgb))
            finally:
                server.shutdown()
                thread.join()

    def test_offline_review_reuses_archive_and_rejects_retake(self):
        self.change("capture")
        dest = self.root / "desktop"
        for name, data in self.archive(False).items():
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        local = Dataset(dest, Frames(), ["yellow_cube", "black_cube"], "black_cube")
        with ThreadingHTTPServer(("127.0.0.1", 0), handler(local, True)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/state", timeout=3) as r:
                    state = json.load(r)
                    self.assertTrue(state["offline"])

                def post(action):
                    body = dict(action=action, angle=0, version=state["version"], box=[0, 0, 1, 1])
                    req = Request(base + "/change", json.dumps(body).encode(),
                                  {"Content-Type": "application/json", "Origin": base})
                    with urlopen(req, timeout=3) as r:
                        return json.load(r)

                with self.assertRaises(HTTPError) as denied:
                    post("retake")
                self.assertEqual(denied.exception.code, 403)
                response = post("label")
                self.assertTrue(response["offline"])
                self.assertEqual(response["sessions"]["white_01"]["shots"]["0"]["label"], [0, 0, 1, 1])
                self.assertIsNone(self.dataset.state["sessions"]["white_01"]["shots"]["0"]["label"])
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
