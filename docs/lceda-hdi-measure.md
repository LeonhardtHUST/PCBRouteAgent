# 用同版实物复核 HDI 试片

[对照脚本](../scripts/lceda_hdi_measure.py)读取[补铜副本的既有结果](lceda-hdi-robust.md)，比较 LED_X 的两端口复数 S 参数和 V_LED 负载端的复阻抗。它不调用求解器、编辑器或仪器。报告始终保留 `HOLD` 和 `productAcceptance: null`。

本地复核了 Agent、Connect 和 schematic-harness 的实验目录。19 份文件名以 `vna.csv` 结尾的数据来自 stub 或 meander 试片，只有 S11 和阻抗等列。73 份 `pdn.csv` 中，52 份是 FEM 与有限差分对照，21 份是偏置仿真。器件 S1P 也不含本板的装配和端口记录。未找到能绑定补铜副本的实测包，尚无可用的标定误差或留出结果。

## 从已审核的基线生成表格

在 Agent 仓库根目录运行。基线、输出和实测原件只放在本机。先从控制器的独立审查记录取得清单摘要。改过任何一层铜都要重新核对并生成表格。

[本轮单侧补铜方案](lceda-hdi-extent.md)只在层 ID 16 增加 3 条 GND 线。板文件摘要为 `818d2b44…`，联合摘要为 `f24a47e0…`，采用激光孔加密结果。控制器清单保留初始求解与此次独立重开重新绑定的报告，现场 `lab` 目录里只有采集模板和缺项报告。

```bash
BASE=runs/lceda/extent-0101
PIN=f4c4c1a34a9b0fe365a86c1e808821472e2bd67a7e54eb15933622a7c4380799
LAB=runs/lceda/measurement-input-818d2b44
python -m scripts.lceda_hdi_measure --baseline "$BASE" --manifest-sha256 "$PIN" --out "$LAB"
```

以下命令仅供重放旧的双端全补副本。该版在 ID 16、31 各补 3 条 GND 线。两份模板不能混用。

```bash
BASE=runs/lceda/robust-0101
PIN=bf29e409146ce47b1d86592dc08592e0b224e3fd6a5faa6379f6c34141732005
LAB=runs/lceda/measurement-input
python -m scripts.lceda_hdi_measure --baseline "$BASE" --manifest-sha256 "$PIN" --out "$LAB"
```

`report.json` 的 `gaps` 记录缺件或拒因。核对通过后才生成 `captures.json` 和四份只有表头的 CSV。该基线的 PCB 摘要为 `854e6db6…`，几何与计划的联合摘要为 `aaa3c93c…`。表格中的 `target` 绑定完整摘要、重开样本、模型文件、端口、网格和工况。保留原值。若实物条件不同，停止套用这组模型。

新基线可用 `manifest.json` 的可选对象 `measurementPaths` 指定相对目录。以下为默认值。

```json
{"save":"save1","checked":"strict","wave":"wave/c","post":"post","study":"delay-limit"}
```

清单 `files` 按实际相对路径保存以下文件的 SHA-256。

| 位置 | 文件 |
|---|---|
| 基线根目录 | `audit.json`，含宿主两次会话、三次检查、逐脚结果和修复记录 |
| save | `project/pcb/PCB1.epcb2`、`evidence/reopened.json` |
| checked | `repair.json`、`geometry.json` |
| study | `report.json`，另从 `<reopenedCandidate>/result.json` 读取计划，复算联合摘要 |
| wave | `summary.json`。按其 `rawSha256` 核对细网格的两个激励目录中的 XML 和电压、电流探针。另有 laser 时也核对两份加密激励，使用 laser 结果并在 `target.si.mesh` 标明 |
| post | `result.json`，按其输出摘要核对 `pdn.csv`，只读偏置列 |

## 实验室需要提供的材料

1. 保存一份 `lab-record.bin`。可把原始实验报告或归档包按字节复制到此文件。报告应将板号、加工版本、成品叠层、物料与安装方式关联到目标 PCB 摘要，附夹具、校准件、校准有效期、去嵌前后参考面、接线方向、未驱动端终端、激励与带宽、环境和偏置记录。保留从仪器原件得到 CSV 的步骤、底噪和重复性检查，以及误差半径依据。
2. SI 的 1 口为 R1.2 对 16 层 GND，2 口为 D2.1 对 31 层 GND。两端 50 Ω，去嵌至焊盘中心。Sij 表示激励 j、接收 i。按 100 MHz 间隔提供 100 MHz 到 1 GHz 的全部 10 点，使用线性复数，不能用 dB 或仅幅值。模型省略外部地线和器件，需另核对接入误差。
3. PDN 测量面为 R1.1 对本地 16 层 GND，D1.2 为源端，C1.1 为旁路端。记录 10 kHz 至 30 MHz 的复数驱动点阻抗，含两个端点。优先用模型的 4,001 点频率表。试验模型假设源端串联 10 mΩ、1 nH，外接 CC0201KRX5R5BB105，偏置 3.3 V，环境 25 °C。热态铜阻采用 PWM 试片 0.813023 A RMS 的计算结果。这些数值仅描述模型工况，不授予实板上电权限。
4. 每个领域各留两次独立采集，提前指定标定和留出用途。将原始文件按字节复制成 `si-calibration.raw`、`si-holdout.raw`、`pdn-calibration.raw`、`pdn-holdout.raw`。同名 CSV 只填去嵌后的复数值。频率单位 Hz，严格递增，两次网格相同。

```text
Hz,s11_real,s11_imag,s21_real,s21_imag,s12_real,s12_imag,s22_real,s22_imag
Hz,zOhm_real,zOhm_imag
```

填写 `captures.json` 的 `origin` 和 `labRecordSha256`。实验室声明的采集填 `declaredLab`，合成对照填 `synthetic`。对 `captures.si` 和 `captures.pdn` 的 `calibration`、`holdout` 分别填齐下表。

| 字段 | 内容 |
|---|---|
| `captureId`、`capturedUtc` | 独立采集编号和带 Z 的 UTC 时间 |
| `boardSerial`、`instrumentSerial`、`fixtureId` | 实物、仪器和夹具编号 |
| `calibrationId`、`deembeddingMethod` | 校准记录编号和实际去嵌方法 |
| `rawSha256`、`csvSha256` | 原始文件和去嵌后 CSV 各自的 SHA-256 |
| `uncertaintyBasis`、`uncertaintyRadius` | 依据及覆盖本次全部频点、全部列的正数绝对误差半径。SI 无量纲，PDN 用 Ω |

## 复核留出数据

从独立交接记录取得填好后的 `captures.json` 摘要 `CAPTURE_PIN`，使用新输出目录。

```bash
python -m scripts.lceda_hdi_measure --baseline "$BASE" --manifest-sha256 "$PIN" \
  --captures "$LAB" --captures-sha256 "$CAPTURE_PIN" --out runs/lceda/measurement-review
python -m unittest route_agent.tests.test_lceda_hdi_measure
```

每项复数读数的偏差按 `|实测值 − 模型值| + 本次误差半径` 计算。先取标定组每个 S 参数和 Z 各自的最大偏差，再检查留出组超出该值的点数和最差频率。留出组不参与调整半径。PDN 允许不同于模型的采样网格，最低只检查两端及至少一个内点。此时只在实测频率上线性插值模型实部和虚部，报告列出最大频率间隔，未覆盖的峰值和插值误差仍未知。

脚本拒绝摘要、端口或偏置不符、缺列、非有限值，以及同域标定与留出复用同一采集的输入。`declaredLab` 还要核对以下三项，拒收原因记入 `gaps`。

- 同一域的两次采集必须来自同一块实物。`boardSerial` 不同就暂停该域比较，复核板号。铜版相同也不能用另一块板的读数充当同板留出。
- 按同一物理量逐列比较标定、留出和模型。任意两者在全部采样频点的实部和虚部都完全相同时，拒收该域。PDN 按采集网格插值后核对。单个频点重合不触发拒收。
- 两域各自通过检查后，再核对四次采集。若 SI 和 PDN 共用 `captureId` 或 `rawSha256`，报告列出冲突的两个采集，两个域都需复核。只有一个域资料无效时，保留另一域的比较。

`synthetic` 仅供测试。数值有差异也无法证明采集独立。文件摘要只能追踪交接后的变化，实物来源、原始采集到 CSV 的转换、参考面和测量不确定度仍需独立审核。`covered` 仅说明留出点是否落在观察到的范围内。两次采集无法证明跨批次误差界、宽带无源性、传播时延或产品合格。不得把观察到的半径直接传给布线评分。
