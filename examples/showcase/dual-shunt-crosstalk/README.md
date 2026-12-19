# 双路共地功率采样示范板（跨通道串扰与消耦改板）

本目录收录 KelvinScope 原创设计的第 3 块真实双层示范板，聚焦多路电源 / 电机驱动中最典型的**双通道低侧共地回流跨通道串扰**问题，提供**改板前（`before/`：共地铜排错接引起明显零流串扰）**与**改板后（`after/`：各自焊盘内侧四线开尔文引出实现消耦）**两版完整 `.eprj3` 工程。

主功率路径采用**顶层实心大电流铜块（`FILL`）+ 底层实心模拟地条（`FILL`）**，不含动态覆铜（`POUR`），无需外部覆铜凭据即可在 Windows / Linux 上 100% 离线开箱复现解析、双通道差分求解、跨通道响应矩阵分析、取样点优化与消耦改板对比。

## 目录结构

- [before/](before/)：改板前反面教材工程（`dual-shunt-crosstalk.eprj3`、`pcb/PCB1.epcb2`、`sch/Schematic1/P1.esch2`、`sch/Schematic1/Schematic1.ecfg`）
- [after/](after/)：从 `before/` 完整复制后，仅修改顶层 4 条 `12 mil` 采样走线而成的消耦优化工程
- [solve-config.json](solve-config.json)：供 `kelvinscope solve` 直接使用的双通道共享回流差分求解配置（不含 `optimization` 字段）
- [config.json](config.json)：在相同参数基础上附加 `optimization` 参数（`mode = "pad_edge"`、`radius_mm = 5.0`、试引线宽 `width_mm = 0.25`），供 `kelvinscope optimize`、`compare` 与桌面 GUI 使用（板内实际布线采样线宽为 `12 mil` ≈ `0.305 mm`）

## 电路原理与板级结构

- **PCB 规格**：`PCB1`（UUID `cc4fda1b54867d2b`），`55.88 × 40.64 mm`（`2200 × 1600 mil`）标准双层板（`L1` 顶层 / `L2` 底层），四角带 4 个 M3 安装孔（`MH1`–`MH4`）及丝印标题、A/B 通道标识、公共回流母排标识与电流流向箭头。
- **核心器件清单（14 颗）**：
  - `J1`（2-pin 5.08 mm 功率输入端子，`CH_A`）：`Pin 1 = INA`、`Pin 2 = GND`
  - `J2`（2-pin 5.08 mm 功率输入端子，`CH_B`）：`Pin 1 = INB`、`Pin 2 = GND`
  - `J3`（2-pin 5.08 mm 公共低侧回流端子）：`Pin 1 = PGND_RET`、`Pin 2 = GND`（功率回流 `PGND_RET` 与模拟参考地 `GND` 在板内分网，外部电源端单点汇接）
  - `R1`、`R2`（2512 封装高功率金属箔分流电阻，`5 mΩ` / `0.005 Ω`，`WSLP25125L000FEA`）：`R1` 接 `INA`–`PGND_RET`，`R2` 接 `INB`–`PGND_RET`，焊盘尺寸 `2.18 × 3.40 mm`，内侧面对面间距 `3.00 mm`
  - `U1`、`U2`（`INA240A1D`，SOIC-8 电流检测放大器，增益 `20 V/V`）：`U1` 测 `CH_A`（`IN+=8/INA`、`IN-=1/PGND_RET`、`OUT=5/OUT_A`），`U2` 测 `CH_B`（`IN+=8/INB`、`IN-=1/PGND_RET`、`OUT=5/OUT_B`），均采用 `REF1=VCC / REF2=GND` 的 `VCC/2` 双向零点基准，`Pin 4 = NC`
  - `C1`、`C2`（0603 `100 nF` 去耦电容）：分别紧邻 `U1`、`U2` 供电端 `VCC`–`GND`
  - `J4`（4-pin 2.54 mm 模拟输出排针）：`Pin 1 = VCC`、`Pin 2 = OUT_A`、`Pin 3 = OUT_B`、`Pin 4 = GND`
- **功率载流路径**：`CH_A` 经 `J1.1 (INA)` → 顶层 `4.57 mm` 宽实心铜块 → `R1` → 对称 Y/T 形公共低侧回流铜排 `PGND_RET`（公共主干宽 `5.08 mm`）→ `J3.1 (PGND_RET)`；`CH_B` 经 `J2.1 (INB)` → 顶层 `4.57 mm` 宽实心铜块 → `R2` → **同一片 `PGND_RET` 公共回流铜排** → `J3.1 (PGND_RET)`。

## 改板前后差异（`before/` → `after/`）

两版工程的 PCB UUID、板框、叠层、全部 14 颗器件、38 个焊盘、网络清单、4 块实心 `FILL`、7 个过孔、非采样走线及丝印均保持 100% 不变，**仅修改顶层 4 条 `12 mil` 采样走线**（`track_counts: deleted = 14, added = 20`，`via_changes = []`，`unrelated = []`，`review = []`）：

| 版本 | `CH_A` (`U1.8` / `U1.1`) 取样落点 | `CH_B` (`U2.8` / `U2.1`) 取样落点 | 工程含义 |
|---|---|---|---|
| `before/`（共地串扰） | `IN+` 搭在 `INA` 铜块上缘 `(15.494, 27.178) mm`；`IN-` 搭在 `PGND_RET` 公共主干上缘 `(40.640, 22.860) mm` | `IN+` 搭在 `INB` 铜块下缘 `(15.494, 13.462) mm`；`IN-` 搭在 `PGND_RET` 公共主干下缘 `(40.640, 17.780) mm` | 两路 `IN-` 共同跨过 `PGND_RET` 汇流后共铜压降段，另一路电流在公共主干上产生的压降直接叠加到零流通道读数中 |
| `after/`（开尔文消耦） | 直连 `R1.1` / `R1.2` 内侧面对面边缘中点 `(19.329, 24.892) mm` 与 `(22.327, 24.892) mm` | 直连 `R2.1` / `R2.2` 内侧面对面边缘中点 `(19.329, 15.748) mm` 与 `(22.327, 15.748) mm` | 按 KelvinScope 优化推荐将两路四线独立引回各自焊盘内侧零电流阴影区，全程不碰功率铜块，彻底断开共地压降耦合 |

## 数值模型计算结果（7 组有符号双路工况）

以下结果由 KelvinScope 在本目录工程上离线计算得到（三档网格 `0.42 / 0.27 / 0.18 mm`，两版均满足 `status == "stable"`，伴随归因闭合误差 `< 4.1e-9 mA/A`）：

### 响应矩阵对比（行：读数通道，列：激励支路）

| 版本 | `CH_A ← CH_A` (对角) | `CH_A ← CH_B` (串扰) | `CH_B ← CH_A` (串扰) | `CH_B ← CH_B` (对角) |
|---|---|---|---|---|
| `before/`（改板前） | `1.43388 A/A`（`+43.39%`） | **`+85.79 mA/A`** | **`+85.82 mA/A`** | `1.43390 A/A`（`+43.39%`） |
| `after/`（消耦后） | `1.00024 A/A`（`+0.024%`） | **`-2.59e-8 mA/A`（≈ `0.00`）** | **`-1.59e-8 mA/A`（≈ `0.00`）** | `1.00024 A/A`（`+0.024%`） |

### 典型工况误差与改善对比

| 工况 (`CH_A / CH_B`) | 通道 | `before/` 读数与误差 (`E0`) | `optimize` 预测误差 (`Ep`) | `after/` 独立复算误差 (`Er`) | 实际改善幅度 |
|---|---|---|---|---|---|
| 零流基准 (`0 A / 0 A`) | `CH_A` / `CH_B` | `0.00 mA` / `0.00 mA` | `0.00 mA` | `0.00 mA` | —（原误差近零） |
| A 路正向单载 (`+10 A / 0 A`) | `CH_A`（满载） | `+14.339 A`（`+4338.77 mA`） | `+2.44 mA` | `+2.45 mA`（`+0.024%`） | **`99.94%`** |
| A 路正向单载 (`+10 A / 0 A`) | `CH_B`（**零流串扰**） | **`+0.858 A`（`+858.17 mA`）** | `0.00 mA` | **`0.00 mA`（`-1.59e-7 mA`）** | **减少 `858.17 mA`（`> 99.99%`，零流不输出百分比）** |
| B 路正向单载 (`0 A / +10 A`) | `CH_A`（**零流串扰**） | **`+0.858 A`（`+857.88 mA`）** | `0.00 mA` | **`0.00 mA`（`-2.59e-7 mA`）** | **减少 `857.88 mA`（`> 99.99%`，零流不输出百分比）** |
| B 路正向单载 (`0 A / +10 A`) | `CH_B`（满载） | `+14.339 A`（`+4339.01 mA`） | `+2.43 mA` | `+2.45 mA`（`+0.024%`） | **`99.94%`** |
| 同向双载 (`+10 A / +10 A`) | `CH_A` / `CH_B` | `+5196.64 mA` / `+5197.18 mA` | `+2.44 mA` / `+2.43 mA` | `+2.45 mA` / `+2.45 mA` | **`99.95%`** |
| 反向双载 (`+10 A / -10 A`) | `CH_A` / `CH_B` | `+3480.89 mA` / `-3480.84 mA` | `+2.44 mA` / `-2.43 mA` | `+2.45 mA` / `-2.45 mA` | **`99.93%`** |

- **`before/` 误差物理拆解**：
  - 在 `0 A / +10 A` 工况下，`CH_A` 实流为 `0 A`，`IN+` 附加压降为 `0.000 mV`，但 `CH_B` 的 `+10 A` 电流流经公共 `PGND_RET` 主干在 `IN-` 落点引入 `+4.289 mV` 共铜压降，等效为 **`+857.88 mA`** 虚假零流读数；
  - 在 `+10 A / +10 A` 同向双载下，公共主干承载 `20 A` 合流，双路最坏误差叠加至 **`5197.18 mA`**；而在 `+10 A / -10 A` 反向双载下，公共主干电流相互抵消，误差降至 `3480.89 mA`——直观说明仅测单组工况会掩盖跨通道串扰。
- **`after/` 落点贴合度**：4 处焊盘入线落点距优化推荐点均仅 `0.031 mm`，预测误差 `2.44 mA` 与独立复算 `2.45 mA` 高度一致。

## 嘉立创 EDA 专业版 `4.1.126` 实机验证记录

两版工程均已使用大陆版嘉立创 EDA 专业版 `4.1.126.e878aa07`（`HALF_OFFLINE` 独立隐藏会话）完成以下核验：

- `lceda-pro format validate`：两版 `pcb/PCB1.epcb2`、`sch/Schematic1/P1.esch2`、`sch/Schematic1/Schematic1.ecfg` 全部为 **`0 error, 0 warning`**；
- 实机打开加载：原理图 `P1` 与 PCB `PCB1` 全部器件（14 颗）、焊盘（38 个）、走线（`before` 59 段 / `after` 65 段）、过孔（7 个）、实心铜块（4 块 `FILL`）与丝印（15 文本 + 2 折线）完整加载；
- 客户端 DRC：两版原理图 DRC 均为 **0 错误、0 警告**；两版 PCB 详细 DRC 均为 **`passed`（`totalCount = 0, failedItems = 0`，间距/物理/连接/网表等 8 类检查全通过）**；
- 保存回读兼容性：两版独立副本经客户端打开、保存、关闭、重开回读后，DRC 仍全通过，且完整通过 KelvinScope `parse` / `solve` / `optimize` / `compare` 全流程（响应矩阵与原件逐项一致）。

## 显式模型假设与边界

| 类别 | 来源 | 说明 |
|---|---|---|
| 板几何、双层连通、器件与 `R1 = R2 = 0.005 Ω` | 工程提取 + 4.1.126 客户端 DRC | `J1.1`/`J2.1`/`J3.1`、`R1.1`/`R1.2`/`R2.1`/`R2.2`、`U1.8`/`U1.1`/`U2.8`/`U2.1` |
| 叠层与材料 | 显式 `assumption` | 标准 1.6 mm 双面板：`L1/L2 = 35 µm`、孔壁镀铜 `20 µm`、`rho = 1.75e-8 Ω·m` |
| 分流电阻焊料接触区 | 显式 `assumption` | 2512 两端电极接触建模为焊盘偏外侧 `1.0 × 2.4 mm` 等电位子域（`contact_mm = [±0.35, 0, 1.0, 2.4]`），不建模焊锡空洞、引线阻抗、器件容差及温漂 |
| 激励工况 | 显式 `assumption` | 7 组双路有符号组合：`(0,0)`、`(+10,0)`、`(0,+10)`、`(-10,0)`、`(0,-10)`、`(+10,+10)`、`(+10,-10)` A（零流通道仅报告绝对误差，不输出相对百分比） |
| 实板物理测量校准 | **无** | 本工程为原创教学示范板，尚未打样焊接通电实测；上述结果**仅为数值模型输出，不代表实板校准或量产投产依据** |

## 离线复现命令

在 `KelvinScope` 根目录执行（输出请指向独立临时目录，避免污染 `examples/`）：

```powershell
.\.venv\Scripts\kelvinscope.exe parse examples/showcase/dual-shunt-crosstalk/before -o runs/dual-crosstalk-parse-before
.\.venv\Scripts\kelvinscope.exe parse examples/showcase/dual-shunt-crosstalk/after -o runs/dual-crosstalk-parse-after
.\.venv\Scripts\kelvinscope.exe solve examples/showcase/dual-shunt-crosstalk/before --config examples/showcase/dual-shunt-crosstalk/solve-config.json -o runs/dual-crosstalk-solve-before
.\.venv\Scripts\kelvinscope.exe optimize examples/showcase/dual-shunt-crosstalk/before --config examples/showcase/dual-shunt-crosstalk/config.json -o runs/dual-crosstalk-opt
.\.venv\Scripts\kelvinscope.exe compare examples/showcase/dual-shunt-crosstalk/before examples/showcase/dual-shunt-crosstalk/after --config runs/dual-crosstalk-opt/config.json --recommendation runs/dual-crosstalk-opt/recommended.json -o runs/dual-crosstalk-compare
```
