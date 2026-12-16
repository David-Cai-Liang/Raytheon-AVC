@echo off
setlocal
set "ROBOT=%~1"
if not defined ROBOT (
    echo Usage: Start-CubeCapture.cmd username@robot_address
    exit /b 2
)
where.exe ssh.exe >nul 2>&1 || (echo Windows OpenSSH is required. & exit /b 1)
where.exe tar.exe >nul 2>&1 || (echo Windows tar.exe is required. & exit /b 1)
if not exist "%~dp0capture.py" exit /b 1
if not exist "%~dp0index.html" exit /b 1
echo [1/2] Copying capture.py and index.html to ~/cube_capture on %ROBOT%
tar.exe -cf - -C "%~dp0." capture.py index.html | ssh.exe -T "%ROBOT%" "mkdir -p ~/cube_capture && tar -xf - -C ~/cube_capture"
if errorlevel 1 exit /b 1
echo [2/2] Starting the collector. Keep this window open. Press Ctrl+C to stop.
echo Open http://127.0.0.1:8765/ when the collector is ready.
ssh.exe -t -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 "%ROBOT%" "source /opt/ros/humble/setup.bash && python3 ~/cube_capture/capture.py"
exit /b %errorlevel%
