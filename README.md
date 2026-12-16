# KelvinScope · PCB 铜箔检查与二维直流求解

**0.6.0 源码版** 支持两种嘉立创 EDA 专业版工程。文件夹工程 `.eprj3` 直接离线解析，单文件工程 `.eprj2` 通过本机嘉立创 CLI 读取临时副本。改板对照目前要求两版 `.eprj3` 工程，输入只读，独立重算并生成离线报告。#嘉立创EDA AI生态热身赛

## 0.5.0 Kelvin 取样点优化

[算法、配置与验收](docs/取样点优化.md) · [双路示例](examples/dc/optimize.json) · [本机阶段 04 总览](outputs/stage04/index.html) · [本机 R02 交互报告](outputs/stage04/results/r02/index.html)

`optimize` 在离线 `.eprj3` 工程的实际导电区搜索高阻探针位置，比较全部指定工况及接触假设下的最坏绝对电流误差。网格、接触或位置偏移检查不能支持改善时保留原位。原始放大器输入仍按面积平均，预测基于固定载流几何。完整布线、DRC、改板复算和实测待另行验证。

```powershell
Set-Location D:\ICE\KelvinScope
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\kelvinscope.exe optimize ..\outputs\EDA-test\KelvinScope\ICE-KelvinScope-2752C --config examples/dc/optimize.json -o outputs/stage04/replay-dual
```

指定新目录。双击其中的 `index.html`，点选方案放大引出点，切换通道、工况与接触假设。机器可读结果见 `optimization.json` 和 `recommended.json`。板图、来源、参数和取样位置均可能包含私人设计信息。原有 `solve` 工况及输出继续可用。

## 0.6.0 改板前后复算

[接口与命令](docs/接口.md#060-改板后对照与复算)

`compare` 读取原工程、手动修改后的工程、同一套工况与推荐文件，并校验 PCB、器件、焊盘、网络、端口及两版独立覆铜凭据。它会识别实际取样线路与推荐位置的距离，在原版和改版几何上重新划分网格、求解电位场和有效焊盘面积平均读数，再输出 JSON、CSV、差异图层和中文离线报告。可用 `--probe-map` 明确登记新增的高阻测量端。不会写回工程。报告中的 FOC 和受控板结果均为数值复算与客户端检查，不代表实板测量。

```powershell
$ks = ".\.venv\Scripts\kelvinscope.exe"
$base = "<原始工程目录或入口.eprj3>"
$revised = "<改后工程目录或入口.eprj3>"
& $ks compare $base $revised `
  --config "<optimize 输出的 config.json>" `
  --recommendation "<同一轮的 recommended.json>" `
  --pour-proof "<原版重铺凭据.json>" `
  --revised-proof "<改版重铺凭据.json>" `
  --refine-mm 0.088 `
  -o "<新的空输出目录>"
```

命令模板中的路径需替换为同一 PCB 对应的工程、配置和凭据。输出目录须为空。退出码 0 表示所有组达到稳定门槛，1 表示报告已生成但至少一组需复核，2 表示输入、身份、物理连通或凭据检查阻断。阶段 05 的私人设计、数据与离线报告保留在本地忽略目录，不随源码发布。

## 0.4.1 多层差分采样

**五项工程复核**　[取样位置、10 A 读数、耦合与主要误差铜区](outputs/stage03/five-questions/index.html) · [可编辑配置](outputs/stage03/five-questions/config.json) · [复现与限制](outputs/stage03/five-questions/复核说明.md)。使用已选定的 7628 参考参数，重新计算正反向、零电流与组合工况。新增通用伴随场分解，铜单元与孔段的有符号贡献可加总回总偏差，报告支持点击定位。私人案例的逐路数值与三档局部分布比较保存在本地忽略目录。实际端头接触与下单参数仍待确认，不能据此认定实板精度。

**更新版驱动板核对**　[原理图、固件与 26 对重复尖峰](outputs/stage03/schematic-fw/index.html) · [串口原始曲线](outputs/stage03/motor-telemetry/index.html) · [证据与复验命令](outputs/stage03/schematic-fw/核对报告.md)。随附源码按 A、C 两路重建 B 相。台架分支停机首帧可能带出旧电流，已在电脑端复现。采集时固件、实物改值及对应 PCB 未确认，未将 R02 的铜箔偏差用于实测板校准。

**本地追加复算**　[30–40 A 相电流有效值总览](outputs/stage03/current-rms-30-40/index.html) · [三相瞬时场图](outputs/stage03/current-rms-30-40/main/dc.html) · [参考叠层与复算条件](outputs/stage03/current-rms-30-40/说明.md)。按用户确认的 1.6 mm 四层 7628 参考方案计算。实际下单后按生产参数替换。下方链接保留早期小电流基线。

[模型与复现](docs/差分采样.md) · [可分享的试片配置](examples/dc/differential.json) · [本地 R02 报告](outputs/stage03/r02-dc/dc.html) · [编辑工况](outputs/stage03/config.json) · [接触区对照](outputs/stage03/r02-contact/dc.html) · [本轮复验](outputs/stage03/本轮复验.md)

阶段 03 将分流器两侧都纳入铜箔有限元计算。每路有自己的入口、出口和差分输入，求解器按实际铜岛与镀孔划分回路。R02 两路在指定相线边界内没有共同导电段。两版 MUADC 输入极性相反。改变分流器端头的假设接触尺寸会明显改变读数，报告中的偏差只适用于所列假设。

在本工作区可直接复算。打开输出目录的 `dc.html`，点选通道卡片定位采样区，切换铜层、电位、电流密度与误差贡献。只在本机使用私人板图、网表、凭据、配置与导出文件。新集成测试依赖这些未跟踪资料，见[复验条件](docs/差分采样.md#复验条件)。

```powershell
Set-Location D:\ICE\KelvinScope
$env:PYTHONUTF8 = "1"
$ks = ".\.venv\Scripts\kelvinscope.exe"
& $ks solve ..\FOC_1123_R02\FOC_1123_R02.eprj3 --pour-proof outputs/ice015/work-proof.json --config outputs/stage03/config.json -o outputs/replay-r02
& $ks solve ..\outputs\EDA-test\KelvinScope\ICE-KelvinScope-2752C --config examples/dc/differential.json -o outputs/replay-coupon
```

## 0.4.0 双通道直流响应矩阵

[打开双通道场图和读数](outputs/stage02/response/dual/dc.html) · [验算与异常总览](outputs/stage02/response/index.html) · [JSON](outputs/stage02/response/dual/dc.json) · [使用示例](examples/dc/dual.json) · [模型、复现与完整验收](docs/双通道响应矩阵.md)

![双通道直流响应矩阵报告](docs/assets/dual-response.png)

**A 路为 0 A、B 路为 5 A 时，为什么 A 路读出 0.2 A？** 受控试片的两路电流共用 K1 至 K2 的铜段。B 路造成 1 mV 压降，A 路的负取样线连到远端，按配置的 5 mΩ 换算后多读 0.2 A。两路增益偏差均为 +4%，双向耦合均为 +40 mA/A。这是单层直流计算结果，未对实板或 FOC 设计作定量验证。

在本工作区从 PowerShell 执行。工况按名称填写有符号电流，`channels` 的顺序决定矩阵行列。点击矩阵单元格切换至对应的 1 A 激励，或从工况菜单查看直接求解的电位和电流密度。

```powershell
Set-Location D:\ICE\KelvinScope
$env:PYTHONUTF8 = "1"
$ks = ".\.venv\Scripts\kelvinscope.exe"
$cards = "..\outputs\EDA-test\KelvinScope\ICE-KelvinScope-2752C"
& $ks solve $cards --config examples/dc/dual.json --output outputs/replay-dual
```

打开 `outputs/replay-dual/dc.html`。旧单路和有限元工况沿用原命令。双通道目前限正交单层共回流铜域，独立正端按等电位接点处理。要连同不对称阻值、反向、断路、无覆铜、跨网误接一起复验，执行 `.\.venv\Scripts\python.exe -B -X utf8 -m tools.check_response --results outputs/replay-response`，每次指定新目录。真实试片及 Gerber 依赖工作区的 [EDA-test](../outputs/EDA-test/README.md)，生成结果在 Git 忽略的 `outputs/` 下。

## 0.3.4 单文件工程

[五份工程的修复前后对照](outputs/ice020/index.html) · [逐板统计](outputs/ice020/boards.csv) · [复核范围和已知限制](../问题与解决记录.md#ice-020)

五份样本中，2,231 个器件焊盘均与编辑器读数匹配。其中含 4 个仅扣孔的等径镀孔。100 个已铺区中有 14 区通过整板复核。分电板与逆变器 PCB8 解除解析阻断。另有 10 张非空板仍有错误，2 张空板不计入通过数。

[初版 FOC 板图](outputs/ice018/final/index.html) · [复核摘要](outputs/ice018/summary.json) · [U7 对照试验](outputs/ice018/u7-drc.json) · [采样端点](outputs/ice018/sample-pins.csv) · [两通道对照](outputs/ice016/index.html) · [复验记录](../问题与解决记录.md#ice-018)

在本目录执行以下命令。先保存并关闭目标工程，保持专业版客户端运行，使用本地或半离线模式。程序从 PATH 查找 `lceda-pro` 或 `easyeda-pro`，也可用环境变量 `KELVINSCOPE_EDA_CLI` 指定可执行文件完整路径。当前实测客户端为大陆版 4.1.126.e878aa07。

```powershell
$ks = ".\.venv\Scripts\kelvinscope.exe"
$original = "..\22届智能车 凌空飞渡 无刷驱动板.eprj2"
& $ks render $original --output outputs\replay-original
```

初版 FOC 预期返回 **1**，仍会生成可离线浏览的 `index.html` 和 `project.json`。本次识别 131 个器件、523 个过孔及全部 482 个焊盘记录。其中 6 个等径镀孔钻后没有独立铜环，可按 `TP1.1` 等位号和脚号定位。8 区覆铜均通过复核，74 个命名网络各自连通。32 条没有对应父项的历史缓存保留警告，不参与计算。

点击板图中的 `EDITOR_DRC` 可定位 PCB 独有的无引脚二维码 U7。在另一个临时副本中仅移除 U7 后，严格 DRC 连续两次通过。原工程仍含 U7，编辑器报告 1 条 `Netlist Error`，程序阻断求解。普通导入不会移除器件或同步网表。

- `inspect`、`validate`、`parse`、`render`、`list-nets`、`list-components`、`solve` 均可使用相同输入。目录含多个入口时请明确指定文件。单文件的输出可放在同级独立目录。
- 每次导入都会打开独立隐藏会话，客户端需有工程导出权限。工程快照只在内存中解码，不会写回原件或生成永久转换工程。若 Windows 客户端仍锁住临时副本，程序会提示具体目录。退出客户端释放锁后可清理提示中的副本，内含设计数据。
- 对 4.1.126 编辑器读取的单文件工程，按板复核已有填充。先读取原始快照、DRC 和制造层，在副本内存中重铺后再次读取制造层，不调用保存。复验需安装 `legacy` 可选依赖，新环境可用 `.\.venv\Scripts\python.exe -m pip install -e ".[legacy]"`。缺少依赖或复核失败时保留诊断，拒绝使用未核实的单文件工程覆铜。
- `--pour-proof` 和 `tools.verify_pours` 目前只适用于 `.eprj3`。初版与 R02 不能共用覆铜凭据。详见[单文件导入与诊断](docs/格式.md#单文件导入)。

### 0.3.2 单文件工程

首次导入的[历史板图](outputs/ice017/original/index.html)、[摘要](outputs/ice017/summary.json)和[编辑器焊盘清单](outputs/ice017/editor-pins.csv)保留当时的结果。当时重建 472 个焊盘，未采信 8 区覆铜。由此出现的 GND、PGND、VBAT 三条 `OPEN` 已在 0.3.3 复核后消失。

## 0.3.1 工作版复验

[工作版板图](outputs/ice015/work/index.html) · [解析摘要](outputs/ice015/work/summary.txt) · [复验凭据](outputs/ice015/work-proof.json) · [过期缓存反例](outputs/ice015/stale.json) · [修复记录](../问题与解决记录.md#ice-015)

本次 FOC 工作版 18 区覆铜已重建，79 个有名网络各自连通。只有与凭据中所有解析输入的文件名和 SHA-256、板 UUID 及层栈一致的工程才能复用该凭据。存档版须单独验证。打开板图可检查几何和诊断，尚未计算 FOC 采样误差。

在本目录用项目环境执行。已有可信凭据时可完全离线运行以下命令。

```powershell
$ks = ".\.venv\Scripts\kelvinscope.exe"
& $ks validate ..\FOC_1123_R02 --pour-proof outputs\ice015\work-proof.json
& $ks render ..\FOC_1123_R02 --pour-proof outputs\ice015\work-proof.json --output outputs\replay-foc
```

如果本机已缓存相同输入的凭据，可省略 `--pour-proof`。首次复验其他工程时，须有已连接的本地嘉立创专业版 4.1.126、配套 CLI 和项目测试依赖。以下命令只在完整临时副本上操作，输出文件名须未被占用。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m tools.verify_pours ..\FOC_1123_R02 --output outputs\replay-proof.json --cache
```

工具目前限单 PCB、本地或半离线模式及已支持的制造格式。若重铺改变了实铜，工具会指出差异并拒绝生成凭据。请在另存的工程副本里检查变更、重铺保存，再对该副本复验。校验和只用于检测损坏或输入变化，无法证明文件来自可信来源。详见[覆铜缓存校验](docs/格式.md#覆铜缓存校验)。

## 四层与曲线求解

[五组工况总览](outputs/fem/index.html) · [四层分流场](outputs/fem/l4/dc.html) · [真实 555 地网](outputs/fem/555/dc.html) · [配置和验收说明](docs/多层求解.md)

![四层试片分流报告](docs/assets/l4.png)

便携版解压后双击 `RUN-FEM.cmd`。开发环境在本目录执行下列命令，打开 `outputs/replay-layered/dc.html`。单层非正交几何显式指定 `"engine": "fem"`，多层须提供完整 stackup 和孔壁参数。试片工况按假设材料计算。

```powershell
.\.venv\Scripts\kelvinscope.exe solve examples/fem/KS-Layers --config examples/fem/l4.json --output outputs/replay-layered
```

## 快速开始 · 原单层有限体积求解

[六组工况总览](outputs/dc/index.html) · [矩形铜条](outputs/dc/bar/dc.html) · [窗口分流](outputs/dc/window/dc.html) · [近端取样](outputs/dc/near/dc.html) · [远端取样](outputs/dc/far/dc.html) · [模型与验收记录](docs/直流求解.md)

![窗口分流实测报告截图](docs/assets/window.png)

在本机 PowerShell 运行，首次安装见下方说明。

```powershell
Set-Location D:\ICE\KelvinScope
$ks = ".\.venv\Scripts\kelvinscope.exe"
$cards = "..\outputs\EDA-test\KelvinScope\ICE-KelvinScope-2752C"
& $ks solve $cards --config examples/dc/bar.json --output outputs/replay-dc/bar
& $ks solve $cards --config examples/dc/window.json --output outputs/replay-dc/window
```

打开结果目录内的 `dc.html`，点击表格行切换网格。矩形铜条的 1 A 工况应得到 2 mΩ、2 mV 和 2 mW。窗口图可切换至电流密度查看上下两支路。另有完整 `dc.json` 和 `convergence.csv`。例子中的铜厚、电阻率、电流均由工况给定。只支持与 X、Y 轴平行的直边单层铜域，尚不支持多层回流或任意斜边、圆弧。

## 工程解析

[555 整板报告](outputs/555/index.html) · [七图报告](outputs/controlled/index.html) · [测试与验收](docs/验收.md) · [格式分析](docs/格式.md) · [数据接口](docs/接口.md)

![555 整板检查](docs/assets/board.png)

本工作区已建好独立环境。用 PowerShell 在本目录运行，无需激活环境。以下 `.eprj3` 示例可离线解析和浏览，无需运行 EDA、登录账号或配置 API。输入文件须保留所在工程的相对目录结构。

```powershell
Set-Location D:\ICE\KelvinScope
$ks = ".\.venv\Scripts\kelvinscope.exe"
$pcb = "..\outputs\EDA-test\ICE-BREATH-555-R2-2752C"
$cards = "..\outputs\EDA-test\KelvinScope\ICE-KelvinScope-2752C"
& $ks inspect $pcb
& $ks list-components "$pcb\ICE-BREATH-555-R2-2752C.eprj3"
& $ks list-nets $pcb
& $ks validate $pcb
& $ks parse $pcb --output outputs/replay-json
& $ks render $pcb --output outputs/replay-board
& $ks render $cards --pcb K01-bar --config examples/ports.json --output outputs/replay-bar
& $ks render $cards --config examples/ports.json --output outputs/replay-cards
```

最后一条预期返回 **1**，因为七图中有两张刻意保留的故障图。仍会生成完整的 `index.html` 和 `project.json`。双击 HTML 即可浏览。返回 0 表示完成且没有阻断诊断，1 表示存在输入或物理连通问题，2 表示使用方法、入口或运行错误。警告会输出到标准错误。需要日志时在命令末尾加 `2>&1 | Tee-Object replay.log`。

- `inspect` 显示清单和所处理 PCB 的尺寸与数量。`validate` 执行本模块的解析、几何及连通检查，不能替代编辑器 DRC。
- `parse` 导出 JSON，`render` 同时导出 HTML。结果目录应在输入工程外。复用同一输出目录会更新同名结果文件。保留比对基线时请选新目录。
- 默认分析全部 PCB，包括没有关联 Board 的文档。用 `--pcb` 指定名称或 UUID。目录含多个入口时请传具体文件。
- 报告中滚轮缩放、拖动平移。点击网络或铜岛高亮。输入 `J1` 后点选焊盘可查看绝对坐标、角度、来源行及接触数。选择“原始图元”可见合并前的导电图形、覆铜边框和约束区。点击诊断会尽量定位到缺口、父图元或来源行。标尺单位为 mm。
- 识别出的低阻器件仅为候选。用 `--config` 指定极性、焊盘、网络和取样端口，见[配置示例与约束](docs/接口.md)。报告包含器件库元数据、网络和设计几何，分享前应核对内容。

## 新环境安装

需要 Python 3.11 或更高版本，本次实测为 Windows x64、Python 3.14.7。下面的命令用于新目录。已安装的工作区不需要重新创建环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test,ui]"
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\kelvinscope.exe --version
```

只解析文件夹工程时，可在新环境执行 `python -m pip install .`。既有 [0.3.0 wheel](outputs/fem/evidence/kelvinscope-0.3.0-py3-none-any.whl) 和便携版均不含 0.3.1 至 0.4.1 的修改。运行依赖为 Shapely、NumPy、SciPy。首次安装通常需要下载依赖。测试额外使用 pytest、Gerbonara，浏览器回归使用 Playwright 与已安装的 Edge。环境版本见[0.3.0 清单](outputs/fem/evidence/versions.txt)。

## 复验

在本目录运行下列命令。单元测试会在临时目录生成日志夹具。集成测试使用相邻的 [EDA-test](../outputs/EDA-test/README.md) 和本轮保存在 [evidence](outputs/evidence/) 的真实导出，缺少这些输入会失败。日常回归无需连接 EDA。

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit -q
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe tools/compare.py
.\.venv\Scripts\python.exe tools/ui_check.py
```

最后两条刷新本项目内的对照结果、叠图和浏览器截图。历史基准应在仓库根目录按[隔离复跑步骤](../问题与解决记录.md#baseline)执行。重新采集编辑器数据的可选步骤见[验收报告](docs/验收.md)。

| 输入 | 应观察到的结果 |
|---|---|
| 555 | 27 个器件、76 个实体焊盘、18 个有效网络、152 段线、23 个过孔，54.864 × 25.908 mm，底层 GND 有效 |
| K01-bar | IN 与 OUT 接触同一条实心铜带 |
| K02-far / K02-near | KA 取样线分别直接接触 K2、K1 |
| K03-dual | 两个独立入口网络 IA、IB 以及公共 RET |
| K03-open | OPEN，断开间隙在本图为 1.016 mm |
| K03-unfilled | NO_POURED，缺失填充且回流断开 |
| K04-window | 两个铜岛，主区有窗口，面积分别为 232.2576、6.4516 mm² |

以上工程没有实体毫欧分流电阻。解析器不会添加器件。只有在直流工况中显式配置串联电阻、正端焊盘和负取样点时，求解器才给出对应的模拟读数。[六组工况和独立复验命令](docs/直流求解.md)。
