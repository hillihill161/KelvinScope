# 开尔文电流采样示范板（5 mΩ 2512 + INA240A1D 改板前后对比）

本目录收录一块专为评委与新用户演示设计的原创双层开尔文（Kelvin）电流采样示范板，提供**改板前（`before/`：典型共铜错接）**与**改板后（`after/`：焊盘内侧四线开尔文引出）**两版完整 `.eprj3` 工程。

主功率路径采用**顶层实心大电流铜块（`FILL`）+ 底层实心功率回流地（`FILL`）**，不含动态覆铜（`POUR`），因此无需外部覆铜凭据即可在 Windows / Linux 上 100% 离线开箱复现解析、有限元求解、取样点优化与改板对比。

## 目录结构

- [before/](before/)：改板前反面教材工程（`kelvin-shunt-demo.eprj3`、`pcb/PCB1.epcb2`、`sch/Schematic1/P1.esch2`、`sch/Schematic1/Schematic1.ecfg`）
- [after/](after/)：从 `before/` 完整复制后，仅修改 `VIN` / `VOUT` 两条顶层采样走线而成的正面优化工程
- [solve-config.json](solve-config.json)：供 `kelvinscope solve` 直接使用的双层差分求解配置（不含 `optimization` 字段）
- [config.json](config.json)：在相同双层差分参数基础上附加 `optimization` 参数（`mode = "pad_edge"`），供 `kelvinscope optimize`、`compare` 与桌面 GUI 使用

## 电路原理与板级结构

- **PCB 规格**：`PCB1`（UUID `60aeddd8ea745ae1`），`45.72 × 30.48 mm`（`1800 × 1200 mil`）标准双层板（`L1` 顶层 / `L2` 底层），四角带 4 个 M3 安装孔（`MH1`–`MH4`）及清晰丝印标题、规格框与电流流向箭头。
- **核心器件清单**：
  - `J1`（2-pin 5.08 mm 功率输入端子）：`Pin 1 = VIN`、`Pin 2 = GND`
  - `J2`（2-pin 5.08 mm 负载输出端子）：`Pin 1 = VOUT`、`Pin 2 = GND`
  - `R1`（2512 封装高功率金属箔分流电阻，`5 mΩ` / `0.005 Ω`，`WSLP25125L000FEA`）：`Pin 1 = VIN`、`Pin 2 = VOUT`，两焊盘尺寸 `2.18 × 3.40 mm`，内侧面对面间距 `3.00 mm`
  - `U1`（`INA240A1D`，SOIC-8 电流检测放大器，增益 `20 V/V`）：`Pin 8 (IN+) = VIN`、`Pin 1 (IN-) = VOUT`、`Pin 6 (VS) = VCC`、`Pin 7 (REF1) = VCC`、`Pin 3 (REF2) = GND`、`Pin 2 (GND) = GND`、`Pin 5 (OUT) = ISENSE_OUT`、`Pin 4 = NC`（`REF1=VCC / REF2=GND` 构成 `VCC/2` 双向零点基准）
  - `C1`（0603 `100 nF` 去耦电容）：紧邻 `U1` 供电端 `VCC`–`GND`
  - `J3`（3-pin 2.54 mm 模拟输出排针）：`Pin 1 = VCC`、`Pin 2 = ISENSE_OUT`、`Pin 3 = GND`
- **功率载流路径**：`J1.1 (VIN)` → 顶层 `4.57 mm` 宽实心铜块 → `R1.1` → `R1 (5 mΩ)` → `R1.2` → 顶层 `4.57 mm` 宽实心铜块 → `J2.1 (VOUT)`；回流地 `GND` 经底层 `4.06 mm` 宽实心铜块连通 `J1.2`、`J2.2` 与信号地过孔。

## 改板前后差异（`before/` → `after/`）

两版工程的 PCB UUID、板框、叠层、器件、焊盘、网络清单、3 块实心功率 `FILL`、过孔及丝印均保持 100% 不变，**仅修改顶层 `VIN`（`IN+`）与 `VOUT`（`IN-`）两条 `10 mil` 采样走线**（`track_counts: deleted = 6, added = 8`，`unrelated = []`）：

| 版本 | `IN+` (`VIN`) 取样落点 | `IN-` (`VOUT`) 取样落点 | 工程含义 |
|---|---|---|---|
| `before/`（反面教材） | 搭在 `VIN` 主载流铜块外侧上边缘 `(17.018, 14.986) mm` | 搭在 `VOUT` 主载流铜块外侧上边缘 `(28.702, 14.986) mm` | 常见新手错接，采样点与分流焊盘之间串联显著共铜压降 |
| `after/`（四线开尔文） | 直连 `R1.1` 焊盘面对面内侧边缘中点 `(21.361, 12.700) mm` | 直连 `R1.2` 焊盘面对面内侧边缘中点 `(24.359, 12.700) mm` | 按 KelvinScope 推荐改接至焊盘内侧零电流阴影区，全程不碰功率铜块 |

## 数值模型计算结果（`±10 A` / `0 A` 工况）

以下结果由 KelvinScope 在本目录工程上离线计算得到（三档网格 `0.35 / 0.22 / 0.14 mm`，两版均满足 `status == "stable"`）：

| 工况 | 理想压降 | `before/` 读数与误差 | `optimize` 预测误差 | `after/` 独立复算读数与误差 | 实际改善幅度 |
|---|---|---|---|---|---|
| 零电流 (`0.0 A`) | `0.000 mV` | `0.000 A`（`0.00 mA`） | `0.00 mA` | `0.000 A`（`0.00 mA`） | —（零流不输出百分比） |
| 正向满载 (`+10.0 A`) | `+50.000 mV` | `+11.133 A`（`+1133.35 mA`，`+11.33%`） | `+2.44 mA` | `+10.002 A`（`+2.44 mA`，`+0.024%`） | **`99.78%`** |
| 反向满载 (`-10.0 A`) | `-50.000 mV` | `-11.133 A`（`-1133.35 mA`，`+11.33%`） | `-2.44 mA` | `-10.002 A`（`-2.44 mA`，`+0.024%`） | **`99.78%`** |

- **`before/` 误差贡献拆解（`+10.0 A`）**：理想分流压降 `50.000 mV`，正端 `IN+` 附加共铜压降 `+2.833 mV`，负端 `IN-` 附加共铜压降 `+2.833 mV`，模型差分电压 `55.667 mV`。
- **`after/` 误差贡献拆解（`+10.0 A`）**：理想分流压降 `50.000 mV`，正端与负端附加压降均降至 `+6.10 µV`，模型差分电压 `50.012 mV`；实际焊盘入线落点与优化推荐点距离仅 `0.031 mm`。

## 嘉立创 EDA 专业版 `4.1.126` 实机验证记录

两版工程均已使用大陆版嘉立创 EDA 专业版 `4.1.126.e878aa07`（半离线独立隐藏会话）完成以下核验：

- `lceda-pro format validate`：两版 `pcb/PCB1.epcb2`、`sch/Schematic1/P1.esch2`、`sch/Schematic1/Schematic1.ecfg` 全部为 **`0 error, 0 warning`**；
- 实机打开加载：原理图 `P1` 与 PCB `PCB1` 全部器件（10 颗）、焊盘（23 个）、走线（`before` 30 段 / `after` 32 段）、过孔（3 个）、实心铜块（3 块 `FILL`）与丝印（12 文本 + 4 折线）完整加载；
- 客户端 DRC：两版原理图 DRC 均为 **0 错误、0 警告**；两版 PCB 详细 DRC 均为 **`passed`（0 错误、0 警告，间距/物理/连接/网表等 8 类检查全通过）**；
- 保存回读兼容性：两版副本经客户端打开、保存、重开回读后，仍可完整通过 KelvinScope `parse` / `solve` / `optimize` / `compare` 全流程。

## 显式模型假设与边界

| 类别 | 来源 | 说明 |
|---|---|---|
| 板几何、双层连通、器件与 `R1 = 0.005 Ω` | 工程提取 + 4.1.126 客户端 DRC | `J1.1`/`J2.1`、`R1.1`/`R1.2`、`U1.8`/`U1.1` |
| 叠层与材料 | 显式 `assumption` | 标准 1.6 mm 双面板：`L1/L2 = 35 µm`、孔壁镀铜 `20 µm`、`rho = 1.75e-8 Ω·m` |
| 分流电阻焊料接触区 | 显式 `assumption` | 2512 两端电极接触建模为焊盘偏外侧 `1.0 × 2.4 mm` 等电位子域（`contact_mm = [±0.35, 0, 1.0, 2.4]`），不建模焊锡空洞、引线阻抗、器件 1% 容差及温漂 |
| 激励工况 | 显式 `assumption` | `0.0 A`、`+10.0 A`、`-10.0 A`（零电流仅报告绝对误差） |
| 实板物理测量校准 | **无** | 本工程为原创教学示范板，尚未打样焊接通电实测；上述结果**仅为数值模型输出，不代表实板校准或量产投产依据** |

## 离线复现命令

在 `KelvinScope` 根目录执行（输出请指向独立临时目录，避免污染 `examples/`）：

```powershell
.\.venv\Scripts\kelvinscope.exe parse examples/showcase/kelvin-shunt-demo/before -o runs/kelvin-demo-parse-before
.\.venv\Scripts\kelvinscope.exe parse examples/showcase/kelvin-shunt-demo/after -o runs/kelvin-demo-parse-after
.\.venv\Scripts\kelvinscope.exe solve examples/showcase/kelvin-shunt-demo/before --config examples/showcase/kelvin-shunt-demo/solve-config.json -o runs/kelvin-demo-solve-before
.\.venv\Scripts\kelvinscope.exe optimize examples/showcase/kelvin-shunt-demo/before --config examples/showcase/kelvin-shunt-demo/config.json -o runs/kelvin-demo-opt
.\.venv\Scripts\kelvinscope.exe compare examples/showcase/kelvin-shunt-demo/before examples/showcase/kelvin-shunt-demo/after --config runs/kelvin-demo-opt/config.json --recommendation runs/kelvin-demo-opt/recommended.json -o runs/kelvin-demo-compare
```
