# EVO Atlas

[简体中文](README.zh-CN.md) · [Quick start](#quick-start) · [Help wanted](https://github.com/wugu380-ctrl/EVO-Atlas/issues) · [Download source](https://github.com/wugu380-ctrl/EVO-Atlas/archive/refs/heads/main.zip)

**Six laps of the Nürburgring Nordschleife in one Assetto Corsa EVO practice session.** Our earlier circuit controller drove the #617 BMW M2 CS Racing for all six laps. EVO recorded a session best of **8:33.405**.

**赛道刷圈已经跑通。** 我们用早期赛道辅助程序驾驶 617 号 BMW M2 CS Racing，在《神力科莎 EVO》单人练习中一场跑完纽北 **6 圈**，该场最快 **8:33.405**。目前求助的误刹和偏离路线都出现在自由驾驶公路测试中。

## On track with the #617 BMW · 纽北实跑

**24 seconds at the Nordschleife · 纽北 24 秒**

Ride along through the Karussell and onto Döttinger Höhe. These clips come from the **10:18.819** lap. The on-screen gauges are estimates from the replay HUD. The track position is approximate.

https://github.com/user-attachments/assets/93db1724-f216-4101-9adf-f94c9165e8bd

[Download the 24 s video · 下载横屏演示 (1080p MP4, 9.7 MB)](https://github.com/wugu380-ctrl/EVO-Atlas/raw/refs/heads/main/docs/EVO-Atlas-Demo.mp4) · [中文说明](README.zh-CN.md)

打开声音，听 617 号宝马出大转盘、上长直道。这段回放来自 **10:18.819** 的实录圈。仪表读数根据录像画面估算，赛道位置仅供参考。

<details>
<summary>Earlier highlights · 查看原版 28.5 秒精华</summary>

**28.5 s highlights from an earlier lap · 早期实跑精华**

30 November 2026 · Lap 3 · **10:18.819**

https://github.com/user-attachments/assets/58b5b7ea-20c6-4e56-854c-92b88d4cc944

</details>

[Download the full lap · 下载完整视频 (1080p MP4, 514 MiB)](https://github.com/wugu380-ctrl/EVO-Atlas/releases/download/v0.16.2-preview.1/EVO-Atlas-Nordschleife-617-10m18s819-1080p.mp4) · [Watch the highlights on GitHub · 在线看精华](https://github.com/wugu380-ctrl/EVO-Atlas/releases/tag/v0.16.2-preview.1)

The full video follows one timed lap at normal speed, with the original engine audio and synchronized replay angles. Watch the steering, throttle and brake inputs in the lower left as the car drops into the Karussell at **06:01**. The **8:33.405** lap came in a later session.

录像是 11 月 30 日的第 3 圈，游戏计时 **10:18.819**。后来的六圈练习才跑到 **8:33.405**。整圈视频 **06:01** 进大转盘，**09:14** 上德廷格大直道，**10:20** 冲线。

## Offline demo

Our open questions concern **Free Roam roads**. The public preview lets you investigate those issues offline. The chart below shows the demo's synthetic circuit.

![EVO Atlas synthetic lap. Speed over time and on the circuit, with peak speed marked on both.](docs/lap.svg)

EVO Atlas is an independent driver assistance project for single-player simulation. The public build runs **offline** without the game, a wheel or a GPU.

公开版能跑合成赛道，也能复现误刹。欢迎来[一起排查](https://github.com/wugu380-ctrl/EVO-Atlas/issues)，如果想看后续进展，给项目点颗 ⭐ Star 吧。

## One pixel, two decisions

**Why does an empty road make a driving assistant brake?** Move one side of a simulated detection box by a single pixel. Atlas goes from cruising to requesting 45% braking.

With Python 3.12 and NumPy, run this from the repository root.

```sh
python -m pip install numpy
python -X utf8 examples/false_brake.py
```

The [example](examples/false_brake.py) feeds synthetic detections into the actual [cockpit filter](client/around_view.py) and [following planner](client/lookout.py). The camera is 960 × 540 and speed stays fixed at 12.5 km/h. Only the first frame has a detection.

| Left edge | Second check | Speed cap | Brake demand at 1 s |
| ---: | --- | ---: | ---: |
| 34 px | Empty windshield | 55 km/h | 0% |
| 35 px | Check skipped | 0 km/h | **45%** |
| 34 px | Simulated close car | 0 km/h | **45%** |

The filter boundary falls at 34.56 px. In the middle row, the planner still holds a stop after a second of empty frames. The last row is the control case we need to preserve. These are **software commands** in a synthetic test. The cause of the original in-game stop remains open.

## Help wanted

| Pick a task | What would help |
| --- | --- |
| [#1 · Computer vision](https://github.com/wugu380-ctrl/EVO-Atlas/issues/1) | Reject the false stop while preserving close-car braking. |
| [#2 · Vehicle control](https://github.com/wugu380-ctrl/EVO-Atlas/issues/2) | Measure corner tracking with 0, 40 and 80 ms of extra steering delay. |
| [#3 · First Windows run](https://github.com/wugu380-ctrl/EVO-Atlas/issues/3) | Try the demo and tell us where you got stuck. No code required. |

A counterexample or a short test report is useful. English and Chinese are both welcome. [How to contribute](CONTRIBUTING.md) · **Star this repo** if you'd like to follow the experiments.

## Quick start

For the full demo use Windows x64, CPython 3.12 x64 with Tcl/Tk, and PowerShell. Extract the source to a writable directory. From the folder containing `bootstrap.ps1`, run the following commands.

```powershell
.\bootstrap.ps1
$py = '.\.venv\Scripts\python.exe'
& $py -B -X utf8 .\examples\lap.py --svg lap.svg
& $py -B -X utf8 .\client\copilot.py --demo
```

The script creates a virtual environment, installs dependencies and runs the tests. The first install needs package access. Click **开始模拟刷圈** to start the lap or **停止模拟** to pause. The interface is in Chinese. The chart above comes from the same synthetic track. The reference run covers 1,004.82 m in 46.50 seconds of simulated time at 20 Hz.

<details>
<summary>Manual setup if PowerShell restricts scripts</summary>

```powershell
py -3.12 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install --only-binary=:all: -r requirements.txt
& $py -m pip install --only-binary=:all: --no-deps -r requirements-capture.txt
& $py -B -X utf8 -m unittest discover -s tests
```

Use `python` in place of `py -3.12` if it points to 64-bit CPython 3.12. The separate capture step avoids installing two distributions of `cv2`. The headless OpenCV package provides it. pip may still report the GUI package as missing.

</details>

<details>
<summary>Build and verify the Windows demo locally</summary>

```powershell
.\bootstrap.ps1 -Installer
.\dist\AtlasResearch.exe --demo
```

The build uses PyInstaller and the .NET Framework 4.x C# compiler. It runs `AtlasSetup.exe --verify` without installing. The optional detector weights are absent by default. The smoke check reports `"vision": null` when it skips them.

</details>

## What has been tested?

- **Public snapshot, based on 0.16.2** · The Windows reference run passed 252 automated tests. The compiled demo completed a synthetic lap. The installer passed its embedded payload check. A fresh installation on another PC is still an open task.
- **Free Roam road tests** · The single-player prototype braked unexpectedly in traffic and left the route during a separate clear-road run. The final revision has yet to complete the full road test. Performance across all cars, routes and traffic conditions is unverified.

The public launcher uses generated geometry. Game package readers, maps, personal telemetry, model weights, drivers and binaries are excluded. The source retains controller and adapter code for review. This project is for offline simulation only. No multiplayer or real-world vehicle use.

[Module guide](PROJECT.md) · [Third-party notices](THIRD_PARTY.md) · [File checksums](FILES.sha256)

Independent project, unaffiliated with KUNOS Simulazioni. No open-source license has been selected for the project. Third-party notices apply to their respective components.
