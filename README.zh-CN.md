# EVO Atlas · 神力科莎 EVO 驾驶辅助

[English](README.md) · [下载源码](https://github.com/wugu380-ctrl/EVO-Atlas/archive/refs/heads/main.zip) · [公开求助](https://github.com/wugu380-ctrl/EVO-Atlas/issues)

**赛道刷圈已经跑通。** 我们用早期赛道辅助程序驾驶 617 号 BMW M2 CS Racing，在《神力科莎 EVO》单人练习中，一场跑完了纽博格林北环 **6 圈**。游戏记录的该场最快圈是 **8:33.405**。

## 跟着 617 号宝马跑纽北

**纽北 24 秒** · 打开声音，听 617 号宝马出大转盘、上长直道。画面来自 11 月 30 日第 3 圈的游戏回放，圈速 **10:18.819**。仪表读数根据录像画面估算，赛道位置仅供参考。

https://github.com/user-attachments/assets/93db1724-f216-4101-9adf-f94c9165e8bd

[下载 24 秒横屏演示（1080p MP4，9.7 MB）](https://github.com/wugu380-ctrl/EVO-Atlas/raw/refs/heads/main/docs/EVO-Atlas-Demo.mp4)

<details>
<summary>查看原版 28.5 秒精华</summary>

**28.5 秒实跑精华**来自 11 月 30 日单人练习的第 3 圈，游戏计时 **10:18.819**。上面的 **8:33.405** 是后来那场六圈练习的成绩。

https://github.com/user-attachments/assets/58b5b7ea-20c6-4e56-854c-92b88d4cc944

</details>

[下载完整视频（1080p MP4，514 MiB）](https://github.com/wugu380-ctrl/EVO-Atlas/releases/download/v0.16.2-preview.1/EVO-Atlas-Nordschleife-617-10m18s819-1080p.mp4) · [在 GitHub 发布页看精华](https://github.com/wugu380-ctrl/EVO-Atlas/releases/tag/v0.16.2-preview.1)

整圈视频按原速播放，保留了引擎声和换挡声。驾驶舱画面与同一圈的回放镜头交替，左下角能看到转向、油门和制动。

| 整圈视频时间 | 看点 |
| --- | --- |
| 00:32 | 哈岑巴赫连弯，观察方向盘怎么连续换向。 |
| 06:01 | 大转盘，俯视镜头能看到车轮驶入混凝土斜槽。 |
| 09:14 | 德廷格大直道，看右下角车速和挡位。 |
| 10:20 | 冲过计时线，左上角更新本场最快圈。 |

## 离线演示

目前想请大家帮忙解决的是**自由驾驶模式的公路问题**。有车流时遇到过误刹，无车流时也出现过换挡附近偏离路线的情况。

这次公开的预览版在离线环境下运行。下图是合成赛道的演示数据。

![合成赛道单圈实测。左侧为速度曲线，右侧为按速度着色的轨迹，圆圈标出最高速度。](docs/lap.svg)

Atlas 最初用于《神力科莎 EVO》单人模式的赛道跟踪、公路导航和跟车实验。这里公开了规划、感知、控制代码和离线模拟器。**公开版默认跑合成赛道，不能直接接管游戏。** 不需要游戏、方向盘、摄像头或模型权重。

如果你也想知道为什么空路上会突然刹车，欢迎点颗 **⭐ Star**，或者到下面的 Issue 里留下一个想法。

## 先试试那一脚刹车

把模拟检测框的左边缘移动 1 像素，制动请求就会从 0 变成 45%。

准备 Python 3.12，在源码根目录运行以下命令即可。

```sh
python -m pip install numpy
python -X utf8 examples/false_brake.py
```

[示例](examples/false_brake.py)生成 960 × 540 的座舱画面，把车速固定在 12.5 km/h。只有第一帧出现模拟检测框，后面都为空。程序实际调用[座舱过滤](client/around_view.py)和[跟车规划](client/lookout.py)模块。

| 左边界 | 挡风玻璃复检 | 速度上限 | 1 秒后的制动请求 |
| ---: | --- | ---: | ---: |
| 34 像素 | 未见车辆 | 55 km/h | 0% |
| 35 像素 | 跳过复检 | 0 km/h | **45%** |
| 34 像素 | 检出模拟近车 | 0 km/h | **45%** |

复检条件的分界点恰好在 34.56 像素。第二行说明了一条误刹路径，第三行说明为什么不能直接把大框全部丢掉。表中的百分比是模拟程序的制动请求。游戏中那次误刹的触发原因还没有确定。

## 一起解决三个问题

| 任务 | 怎么帮忙 |
| --- | --- |
| [#1 前视误刹](https://github.com/wugu380-ctrl/EVO-Atlas/issues/1) | 换一个分辨率或一组检测框，试着消除误刹，同时保留近车制动。 |
| [#2 急弯转向延迟](https://github.com/wugu380-ctrl/EVO-Atlas/issues/2) | 分别增加 0、40、80 毫秒指令延迟，比较左弯和右弯的横向偏差。 |
| [#3 第一次试跑](https://github.com/wugu380-ctrl/EVO-Atlas/issues/3) | 不用写代码，试试能否启动和完成一圈，告诉我们哪里看不懂。 |

可以直接用中文评论。[参与说明](CONTRIBUTING.md)里有反馈格式。请不要提交个人遥测、游戏文件、账号信息或完整日志。

## 在 Windows 上跑一圈

使用 Windows x64、带 Tcl/Tk 的 CPython 3.12 x64 和 PowerShell。在解压后含有 `bootstrap.ps1` 的目录运行以下命令。

```powershell
.\bootstrap.ps1
$py = '.\.venv\Scripts\python.exe'
& $py -B -X utf8 .\examples\lap.py --svg lap.svg
& $py -B -X utf8 .\client\copilot.py --demo
```

第一步会创建独立环境、安装依赖并运行测试，首次安装需要访问软件包源。点「开始模拟刷圈」后，车辆会沿合成路线行驶，完成一圈后停下。生成的 `lap.svg` 可以用浏览器打开。参考模拟以 20 Hz 运行，路线长 1,004.82 米，模拟用时 46.50 秒，最高速度 138.40 km/h。

<details>
<summary>系统限制脚本执行时，手动准备环境</summary>

```powershell
py -3.12 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install --only-binary=:all: -r requirements.txt
& $py -m pip install --only-binary=:all: --no-deps -r requirements-capture.txt
& $py -B -X utf8 -m unittest discover -s tests
```

如果 `python` 指向 64 位 Python 3.12，可以用它代替 `py -3.12`。采集依赖单独安装，避免两套 OpenCV 共用同一模块。此时 pip 可能仍然报告缺少带界面的 OpenCV。完成后运行上面的两条示例命令。

</details>

<details>
<summary>在本机构建演示程序</summary>

```powershell
.\bootstrap.ps1 -Installer
.\dist\AtlasResearch.exe --demo
```

需要 Windows 的 .NET Framework 4.x C# 编译器。构建过程会检查安装包内的文件摘要，不会实际安装。默认没有外部检测权重，自检结果里的 `"vision": null` 表示跳过了模型推理。

</details>

## 已验证到哪一步

- **公开版**基于 0.16.2。Windows 本机 252 项自动化测试通过，编译后的程序完成一圈离线演示，安装包内置校验通过。尚未在另一台电脑全新安装。
- **公路测试**仍在排查误刹和偏离路线。最终修订版尚未在游戏内跑完这条公路路线，其他车型、道路和车流条件也有待验证。

公开版不含游戏资源包读取器、地图、个人驾驶数据、视觉权重、驱动或二进制安装包。仅供离线模拟研究。禁止用于联机比赛或现实车辆。

[模块清单](PROJECT.md) · [第三方说明](THIRD_PARTY.md) · [文件校验](FILES.sha256)

本项目独立开发，与游戏厂商无官方隶属关系。目前没有为项目指定开源许可证。
