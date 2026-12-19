# 便携演示包的第三方许可

包内保留原始 CPython `runtime/LICENSE.txt`，以及 NumPy、SciPy、Shapely、PySide6 Essentials（含 Qt）和 shiboken6 wheel 的完整 `*.dist-info` 目录，其中包含各项目及所捆绑动态库的许可。不要删除这些目录。

KelvinScope 本体源码采用 MIT 许可证（完整文本见根目录 `LICENSE`）。除随附并完整保留原始 MIT 许可证与版权声明的公开示范工程 `examples/showcase/b41-ina219/` 外，本便携包不包含任何其他第三方或私人 `.eprj3` 工程样本，亦不包含 GPL/AGPL/CC-BY-NC 源码；随包分发的运行时与第三方依赖（含采用 LGPLv3 的 PySide6 Essentials / Qt 及 NumPy、SciPy、Shapely 等）均完整保留其原始许可与 `*.dist-info` 目录。

## 随附第三方开源示范工程

- **`examples/showcase/b41-ina219/`**（*B41 低压功耗与温漂记录仪*，4 层板 `INA219 + R10 0.10 Ω`）：源自开源仓库 `dreamnotenough/wish2board`（commit `2fe2cb4624f22c3d8378d6db20075fbad8371b29`），采用 MIT 许可证，`Copyright (c) 2026 dreamnotenough`。完整许可全文见 `examples/showcase/b41-ina219/LICENSE.md`，再分发须保留该许可与版权声明。

该包包含数值与桌面运行依赖。Gerber 独立校验和 pytest 使用源码交付中的测试锁文件。读取 `.eprj2` 仍需要用户另装嘉立创 EDA 客户端及 CLI。公开 `.eprj3` 演示完全离线运行。

SHA-256 清单用于发现文件丢失和意外修改，不提供发布者身份认证。
