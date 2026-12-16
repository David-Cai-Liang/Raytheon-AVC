# Raytheon AVC vehicle software review

**Supplement to the RoboRacer Hardware, Sensors and Software Guide**  
December 16, 2026  /  [Reviewed snapshot cf21fc1](https://github.com/David-Cai-Liang/Raytheon-AVC/tree/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127)

The checkout contains four ROS 2 source packages and a separate detector archive. Two more directories hold Git references only. The code clarifies how vision and motion capture work, but the checkout alone cannot reproduce the vehicle.

**Before using the drive test on the floor, address the odometry dropout behavior.** An offline test found that the node kept requesting motion after updates stopped. A second test showed that a motion capture sample marked invalid could still reach the pose publisher.

## 1. Findings that affect vehicle behavior

### The distance test can keep requesting motion after losing odometry

[drive_one_meter.py, lines 13–68](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/drive_test/drive_test/drive_one_meter.py#L13-L68)

The node waits for its first /odom message, then sums the distance between consecutive positions. It has no check for the age of the last sample. If odometry stops short of the target, the timer keeps refreshing /drive0. The 0.2 s input timeout seen in the vehicle’s multiplexer configuration cannot detect stale odometry while commands keep arriving.

**Offline result.** Before the first sample, the callback requested zero speed. After one stationary sample and no further updates, all 300 timer calls requested 0.5 m/s and 0.2 rad. That represents ten seconds at the configured 30 Hz. A subsequent sample beyond 1 m produced zero speed. The test captured function calls only.

**Recommended fix.** Stop on stale or non-finite odometry, enforce a maximum run time and require a deliberate restart after a fault. Test startup, dropout, recovery and normal completion using a mock publisher. The default 0.2 rad steering angle also means this is a turning test.

### Invalid OptiTrack samples can reach the pose publisher

[NatNetClient.py, lines 342–406](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/optitrack/optitrack/NatNetClient.py#L342-L406) and [optitrack_node.py, lines 159–194](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/optitrack/optitrack/optitrack_node.py#L159-L194)

The decoder calls the rigid-body listener before reading the tracking validity bit. The callback receives ID, position and quaternion only. The node timestamps the sample when it arrives and stamps outgoing poses when publishing.

**Offline result.** With two synthetic NatNet 3.1 samples for object 529, 20 ms apart, the valid and invalid samples each reached the [pose publishing branch](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/optitrack/optitrack/optitrack_node.py#L264-L283) once. No network or ROS publisher was involved.

**Recommended fix.** Parse validity before forwarding a pose. Expose loss of tracking and require fresh, valid input in the controller. Verify how consumers handle occlusion, reacquisition and missing bodies.

## 2. Vision and control integration

| Component | What the source confirms | What to check |
| --- | --- | --- |
| [Yellow cube tracker](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cube_pursuit/cube_pursuit/cube_pursuit_node.py#L102-L176) | YOLO selects a box. Range comes from the central depth patch or a size estimate. The published goal is the pure pursuit lookahead point, which can be closer than the cube. | The tracker caches depth without its timestamp. A single 2 m depth image yielded 2.025 m on two successive box queries without a new frame. Check RGB/depth timing, alignment and dimensions before accepting range. |
| [Tracker configuration](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cube_pursuit/config/cube_pursuit.yaml#L3-L28) | It uses a 5 cm cube, /camera/color/image_raw and /drive. The configured stop distance is 0.6 m in the rear-axle model. | The vehicle configuration used /drive0 for autonomous input and /ackermann_cmd downstream. No bridge from /drive was established. Confirm the actual subscribers and multiplexer path. The repository does not include yellow_cube.pt. |
| [Dice and cone detector](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cubepursuit2/cubepursuit2/dice_detector.py#L48-L147) | HSV segmentation distinguishes blue, red, yellow and black dice plus cones. It assumes a 15.24 cm die. /target_color can parse a color from text. The node publishes annotations, JSON and map markers. | The thresholds were tuned in simulation. This package has no drive output or pip-counting routine. The pip counter identified on the Jetson was in ~/example_camera.py, outside this checkout. |
| [Camera launch arguments](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cubepursuit2/launch/dice_detector.launch.py#L17-L44) | The launch file remaps /camera/image_raw and /camera/camera_info. The node subscribes to names under /camera/camera/color/ by default. | A custom launch argument can leave the actual subscription unchanged. Pass the image, info and aligned-depth names as node parameters. The launch file explicitly labels its camera transform as a placeholder. |
| [Landmark confirmation](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cubepursuit2/cubepursuit2/dice_detector.py#L261-L331) | Default confirmation takes three counted sightings spaced at least 0.3 s apart, including two depth matches. Only pending landmarks expire after 5 s. | Coordinates update before the time and depth checks. A confirmed landmark at x = 1.00 m shifted to 1.392 m after 20 same-color observations at x = 1.45 m with failed depth checks. Gate position updates as well as confirmation. |
| [Separate archive](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cube_pursuit_2.tar.gz) | The archived cube_pursuit_2 estimates distance from image size and publishes landmarks without the depth and multi-frame confirmation in cubepursuit2. | Both versions use the same output topic names. Keep the intended one explicit in the build. The archive was inspected in memory. |

The [OptiTrack node](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/optitrack/optitrack/optitrack_node.py#L88-L138) uses the first configured rigid body for PoseStamped and the remaining IDs for Odometry and roll, pitch and yaw. Its [angle helper](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/optitrack/optitrack/util.py#L4-L21) returns degrees. Reordering the ID list changes the pose source.

## 3. Reproducing the checkout

The [initial commit](https://github.com/David-Cai-Liang/Raytheon-AVC/commit/c0cd11d837645d8c3b3d59e27f57d01923a56d87) contains two mode-160000 entries. There is no .gitmodules mapping, and neither referenced commit exists in the local parent repository’s object database.

| Missing source tree | Referenced Git commit |
| --- | --- |
| f1tenth_system | 7d19a97ee7a584fab54a8bfb95e997462147ac94 |
| f1tenth_mpc | 91c9c0ebe8f0a4712005a00b10c92169d1402e36 |

1. On the Jetson, inspect each nested repository for its actual remote, commit, local edits and untracked files. Preserve vehicle-specific changes before publishing the nested projects or importing source snapshots. The parent commit cannot capture uncommitted edits in nested repositories.
2. Keep build output separate from source. Of 140 tracked entries, 94 are under build, install, log, egg-info or Python cache directories. Some links refer to absolute paths on the Jetson. Rebuild from source in a clean workspace.
3. Reconcile cubepursuit2 versions in [package.xml](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cubepursuit2/package.xml#L3-L5) (0.1.0) and [setup.py](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cubepursuit2/setup.py#L6-L10) (0.1.1). Document the Ultralytics dependency, model location and OptiTrack runtime dependencies. Check the ROS graph and data freshness before a hardware trial.

## 4. Verification scope

All 210 comparable excerpts across 11 files matched the corresponding portions of the earlier SSH capture. This comparison covered selected lines and prefixes only. The repository’s English PDF matched the previously delivered guide by SHA-256.

All 27 Python source files outside generated directories and the four Python files in the archive compiled in memory. All ten [pure pursuit tests](https://github.com/David-Cai-Liang/Raytheon-AVC/blob/cf21fc1b0a35f7053923bf9a8394c9f99e2a3127/cube_pursuit/test/test_pure_pursuit.py) passed. The additional tests exercised selected source functions with synthetic inputs, stubbed outputs and a controlled clock. No ROS 2 build, camera inference, motion capture server or physical vehicle test was performed.
