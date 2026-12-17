# Help with EVO Atlas · 参与研究

[Pick an open issue](https://github.com/wugu380-ctrl/EVO-Atlas/issues). Comments in English or Chinese are welcome. A small synthetic counterexample can be more useful than a large recording.

## Reports · 反馈

- Say which example you ran, which commit you tried, your OS and Python version.
- Give the smallest synthetic input that demonstrates the problem. Show expected and observed behaviour, including units.
- Remove private paths and account or device identifiers. Please keep game assets, recordings, live telemetry, crash dumps, driver installers, model weights and credentials off GitHub.

欢迎直接用中文留言。写清运行命令、环境、预期和结果。最好用能复现问题的几行合成数据。请勿上传个人路径、设备标识、游戏资源、实测遥测、录像、权重、驱动或密钥。

## Small changes · 提交修改

1. Start with the [Windows setup](README.md#quick-start). Keep changes focused on one behaviour.
2. Include a regression test and a positive control where relevant. Run both commands below from the repository root.
3. In a pull request, link the issue and describe what changed. Report simulated results separately from any earlier game observations. Keep tests independent of game files and devices.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests
.\.venv\Scripts\python.exe -B -X utf8 examples\false_brake.py
```

The source allowlist in `.gitignore` is intentional. If a new source file is missing from `git status`, add only that file or a narrow pattern. The maintainer refreshes `FILES.sha256` for published snapshots.

建议一次修改一个行为，附回归测试和对照组。在 PR 里关联问题，分开写模拟结果与历史游戏观察。文件白名单用于防止误传本机资料。请只提交有权分享的内容。

No project-wide open-source license has been chosen. Please raise any licensing questions before submitting substantial code. 项目暂未选定开源许可，涉及授权的贡献请先在 Issue 中讨论。
