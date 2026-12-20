# KelvinScope

KelvinScope 0.8.0 离线读取嘉立创 EDA 专业版 `.eprj3` 文件夹工程，重建铜箔几何并分析直流电流采样误差。项目采用 [MIT 许可证](LICENSE)。

## Windows 桌面版

完整解压 Windows x64 本地测试包，双击 `KelvinScope.cmd`。欢迎页将内置示例分为 **真实 PCB 示范（推荐先试）** 与 **数值与算法验证基准** 两组：推荐先体验三联真实示范——① **开尔文采样示范板 / 错接优化与改板对比**（单路 2512 共铜错接 → 开尔文改线），② **双路共地采样板 / 跨通道串扰与消耦改板**（双路共地回流串扰矩阵 → 四线消耦改板），③ **4 层 INA219 功耗板 / 真实多层场图与取样优化**（自动携带同版 4.1.126 Gerber 覆铜凭据）。全部 6 个公开示例均在本机离线计算。原始工程只读，Ctrl+S 将配置与结果保存成独立的 `.kscope` 文件。恢复时仍需原始工程和对应外部凭据。

开发版完成下方安装后，在项目目录双击同名脚本，或运行 `.\.venv\Scripts\python.exe -B -X utf8 -m kelvinscope.gui`。已有独立 Python 环境也可通过 `python -m pip install -e ".[desktop]"` 安装。桌面模块使用 PySide6 Essentials 和 Qt 原生画布，求解及改板复算由独立进程调用原 CLI。命令行基础安装仍可独立使用。

详见[桌面使用说明](docs/桌面使用说明.md)和[交付与复现](docs/交付与复现.md)。本版支持单层 FVM、多层 FEM、双通道响应矩阵和差分误差归因。推荐只表示模型条件下的局部试引。完整布线、DRC 与实板测量需另行核验。项目、截图及报告可能包含私人设计与本机路径。

## 工程支持范围

**项目以当前版本的 `.eprj3` 文件夹工程为主要输入，不要求兼容旧版工程。** 旧版工程的兼容率不作为版本验收或发布条件。

现有 `.eprj2` 单文件导入功能可选，需另装专业版客户端及 CLI。由旧工程转换的 `.eprj3` 也可能保留旧版 PCB 记录。两类工程均不保证完整解析或求解。任何工程的导电几何、覆铜或连通性无法核实时，程序会给出诊断并停止受影响的定量计算。

本版的算法变化、复算字段与兼容性限制见[更新记录](CHANGELOG.md)。

## 独立复现

在解压的项目目录打开 PowerShell。以下命令不依赖开发者目录、个人工程或系统已安装的 Python 包。需要 Windows x64 和 CPython 3.14，其他平台尚未验证本轮依赖锁。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-win-amd64-cp314.lock
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-build.lock
.\.venv\Scripts\python.exe -m pip install --no-deps --no-build-isolation .
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q --fail-on-skip
.\.venv\Scripts\python.exe -B -X utf8 -m tools.public_demo --output-root runs
```

演示新建 `runs/demo-*`，入口为其中的 `index.html`。每次运行保留独立结果，工程输入只读。

| 分组 | 自带示例 | 检查内容 |
|---|---|---|
| **真实 PCB 示范（推荐先试）** | [开尔文采样示范板](examples/showcase/kelvin-shunt-demo/README.md) | 原创双层 5 mΩ 2512 + INA240A1D 示范板（`before/` 共铜错接 vs `after/` 四线开尔文引出），预绑定改板工程，离线一键走通求解、优化与改板对比闭环 |
| **真实 PCB 示范（推荐先试）** | [双路共地采样板](examples/showcase/dual-shunt-crosstalk/README.md) | 原创双层双路 5 mΩ 2512 + 双 INA240A1D 共地回流示范板（`before/` 共地串扰 vs `after/` 四线消耦），预绑定改板工程，离线演示跨通道响应矩阵、零流串扰消除与改板对比 |
| **真实 PCB 示范（推荐先试）** | [4 层 INA219 功耗板 (B41)](examples/showcase/b41-ina219/README.md) | 第三方 MIT 开源 4 层板（`dreamnotenough/wish2board`，`INA219 + R10 0.10 Ω`），附 4.1.126 Gerber 覆铜凭据（`pour-proof.json`）与显式 `assumption` 工况，用于多层场图与局部取样优化的数值模型演示（无实板校准） |
| 数值与算法验证基准 | [基准 1：矩形铜条](examples/fem/K01-Bar/) | 0.5 mΩ 解析参考与有限元交叉核对 |
| 数值与算法验证基准 | [基准 2：双通道试片](examples/fem/KS-Layers/) | 共用载流铜段的响应矩阵与零电流耦合 |
| 数值与算法验证基准 | [基准 3：极简改线夹具](examples/revision/README.md) | 推荐点优化、单条实际走线修改及独立复算 |

**致谢与边界说明**：`examples/showcase/kelvin-shunt-demo/` 与 `examples/showcase/dual-shunt-crosstalk/` 为 KelvinScope 原创示范板；`examples/showcase/b41-ina219/` 源自开源项目 `dreamnotenough/wish2board`（MIT 许可证，`Copyright (c) 2026 dreamnotenough`，完整许可文本见 [LICENSE.md](examples/showcase/b41-ina219/LICENSE.md)）；后三例为合成数值算法基准夹具。**所有示范板与验证基准均仅属数值模型验证，采用显式声明的材料、叠层、接触区与激励假设，未做实板物理测量校准，不能直接作为投产依据。**上述示例均可离线运行，无需 EDA 客户端或网络。

## 命令行

```powershell
.\.venv\Scripts\kelvinscope.exe --help
.\.venv\Scripts\kelvinscope.exe render examples/fem/KS-Layers --pcb K03-dual -o runs/board
.\.venv\Scripts\kelvinscope.exe solve examples/fem/K01-Bar --config examples/dc/bar.json -o runs/bar
.\.venv\Scripts\kelvinscope.exe solve examples/fem/KS-Layers --config examples/dc/dual.json -o runs/dual
```

输出目录须为新的空目录。`compare` 的完整调用及输入校验由演示执行，结果包含 JSON、CSV、场图和离线 HTML。

## 批量核验

在项目目录运行下例。清单和第三方工程由用户单独保管，不随候选包提供。

```powershell
.\.venv\Scripts\kelvinscope.exe batch --manifest ..\samples\github_eprj3\inventory.json --output runs\dev-01 --workers 2 --timeout 900
```

仅处理显式标为 development 的记录。中断后用原参数追加 `--resume`。查看输出中的 `真实工程批量测试报告.html`。阶段、证据和状态说明见[批量核验](docs/批量核验.md)。没有明确工况时只列缺项，不会自动设置实际电流或材料。

## 差分模型的局部网格复核

默认仍按 `steps_mm` 逐档重新剖分。需要复核接触区附近的敏感结果时，可在差分配置中增加 `adaptive_vertices`，从最后一档背景网格开始局部加密。下面的设定适用于随附的改线试片。

```json
{
  "steps_mm": [0.25],
  "adaptive_vertices": [1500, 2500, 4500]
}
```

把这两个字段并入 [改线配置的副本](examples/revision/config.json)。原板与改板都使用同一份设置。运行 `optimize` 后，把它导出的配置和推荐文件一起交给 `compare`。局部加密已绑定起始网格，不能再叠加 `--refine-mm`。单独 `solve` 时去掉优化专用的 `optimization` 字段。

目标是合并等电位节点前全板的顶点总数。给出 3 至 8 个正整数，首档须大于背景网格顶点数，后续每档至少增加 25%，最高 181,000。原三角形按共享边中点细分，单位激励和差分探针伴随场的残差决定优先细分的边。前几轮分别最多标记 2,048、4,096 和 8,192 条边，随后每轮最多 14,000 条。每轮重新绑定电极、孔壁与探针，再按更新的场选择下一批。求解器用支路电流残差校正电位，仍独立检查守恒、叠加和归因闭合。

局部加密要求末三档的两次相邻变化和首末变化均不超过 1%。报告的 `step_mm` 指背景步长，`vertices` 是实际顶点数，`nodes` 是电极与孔壁合并后的节点数，`span_change` 比较本档与前两档中的较早一档。默认模式同样显示跨档变化，仍按原末两档门槛判定。两种剖分可能给出不同的误差估计，关键设计应另换起始步长复核。

## 隔离副本重铺与同版覆铜复验

离线解析绝不用 `POUR` 边框替代实体铜面，也不会修改原始工程。对于 `editVersion = 4.1.126` 且覆铜缓存早于版图或缺少制造层证明的 `.eprj3` 工程，可在安装并连通同版嘉立创 EDA 专业版 CLI（`HALF_OFFLINE` 或 `OFFLINE`）的本机，对**隔离副本**运行同版重铺与制造层核验，生成可追溯的 `pour-proof.json`：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m tools.verify_pours 隔离副本工程目录 --output runs\pour-proof.json
.\.venv\Scripts\kelvinscope.exe solve 隔离副本工程目录 --config 工况.json --pour-proof runs\pour-proof.json -o runs\solve-out
```

`tools.verify_pours` 仅在编辑器项目根目录下的临时隐藏会话副本中执行重铺、保存、重开、DRC 与毫米制 Gerber/钻孔导出，逐层核对对称差 `< 0.001`、铜岛一一对应与镀孔/端点接触，结束时仅关闭本次 CLI 会话，原工程保持只读。对尚未获得同版制造层标定的编辑版本（例如 `4.1.128`），解析器与凭据校验保持安全阻断。

## 测试与交付

0.8.0 在 Windows x64（CPython 3.14.7）上完成全量回归：代码静态检查（`ruff check src tests`）0 告警；公开全量测试与显式私有回归 0 失败 / 0 跳过；历史隔离基线 3/3 通过；并在 MIT 许可外部 4 层开源工程 `KS-GH-019` 的 4.1.126 隔离副本上完成了同版 Gerber 覆铜复验（4 层铜面与钻孔对称差均 `< 1e-4`）及 `assumption` 假设工况下的多层差分求解、取样点优化与 CLI/GUI 一致性闭合。结论仍限于数值模型条件，未做实板物理测量校准。

默认测试只读取仓库自带资料。完整授权工作区中的历史私有回归另行显式启用，缺少资料时立即失败。公开源码候选包不包含私有回归代码和私有数据。浏览器故障回归、离线 wheel 安装、源码候选包及便携包的构建方法见[交付与复现](docs/交付与复现.md)。

便携包内含 CPython、Qt、NumPy、SciPy、Shapely，解压后运行 `SELF-TEST.cmd` 自检，双击 `KelvinScope.cmd` 启动 GUI 或另用 `RUN-DEMO.cmd` 生成报告。便携包仅支持 Windows x64。`.eprj2` 导入仍需本机 EDA 客户端及 Gerber 校验依赖，便携演示包只提供离线 `.eprj3` 链路。

## 验证边界

- 受控单层直流案例有解析参考和独立数值回归。多层薄片与镀孔模型已有软件测试，实际材料、接触区和工况须由使用者确认，尚无实板校准。
- 不支持的导电图元、缺失或过期的覆铜、网络接触冲突均保留可定位诊断。DRC 通过不能代替铜区和端口重建验证，部分旧板仍会被拒算。
- 网格末两档变化门槛为 1%，KCL 和功率闭合门槛为 `1e-8`。这些检查不能证明相对真实物理模型的绝对误差。
- 推荐文件会回到原场核对坐标、响应及冗余读数。SHA-256 用于检测输入变化及意外损坏，不提供签名认证。
- 本仓库本体源码采用 [MIT 许可证](LICENSE)。源码候选包与便携包仅包含 KelvinScope 自身代码、原创示范板（`examples/showcase/kelvin-shunt-demo/`、`examples/showcase/dual-shunt-crosstalk/`）、合成算法基准及已署名并完整保留 MIT 许可证的第三方开源示范工程（`examples/showcase/b41-ina219/`，来源 `dreamnotenough/wish2board`），不含其他第三方 `.eprj3` 样本或私人工程；便携包内置运行时、依赖与第三方示范工程均保留原始许可声明（见 `portable/THIRD-PARTY-NOTICES.md`）。
- 外部开源工程（如 `KS-GH-019`）与私人工程（如 `FOC_1123_R02`）的定量闭环均基于显式声明的 `assumption` 铜厚、接触区与激励条件，**尚无实板物理测量校准**，不得将模型预测等同于实测结果。
