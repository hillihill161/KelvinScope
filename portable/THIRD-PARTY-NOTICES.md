# 便携演示包的第三方许可

包内保留原始 CPython `runtime/LICENSE.txt`，以及 NumPy、SciPy、Shapely、PySide6 Essentials（含 Qt）和 shiboken6 wheel 的完整 `*.dist-info` 目录，其中包含各项目及所捆绑动态库的许可。不要删除这些目录。

KelvinScope 的项目公开许可尚未指定。本次生成物用于本地验收，未授权公开发布。第三方许可的保留不表示已完成整个项目的公开分发审查。

该包包含数值与桌面运行依赖。Gerber 独立校验和 pytest 使用源码交付中的测试锁文件。读取 `.eprj2` 仍需要用户另装嘉立创 EDA 客户端及 CLI。公开 `.eprj3` 演示完全离线运行。

SHA-256 清单用于发现文件丢失和意外修改，不提供发布者身份认证。
