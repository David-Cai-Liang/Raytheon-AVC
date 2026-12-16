# Four-color dice detector

**[Live camera check and next steps · 2026-12-16](live-check-2026-12-16/README.md)**
The pilot also labeled a blue die as black during a live test. Check the recorded examples before using it for tracking.

This YOLO11n checkpoint was fine-tuned on the RoboRacer Jetson Orin Nano. Use **class 3** for the black die. The class order follows the vehicle's `dice_yolo_training_kit`.

| ID | Class | Matched / labeled | Extra detections |
|---:|---|---:|---:|
| 0 | `blue_dice` | 4 / 5 | 0 |
| 1 | `red_dice` | 6 / 6 | 0 |
| 2 | `yellow_dice` | 5 / 5 | 0 |
| 3 | `black_dice` | 8 / 8 | 0 |

## Test on the Jetson

From the repository root, set `SOURCE` to the directory you want to test. The example uses the existing Jetson Python environment and writes annotated images under `~/cube_predictions`. It does not launch ROS or publish drive commands.

```bash
export SOURCE="$HOME/dice_yolo_training_kit/captures/dice_test_1"
~/yolo_env/bin/python - <<'PY'
import os
from pathlib import Path
from ultralytics import YOLO

model = YOLO("models/dice_pilot/best.pt")
assert model.names[3] == "black_dice", model.names
for _ in model.predict(
    source=os.environ["SOURCE"], device=0, imgsz=512, conf=0.25, iou=0.60,
    classes=[3], save=True, stream=True,
    project=str(Path.home() / "cube_predictions"), name="black_dice",
):
    pass
PY
```

Remove `classes=[3]` to see all four colors. The example directory on the training robot contains the original recording. Use it for a quick check, then repeat on a separate dark-background recording with and without dice. This checkpoint leaves the existing pursuit and HSV detector configurations unchanged.

## How to interpret the numbers

The pilot used 24 training images and 8 validation images from one 99-frame, fixed-camera session. The validation frames came from a separate time block and also guided checkpoint selection. Every validation frame contained a black die. The table counts one-to-one same-class matches at confidence ≥ 0.25 and box IoU ≥ 0.50, with NMS IoU 0.60. Performance in other locations and the false alarm rate on empty scenes remain unmeasured.

- Started with `yolo11n.pt` from the [Ultralytics v8.3.0 assets](https://github.com/ultralytics/assets/releases/tag/v8.3.0)
- Trained for 35 epochs at 512 px with a batch size of 2 and the first 10 layers frozen
- Tested with Python 3.10.12, Ultralytics 8.4.231, PyTorch 2.10.0, Torchvision 0.25.0, CUDA 12.6
- The SHA-256 of `best.pt` is `44decbb71a5ef0ff9b421cfb14c7ec2592b313d7cbc923ec459f79e36b98cfe8`
