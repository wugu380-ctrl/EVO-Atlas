# 权利边界与第三方来源

本项目尚未指定开源许可证，也不授予第三方软件、模型、游戏文件或商标的分发权。本项目独立开发，与 Assetto Corsa EVO 的厂商无官方隶属关系。

## 源码未包含的外部文件

| 组件 | 用途和来源 |
| --- | --- |
| Assetto Corsa EVO | 离线演示不需要游戏。本次发布排除了游戏资源包读取代码。参阅 [EVO 使用协议第 6.C 条](https://store.steampowered.com/eula/3058630_eula_0)。本仓库没有游戏文件、地图、路线缓存、驾驶记录或截图。 |
| YOLOX-Tiny | 原型的视觉模块可使用 [YOLOX 0.1.1rc0](https://github.com/Megvii-BaseDetection/YOLOX/releases/tag/0.1.1rc0) 的外部模型。仓库仅保留 [来源与摘要](notices/YOLOX-MODEL.txt) 和 [上游许可文本](notices/LICENSE-YOLOX.txt)。请自行确认权重的使用条件。 |
| vJoy | 原型的控制适配器使用虚拟设备，离线演示不需要驱动。可查阅 [vJoy 2.2.2.0 发布页](https://github.com/BrunnerInnovation/vJoy/releases/tag/v2.2.2.0) 和 [上游许可](https://github.com/BrunnerInnovation/vJoy/blob/v2.2.2.0/LICENSE.txt)。项目不打包该程序、驱动或 DLL。 |

## 依赖与格式参考

运行依赖为 CPython、Tcl/Tk、NumPy、SciPy、OpenCV 和 Windows Capture。打包使用 PyInstaller 及其依赖，安装器使用 Windows 的 .NET Framework C# 编译器。依赖包各自的许可、版权声明和运行库条款仍然适用。本仓库仅提供安装清单。自行发布编译结果前，应对实际打包的第三方组件逐一核对并附相应声明。

项目开发参考了 [EVO 共享内存说明](https://steamcommunity.com/sharedfiles/filedetails/?id=3707421508)、[live-telemetry-evo](https://github.com/albertowd/live-telemetry-evo)、[AC-EVO-Paddock](https://github.com/mkulacki/AC-EVO-Paddock) 和 [Protocol Buffers 编码说明](https://protobuf.dev/programming-guides/encoding/)。引用这些资料不代表相关作者或游戏厂商认可本项目。
