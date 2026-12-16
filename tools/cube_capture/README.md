# Cube Studio

Collect RGB images with a parked RoboRacer and label **one black cube per image** for YOLO detection. The browser interface is in Chinese. The collector only subscribes to ROS image topics. It has no motor output, turntable control, angle sensor or training step.

**快速开始**　在当前文件夹的 PowerShell 中运行 `.\Start-CubeCapture.cmd f1tenth@192.168.0.37`，按提示登录，打开 [采集页面](http://127.0.0.1:8765/)。每次手动转 10°，等手离开画面后按空格拍照。可以先下载原图，再用下文的 `--review` 在电脑上离线画框。白底只用来拍第一组，重点多拍实际漏检的深色场景。

## Connect the camera

1. Park the car and leave the driving stack stopped. Connect the D435. Use the same camera pose and color stream as the detector.
2. In an SSH session on the Jetson, check for an existing color stream.

   ```bash
   source /opt/ros/humble/setup.bash
   ros2 topic list | grep '/color/image_raw$'
   python3 -c "import rclpy, sensor_msgs, numpy, cv2"
   ```

   The collector uses Python 3.9+ with NumPy and either OpenCV or Pillow. If using Pillow, substitute `PIL` for `cv2` in the check. The first valid raw RGB8, BGR8, RGBA8 or BGRA8 stream on `/camera/camera/color/image_raw` or `/camera/color/image_raw` wins. Confirm the displayed topic. For a different name use `--topic /actual/topic`. If the driver is stopped and the [RealSense ROS 2 wrapper](https://github.com/realsenseai/realsense-ros#camera-name-and-camera-namespace) is installed, start it once and keep that terminal open.

   ```bash
   ros2 launch realsense2_camera rs_launch.py
   ```

3. In Windows PowerShell, from the folder containing this README, replace the SSH destination below with the car's current login.

   ```powershell
   .\Start-CubeCapture.cmd user@robot-host
   ```

   Windows OpenSSH and tar are required. The first login copies only `capture.py` and `index.html` into `~/cube_capture`, replacing those two files. The second starts the default single-class collector and an SSH tunnel. Open [Cube Studio](http://127.0.0.1:8765/) once the server prints the URL. Keep this window open and press Ctrl+C to stop. Photos and progress remain in `~/cube_photos` on the Jetson.

### Custom classes or capture delay

The launcher defaults to **black_cube = 0**. Check the original training YAML before adding images to an existing dataset. To keep an existing class order, first copy the program files to the Jetson. If you already ran the launcher, stop it and reuse its copy. Run this command from PowerShell with your actual class list, target, host and dataset directory.

```powershell
ssh -t -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 user@robot-host 'source /opt/ros/humble/setup.bash && python3 ~/cube_capture/capture.py --output ~/cube_multi --classes yellow_cube,black_cube --target black_cube --delay 1'
```

Here black is class 1. The two names are examples. Use a new output folder when changing IDs. Only the target class can be drawn. Keep other training classes out of these images and retain their original labeled data when training a multiclass model. Use a multi-object editor for scenes with several targets.

## Take and label a sweep

- Set a paper angle guide outside the camera's view. Start at 0° in `white_01`. Press **Space** once the scene is still. Wait for the saved angle before moving the cube. The default delay is 0.35 seconds, followed by a wait for a newly received color frame. If the stream stalls, check the driver and retry the same angle.
- Rotate manually by 10° and repeat through 350°. The 36 angle labels record intended positions. The program cannot measure rotation. The camera saves full-resolution RGB PNGs without overlays. The browser preview is compressed.
- Use **＋ 新建组** for each background, lighting setup or distance. Choose **训练集 train** or **验证集 val** when creating the group. Partial groups are allowed. The group menu restores progress. Select a saved angle and **重拍** to replace a bad shot. The old file stays on the car, and only the replacement is exported. Redraw its label.
- Click **标注下一张**, drag a tight box around the visible cube excluding its shadow, then press **Enter** to save and continue. Drag again to correct a box before saving. Use **空背景** only after verifying that no relevant object appears. A missed detection is still a positive example when the cube is visible. For background-only groups change the scene between clicks and treat angles as slot numbers.
- **下载原图** saves current PNGs and `capture.json` at any point. **导出 YOLO 数据集** requires a label or a confirmed empty background for every captured image and at least one boxed example in each split. Exports use temporary disk space on the machine serving the page. Wait for a download to finish before stopping it.

## Label on a PC without ROS

Extract the raw ZIP from **下载原图**. Open PowerShell in the tool folder and point `--output` to the directory directly containing `capture.json` and `originals`.

```powershell
python -m pip install numpy pillow
python capture.py --review --output "D:\data\cube-raw"
```

Open [the local page](http://127.0.0.1:8765/). Changes are saved to that extracted copy only. Finish labeling and export from the same copy. Keep a backup before combining multiple collections.

The YOLO ZIP contains `images/train`, `images/val`, matching `labels` folders, `data.yaml` and a manifest. Each positive label follows the [Ultralytics detection format](https://docs.ultralytics.com/datasets/detect/) with a zero-based class ID and normalized center x, center y, width and height. Confirmed background images have empty text files. After extracting, use the absolute path to `data.yaml` in your training environment.

## Pilot for dark backgrounds

| Group | Split | What to change |
| --- | --- | --- |
| `white_01` | train | One 36-shot reference sweep in even light |
| `dark_near`, `dark_far` | train | Two sweeps on the actual dark floor, with different apparent cube sizes |
| `dark_side`, `dark_dim` | train | Two sweeps with side light and low light, including off-center positions |
| `empty_dark` | train | 15–25 distinct views of shadows, tires, tape and clutter without a cube |
| `dark_holdout` | val | A separate session in a different dark area with cubes and empty views |

A plain cube repeats similar views every quarter turn. Prioritize new scenes over finer rotation steps. Keep complete sessions together, including nearby frames. If the cube edges disappear in the original RGB image, check exposure, glare and lighting before collecting more of that setup. Compare old and new weights at the same confidence threshold and resolution on the same held-out scenes. Record missed cubes and false detections on empty frames separately.

Check which detector is running. The repository's `cubepursuit2/cubepursuit2/dice_detector.py` uses HSV thresholds. The separate `cube_pursuit/config/cube_pursuit.yaml` references a yellow-cube model. Collecting images leaves both unchanged.

## Try the interface without a robot

With NumPy and Pillow installed, run the following from this folder. The demo writes synthetic images under `_demo` and marks its downloads with a `demo-` prefix. Exclude these from training.

```powershell
python -B -m unittest discover -s . -v
python capture.py --demo
```
