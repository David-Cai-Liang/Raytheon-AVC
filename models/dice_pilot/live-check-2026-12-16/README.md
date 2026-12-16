# Jetson live check · 2026-12-16

**Checkpoint.** The model detected the real black die in all three sampled frames. In the third frame it also labeled the blue die as black. The short ROS check produced one fresh result and three stale messages. Continuous tracking remains unverified. The follow-up connection was stopped before login and produced no data.

| Earlier camera frame | First direct YOLO prediction |
| --- | --- |
| ![Earlier, darker RealSense frame showing four dice](camera.jpg) | ![First prediction with four boxes](prediction.jpg) |

The dice were blue, yellow, black and red from left to right. The two images were taken at different times. The first is visibly darker. The later false positive is recorded in [observations.json](observations.json). No image was saved for that particular prediction.

## What ran

- Used the existing D435 color stream at `/camera/camera/color/image_raw` (640 × 480), the Jetson Orin GPU and `~/yolo_env`. The camera and a node named `dice_detector` were already running.
- The on-car checkpoint matched [the committed model](../best.pt) byte for byte. The file on the robot was `~/cube_training/dice_pilot_a3wwOlia/runs/pilot/weights/best.pt`. Class IDs are 0 blue, 1 red, 2 yellow and 3 black.
- Direct inference used 512 px, confidence 0.25 and NMS IoU 0.60. Of 24 planned samples, only three distinct frames arrived before the next-frame timeout. The three spanned 2.314 seconds of receiver time. All four dice were visible. No negative scene was tested.

| Direct sample | True black near (408, 260) | Left die near (139, 275) |
| --- | ---: | --- |
| 1 | 0.7471 | Blue 0.6999 |
| 2 | 0.7932 | Blue 0.7171 |
| 3 | 0.9141 | **Black 0.8178** |

The scores overlap. Raising the threshold enough to reject the third sample's false positive would also reject the first two correct black detections.

## ROS check

A temporary instance of `~/dice_yolo_training_kit/ros_infer.py` used the same weights and color topic with `confidence:=0.25` and `show_window:=false`. Its name and output topics were remapped under a unique test name to isolate its results from the existing detector. The observations below belong to that temporary instance.

- The four JSON statuses were `stale`, `stale`, `ok`, `stale`. The fresh message labeled both the actual black die (0.7550) and the blue die (0.8459) as black. Neither track was stable. No annotated ROS image was received.
- The temporary process logged `NvMapMemAllocInternalTagged: 1075072515 error 12` twice. The extra process shared the Jetson with the existing detector. The cause of the stale results and allocation errors is unresolved.
- The temporary node exited. The check issued no drive commands, left the original camera and detector alone, and changed no model or ROS configuration. The existing detector's loaded weights and settings still need verification.

## Resume here

Start with the existing node only. In an SSH terminal on the Jetson, run these read-only checks. Use the name from `ros2 topic info` if the publisher has a different node name.

```bash
source /opt/ros/humble/setup.bash
source ~/f1tenth_ws/install/setup.bash
source ~/yolo_env/bin/activate
ros2 topic info /dice_detector/detections_json --verbose
ros2 param get /dice_detector weights
ros2 param get /dice_detector confidence
free -h
timeout 25s ros2 topic hz /camera/camera/color/image_raw
timeout 25s ros2 topic echo /dice_detector/detections_json --field data
```

Keep the car stationary. Check freshness and count stable black tracks against the physical dice. Repeat with the blue and black dice swapped, then with the black die removed. Record lighting, positions, missed detections and false positives. Check the existing node's image stream and resource use before starting another GPU process. The short run above does not establish reliability for driving.
