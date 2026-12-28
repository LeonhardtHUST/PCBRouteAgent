# 在原生 20 层 RFSoC 副本上修复参考面缺口

本页记录 RF16 至 RF18 的单线实验。后续双线补偿、实际地孔写入和复算见[差分对与共用回流孔](lceda-pair.md)。

**DAC_N 的五处缺口已消除。** 嘉立创 EDA 专业版 4.1.128 在两个新副本上先改线，再重铺。两次都明确保存、独立重开，全板飞线和 DRC 违规均为 0。代价是 P/N 长度差增至 15.78 µm。回流孔规划另用换层网络验证，未向工程加孔。缺少差分约束、供电工作状态和同版实测，产品验收保持 `null`。

[四仓分工](lceda-boundaries.md) · [基线与仿真假设](lceda-repour.md) · [器件、原理图疑点及实测来源](lceda-device-models.md)

## 如何选择修改范围

- `route_agent/integrations/lceda/reference.py` 在一个连续参考铜岛上处理一条水平或垂直走线。包含多个缺口时，取覆盖这些缺口的区间，按横移量从小到大向两边试探，以两段 45° 斜线接回原轴线。同一横移量优先保留较大的参考铜余量。检查线宽、圆端、障碍、最大横移和允许增量。无法保持端点、横移超过线宽、缺口在端点或没有合格候选时拒绝提案。
- `scripts/lceda_reference_repair.py` 读取保存件和独立重开快照，要求两端点、同一外层、无信号孔、只有一条未锁定的线需修复。核对物理相邻层实铺铜和带焊环的金属化接地焊盘，检查板边、焊盘、孔、铺铜及其他走线。配对线用于报告长度差。当前不联动调长，不改参考铜区的边界。
- PCBWorld-LCEDA `977c9f4` 的 `validate_detour` 独立核对一换五的边界。lceda-connect `8473f64` 通过 `trial.stage_project_collector(..., detour=True)` 和 `native_repair` 的 `authorize_detour`、`apply_detour`、`replay_detour` 绑定输入、核验授权并对账。此次宿主路径限定为 20 层副本。重铺单独执行，两个回执都用交付版本离线复核。
- 工作板路径另用 PCBWorld-Engine-LCEDA `24b1320` 的 ORP 导出原板过孔跨层和每层焊环。PCBWorld 的 `verify_via_spans` 与 Agent 的 `lceda_impedance` 核对层序和尺寸。本次 20 层标定板的两个地孔一致。原生绕行直接使用重开工程的铜，未经过 KiCad 转写。

## 两次副本操作

以[固定版本 RFSoC DFE](https://github.com/jamead/rfsocdfe-hw/tree/1d2a388383ef09bb33cfe1f51446806f710e2d8b)导入的原生 PCB 为起点，工程未导入原理图。以下目录均在忽略的 `runs/lceda/native` 下。Linux 隔离编辑器使用 Xvfb。每轮保存后关闭原会话，用新会话和新渲染进程打开同一副本。

| 副本 | 操作及核验 | 保存的 PCB SHA-256 |
|---|---|---|
| `return/rf16` | 原样保留，DAC_N 从 J15.1 到 U9.N4，L2 地岛连至 J11.2 | `5ab62e03e293f43ee65681a20277b9e4882f03a3a1df14c30d136f3e1430428c` |
| `automatic/rf17` | 在关闭的副本移除顶层线 `d9578d0c9a0cf262`，宿主检出 1 条飞线和 2 项连接错误。写入 5 段 3.1 mil 走线，中央段 X 从 158 移到 157.25 mil。写后与重开均清零 | `d772f16f23d9205489cf4489ed246fc9978a5863a486ef1fc5d88515993da41a` |
| `automatic/rf18` | 复制 RF17，重建 89/89 个铺铜区。仅填充记录 `POURED` 发生变化。共 875 个铜岛、713 个热焊连接和 38,053 个填充孔洞 | `7071e877c3c027d2c507d2d9342db96df3b9a2b6a7ce7f0b807b01c8e5f578c1` |

RF17 保留其余 28,578 条线、5,352 个过孔、930 个元件、6,368 个焊盘和 89 个铺铜区。RF18 有 28,583 条线。重铺回读时 1,637 个数值有舍入差，最大约 2.03 × 10⁻¹² mil，核对整数网格后几何一致。可查 `rf17/evidence/repair-verified.json` 与 `rf18/evidence/repour.json`。重开后的零违规只适用于该工程现有的网表及规则。原设计 `pmbus_scl` 上同时出现时钟、数据和电源使能引脚，仍需对照装配和设计意图确认，未自动改网。

## 回流孔规划

对于有 `maxReturnViaDistanceMm` 的网络，先检查参考面、岛与接地焊盘的可达性，再按物理层序核实信号孔和回流孔的焊环。共享参考面或已有合格回流孔时无需新增。若要补孔，搜索必须满足两个参考面、板边、各层铜、双向孔到铜及孔间间距约束。缺少障碍、接地或规则证据时拒绝。评分按实际铜计算，`applied=false` 的建议不计入已布线结果。

| 输入 | 离线结果 |
|---|---|
| 通用转换几何与增量样例 | 0.8 mm 上限，原孔 1.2 mm。建议在 0.428 mm 处放置直径 0.30 mm、孔径 0.15 mm 的地孔。0.35 mm 的反例违反间距 |
| RF18 的 CLK104_AMS_SYSREF_N | 参考层 ID 15、32。复用接至 J7.A08 的地孔 `828776aa85fc6ca9`，中心距 1.219729 mm。上限从 1.5 mm 缩至 1.0 mm 时，限定搜索的 2,031 个位置全部被拒绝 |
| RF18 的 SATA_RX_N | 仅在内存中排除地孔 `59bcdc69950166ec`，在 3.1 mm 上限内重新找到原位置。中心距 3.041396 mm，焊盘直径 28 mil、孔径 15 mil。未删改真实孔 |

这些距离用于验证算法。DAC_N 全程在顶层，不需要换参考面的回流孔。原生脚本针对一颗信号通孔的路径，保留缺焊环层信息，不能由一次搜索失败推断整板无解。

## SI 与 PDN 对照

三版逐网结果按相同端口比较，1,341 个命名网中有 741 条信号网和 313 个电源分支可对照。RF16 到 RF18 只有 DAC_N 的平面模型结果变化。RF17 到 RF18 这两组结果均不变。

| 指标 | RF16 | RF17 | RF18 |
|---|---:|---:|---:|
| DAC_N 全宽投影缺口，mm | 0.860195 | 0 | 0 |
| DAC_N 线长，mm | 28.950378 | 28.966160 | 28.966160 |
| P/N 长度差，mm | 0.000003 | 0.015779 | 0.015779 |
| 理想参考面单端延时，ps | 159.4067 | 159.4936 | 159.4936 |
| 5 GHz 理想参考面插损，dB | 1.287349 | 1.287152 | 1.287152 |

- **缺口处的截面**。按相同纵坐标切取五处邻层实铺铜，单端准静态阻抗估计分别下降 1.75 至 1.78 Ω。最差处从 75.59 降至 73.81 Ω，铜边余量从 −7.29 增至 +11.76 µm。阻焊 Dk 假设为 3.5。网格与窗口变化最大分别为 0.203、0.301 Ω。理想整平面 FD 与 FEM 分别约 68.57、68.63 Ω。有限铜截面仅做了 FD，未包括差分耦合和三维过渡。
- **通道响应**。理想参考面的最大复数 S21 变化幅度为 0.0023103，出现在 5 GHz。局部截面没有串入 S2P，微小插损变化无法量化缺口的实际影响。CLK104 及 SATA 的五个局部 PEEC 算例两版数组一致，不覆盖 DAC_N。
- **供电与负载**。RF16 与 RF18 的 96 条无源端接通道、34 个 RC 网络、40 条电源轨和 626 对实体端口复算结果一致。ngspice 交叉核对 2,478 点，最大复阻抗相对差约 1.32 × 10⁻⁹。主铜岛等电位，稳压器开路，不能推断带载噪声。另接入 TI SCEM639 的八路接收端和两路 VTT 偏压估算，前后也一致。厂商模型、偏压来源及尚缺的同版实测见[器件复算](lceda-device-models.md)。

## 本机复算

以下 Bash 命令在仓库根目录运行。保留两版原生副本、独立重开快照、已审 RF16 逐网结果及固定版 KiCad 源板。几何使用仓库环境，数值计算用 Python 3.12 基准环境和 ngspice 42。各尺寸和上限仅为本次搜索参数。命令不写入宿主。

```bash
J="$PWD/runs/lceda/native/return"
A="$PWD/runs/lceda/native/automatic"
D="$J/rf16"
F="$A/rf18"
H="$PWD/runs/lceda/benchmarks/env/bin/python"
T=$(mktemp -d)
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
.venv/bin/python -m scripts.lceda_reference_repair --saved "$D/project/pcb/RFSoC.epcb2" \
  --reopened "$D/evidence/reopened.json" --net /fpga___DACs/SSMP_DAC_CONN_N \
  --mate /fpga___DACs/SSMP_DAC_CONN_P --reference GND --step-mil .25 \
  --max-offset-mil 2 --margin-mil .25 --max-extra-mil 1 --out "$T/request.json" > "$T/plan.json"
sha256sum "$T/request.json"
board=(--saved "$F/project/pcb/RFSoC.epcb2" --reopened "$F/evidence/reopened.json")
.venv/bin/python -m scripts.lceda_native_returns "${board[@]}" --reference GND \
  --net CLK104_AMS_SYSREF_N --trial-max-mm 1.5
.venv/bin/python -m scripts.lceda_native_returns "${board[@]}" --reference GND \
  --net /serial_port/sata_rx_n --trial-max-mm 3.1 --trial-omit 59bcdc69950166ec
.venv/bin/python -m route_agent.integrations.lceda.return_vias \
  --geometry "$A/vias/fixture.geometry.json" --delta "$A/vias/fixture.delta.json" \
  --verify "$A/vias/fixture.review.json"
"$H" -m scripts.lceda_gap_section --before "$D" --after "$F" \
  --request "$T/request.json" --plan "$T/plan.json" --out "$T/sections.json"
"$H" scripts/lceda_board_sweep.py "${board[@]}" --out "$T/sweep"
"$H" scripts/lceda_board_sweep_compare.py "$J/sweep/rf16" "$T/sweep" --out "$T/comparison.json"
```

修复请求的 SHA-256 为 `e9eca5849c2321191548214c3187ae995dbb5d24d36a6706f78e7dbc2cc03d5f`。沿用[重铺实验的回流及负载命令](lceda-repour.md#复算与交付)，保留上面的 RF18 输入。在审查报告和输入、脚本摘要后，按此次 RF18 的摘要运行以下两步。输入或程序变化时须重新审查。

```bash
"$H" -m scripts.lceda_load "${board[@]}" --out "$T/load" --sections "$T/sweep/report.json" \
  --sections-sha256 54cb250d42e1f223f22794c6a169c57bfe8751f7bcd718b5f07db9a310ecb154
"$H" -m scripts.lceda_device_model --load "$T/load" --sections "$T/sweep" \
  --load-sha256 5a61db20fa7d1856b01d4615112fdbb626a8c56d0129714da3699c648e6276d6 \
  --archive "$A/models/scem639.zip" --out "$T/device"
```

本机 `$A/export/RF16-RF18-SI-PDN.zip` 含对照表、报告、17 份 NPZ、742 份 S2P 和 5 份 S4P。压缩包 SHA-256 为 `304aa9c294ccfc7f9155001eeb798adf857b665a46dbf5f9cb7c0685d8924809`。解压后运行 `sha256sum -c SHA256SUMS` 核验 802 个文件。板、快照、厂商文件与仿真工件均不入仓。
