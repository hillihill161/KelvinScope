# B41 低压功耗与温漂记录仪（INA219 + R10 0.10 Ω 公开示范工程）

本目录收录 KelvinScope 的第一个真实板级开源 4 层板公开示范工程，用于离线复现解析、同版 Gerber 覆铜凭据校验、多层直流差分误差分析与局部取样点优化。

## 来源与许可证

- **上游开源工程**：`dreamnotenough/wish2board` — *B41 低压功耗与温漂记录仪*（commit `2fe2cb4624f22c3d8378d6db20075fbad8371b29`）
- **许可证**：MIT License，`Copyright (c) 2026 dreamnotenough`，完整许可全文见同目录 [LICENSE.md](LICENSE.md)（再分发本示范工程须保留该许可与版权声明）。
- 本示范工程的第三方开源版权归原作者所有，与 KelvinScope 本体源码（同为 MIT 许可证，见仓库根目录 `LICENSE`）分开署名。

## 板级结构与采样路径

- **工程目录**：[project/](project/)（仅保留 4 个核心工程文件：`B41 低压功耗与温漂记录仪.eprj3`、`pcb/PCB1.epcb2`、`sch/Schematic1/P1.esch2`、`sch/Schematic1/Schematic1.ecfg`，不含制造压缩包、截图或大体积附属产物）。
- **PCB 规格**：`PCB1`（UUID `7266b5e7117f654b`），`83.82 × 59.69 mm` 4 层板，物理层序 `stack = [1, 15, 16, 2]`（`L1` 顶层、`L15` 内层 1 `GND`、`L16` 内层 2 `V33`、`L2` 底层）。
- **电流采样回路**（工程提取）：
  - 分流电阻：`R10`，标称 `0.10 Ω`（原工程属性 `"0.10R 1%"`，1% 器件容差未建模）；
  - 电流监测芯片：`U3`（`INA219AIDR`），`INP = 8`（`SHP`）、`INM = 7`（`SHM`）；
  - 载流端口：接线端子 `J4.1`（`SHP`，输入源端）→ `R10.1` → `R10.2` → `J4.2`（`SHM`，输出汇端）。

## 4.1.126 元数据规范化与 Gerber 覆铜凭据

为在不放宽 KelvinScope 安全门禁的前提下完成离线复现，[project/](project/) 在零铜箔/走线/焊盘几何变动前提下仅做了 3 项 4.1.126 元数据规范化（`DOCHEAD.editVersion` 由 `2.3.0` 规范为 `4.1.126`、为 10 个无电气网络的机械固定片 `J2..J6 MP1/MP2` 补标准空 `PAD_NET`、按制造层对应关系补内层 `LAYER_PHYS 15/16`），并已在大陆版嘉立创 EDA 专业版 `4.1.126.e878aa07` 独立隐藏会话中完成重铺、保存、重开一致性回读、编辑器 DRC 通过及毫米制 Gerber/钻孔核对：

- 覆铜凭据：[pour-proof.json](pour-proof.json)（`method = kelvinscope/rebuild-cam/1`，`drc = true`，`reopened = true`）；
- 4 层全金属对称差 `xor_ratio` 为 `1.89e-6 – 3.15e-6`（`L1: 112/112`、`L15: 69/69`、`L16: 53/53`、`L2: 35/35` 铜岛一一对应，0 未匹配），86 钻孔对称差 `7.99e-5`，均远低于 `1e-3` 门槛。
- **切勿修改 `project/` 内任意核心文件**：`pour-proof.json` 通过 `input_sha256` 与 4 个核心文件摘要严格绑定，改动任一文件都会导致凭据校验拒绝。

## 配置文件与显式 `assumption` 模型边界

- [solve-config.json](solve-config.json)：供 `kelvinscope solve` 直接使用的 4 层差分求解配置（不含 `optimization` 字段）。
- [config.json](config.json)：在相同 4 层差分参数基础上附加 `optimization` 局部搜索参数（`radius_mm = 4.0`、`step_mm = 0.25`），供 `kelvinscope optimize` 与桌面 GUI 使用。

两份配置均明确区分**工程提取值**与**显式 `assumption` 模型假设**：

| 类别 | 来源 | 说明 |
|---|---|---|
| 板几何、4 层连通、端口与 `R10 = 0.10 Ω` | 工程提取 + 4.1.126 Gerber 复验 | `J4.1/J4.2`、`R10.1/R10.2`、`U3.8/U3.7` |
| 4 层叠层与材料 | 显式 `assumption` | `L1/L2 = 35 µm`、`L15/L16 = 17.5 µm`、孔壁镀铜 `20 µm`、`rho = 1.75e-8 Ω·m` |
| 接触区模型 | 显式 `assumption` | 焊盘整面等电位接触，不建模焊锡空洞、引线阻抗与温漂 |
| 激励工况 | 显式 `assumption` | `0.0 A`、`0.05 A`、`0.10 A`、`-0.10 A`（零流仅报绝对误差） |
| 实板物理测量校准 | **无** | 原工程亦未做实物试装通电，本示范结果**仅为数值模型输出，不代表实板校准或投产依据** |

## 离线复现命令

在 `KelvinScope` 根目录执行（输出必须指向新的空目录，不改动 `examples/` 内任何文件）：

```powershell
.\.venv\Scripts\kelvinscope.exe parse examples/showcase/b41-ina219/project --pour-proof examples/showcase/b41-ina219/pour-proof.json -o runs/b41-parse
.\.venv\Scripts\kelvinscope.exe solve examples/showcase/b41-ina219/project --config examples/showcase/b41-ina219/solve-config.json --pour-proof examples/showcase/b41-ina219/pour-proof.json -o runs/b41-solve
.\.venv\Scripts\kelvinscope.exe optimize examples/showcase/b41-ina219/project --config examples/showcase/b41-ina219/config.json --pour-proof examples/showcase/b41-ina219/pour-proof.json -o runs/b41-optimize
```
