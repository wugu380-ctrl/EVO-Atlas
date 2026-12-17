# 项目清单

公开版以离线研究为主。命令行入口只开放演示与自检。早期单人驾驶原型的会话和设备适配代码供阅读、模拟及测试使用。包内没有游戏资源读取器。

| 目录或文件 | 用途 |
| --- | --- |
| `client/copilot.py` | 图形界面、前台提示与纯合成离线演示 |
| [examples/false_brake.py](examples/false_brake.py) | 合成座舱检测框、近车对照和制动响应 |
| [examples/lap.py](examples/lap.py) | 运行合成单圈并生成首页的路线与速度曲线 |
| `client/session.py`、`solo.py`、`city_noa.py` | 驾驶授权、交还、车道锁定与分段许可 |
| `client/steering_check.py`、`brake_hold.py` | 停车起步前的转向校验、引导中断后的限时制动 |
| `client/navigation.py`、`journey.py`、`entryhint.py`、`native_nav.py` | 公路规划、全程只读预览、手动汇入提示和游戏地标匹配 |
| `client/pilot.py`、`attack.py`、`traffic.py`、`simdrive.py` | 路线跟踪、弯道规划、交通约束与离线运动学模型 |
| `client/lookout.py`、`game_frames.py`、`road_paint.py`、`traffic_vision.py`、`around_view.py` | 游戏窗口新帧、道路标线证据、车辆检测与周边方向提示 |
| `client/risk_model.py`、`client/risk_model.json`、`training/train_risk.py` | 合成场景预警模型、固定系数及可重建训练流程 |
| `client/evo_io.py`、`controls.py`、`profile_check.py`、`fresh_profile.py` | 本地遥测、按键、驾驶预设核对和虚拟设备输出 |
| `client/maps_cache.py`、`cardata.py`、`trackdata.py`、`eifel.py` | 离线数值快照、车型与赛道查询、三维车道连接 |
| `client/lapbook.py`、`lapdesk.py`、`exchange.py` | 本地学习和经用户确认的摘要交换 |
| `server/` | 可选本机回环服务和独立离线研究工具。生成的数据库及报告不入库 |
| `tests/` | 合成单元测试、控制器模拟、临时回环联调和无界面演示验证 |
| `bootstrap.ps1`、`requirements*.txt`、`build.py` | 虚拟环境、依赖清单和 Windows 构建流程 |
| `installer/` | 当前用户安装器 C# 源码与应用清单，不含驱动安装逻辑 |
| `notices/`、`THIRD_PARTY.md` | 外部依赖、格式参考与上游许可说明 |

## 构建范围

- 安装器不嵌入 vJoy，也不会尝试启动外部驱动安装器。使用程序自身的默认图标，不附带图像素材。
- 坐标输入示例使用合成值。仓库不含缓存、日志、游戏包、地图或个人驾驶记录。
- 不附带本机游戏路网生成的 `starter.json`，相关基准缺失时显示不可用。保留模拟数据测试和缺失回退测试。
- 维修区辅助需要额外的旧版校验模块，本分支明确拒绝维修区接管。
- 示例直接注入合成检测框，跳过模型推理。合成预警参数是本项目训练代码生成的纯数值文件，不包含车辆轨迹或图像。
- 用 `python -X utf8 examples/lap.py --svg docs/lap.svg` 重新生成单圈图。编译器、运行库、路径和时间戳可能使不同机器的 EXE 摘要不同。
