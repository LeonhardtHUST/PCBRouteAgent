# 二十层实板的阻抗约束、重铺与电气复核

[RFSoC DFE](https://github.com/jamead/rfsocdfe-hw/tree/1d2a388383ef09bb33cfe1f51446806f710e2d8b) 的嘉立创原生 PCB 副本 `rf16` 完成全板重铺、保存和独立重开。三次检查全板均为 **0 飞线、0 条 DRC 违规**。重铺改善了四条射频线的参考面覆盖，DAC_N 仍有累计 0.8602 mm 的缺口。工程未导入原理图。器件动态模型、制造参数和同版测量不足，三个仿真报告的 `productAcceptance` 均为 `null`。

后续实验在新副本上完成[DAC_N 缺口修复、回流孔规划和重新铺铜](lceda-reference-repair.md)。本页保留修复前的基线。

## 四仓接口

| 本地工作树与版本 | 职责 |
|---|---|
| PCBWorld-Engine-LCEDA，`main`，`8969d45` | 三种 ORP 导出器按相邻物理铜层给出 `metadata.copper_projection.dielectric_gaps`，保留厚度、介电常数、损耗角正切与未知值。协议仍为 2，原生构建为 `a07aa897`。 |
| PCBWorld-LCEDA，`integration/pcbrouteagent-multinet`，`176b7d1` | 核对序列化工作板、引擎截面与冻结叠层。拒绝当前几何无法表达的 `unusedInnerLayers` 焊盘。 |
| PCBRouteAgent，`lceda`，`70526d5`、`0a79851`、`b14bedd` | Agent 筛选线宽并检查回流，离线脚本处理重开板的局部三维场和带负载网络。 |
| lceda-connect，`integration/pcbrouteagent-multinet`，`09dea40` | `integrations/pcbworld-m1/native_repour.py` 独占重铺、保存、重开与回执复核。操作说明见该仓 `docs/m1.md`。普通 CLI 与 MCP 未增加写权限。 |

两个集成工作树位于 `runs/lceda/integration-worktrees/`。相邻主工作树保留自己的分支与改动。以下实验分别验证 Agent 规划、宿主重铺和电气模型。重铺以[上轮已布通的 rf14](lceda-native-repair.md) 为起点，没有向 RFSoC 追加实验走线。

## 给 Agent 指定约束

在请求的 `electricalIntent.nets.<网名>` 设置网络角色及目标。只提供目标阻抗无法推导实际线宽。以下两个可选约束都要求已知的 `referenceNet` 和 `referenceLayers`，任一启用即检查实铺铜。

- 单端 `clock`、`highSpeed` 同时提供 `impedanceToleranceOhm` 与非空 `impedanceCalibration`。每行含 `layer`、`referenceLayer`、`widthMm`、`impedanceOhm` 和 `source`。同一信号层只接受一个物理相邻的参考层，线宽精确到纳米。拒绝重复、缺失、超差、引用不同叠层的自动标定或把单端表用于差分对。外部表的来源及工艺适用性由提供方核实。
- `maxReturnViaDistanceMm` 限制换参考面时信号孔到最近可达回流孔或金属化通孔焊盘的中心距。共享同一连续参考面的换层可免回流孔。其余换层要求同一现有导体实际接触各目标铜岛。当前规划器不自动补地孔，也不推断多孔串接。

检查走线全宽、端帽及过孔避空，排除跨槽和浮铜。每个投影铜岛都须经冻结铜连到参考网焊盘。投影的取整余量不适用于电气净距。记录最差阻抗误差、换层位置和回流距离，按相对容差与距离评分。候选不合格就拒绝。重新读取工作板后复算，`verify-plan` 再从原请求验证增量。几何评分保留 `simulation=false`。

### 二十层离线样板

按[开发指南](development.md)准备配对构建、动态库和 IPC，指向上表工作树。基准 Python 需具备数值求解依赖和对应版本的 pcbnew。以下命令从本仓根目录运行，复用本机已冻结的输入，输出到新目录。

```bash
J="$PWD/runs/lceda/native/return"
H="$PWD/runs/lceda/benchmarks/env/bin/python"
T=$(mktemp -d)
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
KICAD_RUN_FROM_BUILD_DIR=1 \
PYTHONPATH="$PCBWORLD_KICAD_RL_BUILD_DIR/pcbnew:$PCBWORLD_ENGINE_HOME/pcbnew_prep:$PCBWORLD_ROOT" \
"$H" -B -m scripts.lceda_impedance --baseline "$J/routing/v2/conversion/baseline" \
  --layer 1 --width-mm .254 .2667 .2794 .3048 --bare --out "$T/field-table.json"
.venv/bin/python -m route_agent.integrations.lceda.cli plan "$J/routing/request.json" --out "$T/plan"
.venv/bin/python -m route_agent.integrations.lceda.cli verify-plan "$J/routing/request.json" --run "$T/plan"
```

新工程先转换基线。选择裸板 `--bare` 或显式输入 `--mask THICKNESS_MM DK`。截面经有限元和有限差分加密复核后，将结果中的 `impedanceCalibration` 放入对应网络，再冻结请求。自动生成的 `microstrip-v1/` 来源绑定叠层、阻焊、宽度与计算阻抗。此生成器只算外层微带。

样板 `LED_X` 仅用来测试高速网约束。L1 到 L2（ID 15）间距 0.148 mm，铜厚 0.035027 mm，Dk 4.2，无阻焊，实验目标 50 ± 3 Ω。四个候选为 10、10.5、11、12 mil。Agent 选用 10.5 mil（0.2667 mm），有限元 49.8525 Ω，有限差分 49.8301 Ω。14.45006 mm 新线全宽有 GND 参考。两网合计保留原 10 线 2 孔，新增 6 线 0 孔。KiCad 工作板飞线从 3 降至 0，保守 DRC 计数从 10 降至 7。这项测试只验离线规划和复核。

## 宿主全板重铺

在 Linux Xvfb 隔离运行嘉立创专业版 4.1.128。`rf15` 预检因副本内嵌库标识改变而中止，未发出写入。确认仅允许按副本项目标识重绑定后，另建 `rf16`。先核对原板及重开快照，再调用一次 [rebuildAllCopperRegions](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitivepour.rebuildallcopperregions.html)。89 个父区全部返回，保存显式成功。原会话关闭后，新会话和渲染进程（3 → 4）打开同一工程及 PCB。重铺前、重铺后、重开后分别检查全板飞线和 DRC。客户端有缩略图及封装预览数据库警告，未核验预览显示。

| 磁盘核对 | rf14 | rf16 |
|---|---:|---:|
| 有效记录 | 54,083 | 54,083 |
| 走线 / 普通过孔 | 28,579 / 5,352 | 28,579 / 5,352 |
| 元件 / 焊盘 | 930 / 6,368 | 930 / 6,368 |
| 铜岛 / 热连接 / 铜内孔 | 874 / 713 / 38,100 | 875 / 713 / 38,053 |

磁盘仅 89 个 `POURED` 记录体改变，忽略新填充 ID 后有 23 个父区的填充或轮廓变化。走线、孔、元件、规则和铺铜边界均受保护。编辑器返回 28,556 条线，差额为已核对的 23 条被覆盖短线，保留磁盘全量计数。

**首次复核失败后只读回放，未再次写入。** 重铺后与重开后的复杂多边形有 66 个父区共 1,637 个浮点差异，含 987 个角度和 650 个坐标。最大角差约 2.03 × 10⁻¹² 度，最大坐标差约 1.44 × 10⁻⁸ nm。控制器只对 `complexPolygon` 路径坐标（10 mil）和圆弧角（度）允许绝对差不超过 10⁻¹¹，其他字段仍精确比较。各次源记录与 getter 必须各自一致，两次纳米网格上的铜岛、热连接和内孔必须分别与磁盘一致。只读回放通过。首次错误保留在 `$J/rf16/error.log`，最终结论见 `$J/replay.json`。

| 输入 | PCB SHA-256 | 独立重开快照 SHA-256 |
|---|---|---|
| rf14 | `f7030d021c6594791ba3c296385e458c77e4abe4296154cc69e9fc1e91ebdd46` | `0acc815007c5805277285bce391d97b0309253b4d9c22b8c3a025c9be4a86006` |
| rf16 | `5ab62e03e293f43ee65681a20277b9e4882f03a3a1df14c30d136f3e1430428c` | `25fc32365d2bd7dab48ebdeac53ec785331c4de97381c8c59444039a81c300c7` |

## 重开板的电气结果

### 逐网曲线和实铺缺口

清点 1,341 个有名网络、92 种层与线宽组合。按重合几何去重后，47.22 m 走线进入电路，占 86.30%，其余约 7.49 m 保留排除原因。741 条信号网按 50 Ω 端口计算，38 条电源网拆成 313 个远端短路的简单分支。有限元截面与分布参数模型对比有限差分截面与 π 型网络，最大复 S 差 0.002736，电源分支最大相对二范数误差 0.0003641。另用 ngspice 抽查 84 点。

`rf14` 和 `rf16` 的相同端口逐频复数差均为 0。这个模型假设均匀理想参考面和理想过孔，无法反映铺铜变化。独立对照 L1 走线全宽投影与 L2 实铺 GND，得到如下累计缺口。

| SSMP 走线 | 重铺前 mm | 重铺后 mm |
|---|---:|---:|
| ADC_N | 0.3832 | 0 |
| ADC_P | 0.3720 | 0 |
| DAC_N | 1.2243 | 0.8602 |
| DAC_P | 0.3558 | 0 |

DAC_N 全长约 28.95 mm，单段最大缺口约 0.1731 mm。3.1 mil 单线理想截面约 68.63 Ω。不能从该值推定差分目标。下一次修改宜先定位 DAC_N 的参考面缺口，再对照原板的端口和层序复算。

### 局部三维回流与串扰

在三组实际换层路径上提取局部准静态 PEEC 模型，保留 L2、L19 实铺地铜、信号孔和窗口内回流孔。将钻孔直径作为镀层外径，统一假设向内镀铜 20 µm。四端口顺序为 A 顶、A 底、B 顶、B 底。各端口以局部铜面为参考，50 Ω，入射波 1 V。求解 10、100、500 MHz 三个点。下表为 1.6 mm 窗口余量下 500 MHz 的线性幅度。

| 激励与耦合线 | 回流孔 | 近端 S31 | 远端 S41 |
|---|---:|---:|---:|
| CLK104_AMS_SYSREF 同对 | 9 | 0.023236 | 0.018339 |
| SATA RX 同对 | 3 | 0.055099 | 0.048664 |
| SATA TX 同对 | 3 | 0.053808 | 0.047258 |
| SATA RX_N 至 TX_N 跨对单端 | 3 | 0.053201 | 0.048802 |

最后一行只保留两条负线，不能推断完整差分对之间的串扰。节点方程与支路方程共用一次提取，最大复 S 差约 3.50 × 10⁻¹¹。两者只能互查代数求解。末两档网格差最大 0.009153，加密变化并非单调。CLK104 的模式转换幅度约 0.000506，网格变化达 0.000380，窗口缩至 1.4 mm 时变化约 0.0000463。该小量对离散化敏感。模型假定均匀介质，忽略其余导体、封装和传播迟滞。

### 端接与去耦

按固定版本 KiCad 源板核对 930 个元件和 6,339 个已分配网络的引脚。按标称值、说明、料号和封装筛选出 237 个电阻、362 个电容、12 个电感，其中仅符合电路拓扑的子集参与求解。排除 138 个数值冲突、4 个封装冲突、34 个缺少可核参数的元件，另有 143 个未支持的器件。例如[原理图中的 R235](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/VI_meas.kicad_sch) 标注 1 kΩ，[ERJ-3EKF1002V 料号](https://www.digikey.com/en/products/detail/panasonic-industry/ERJ-3EKF1002V/196066) 对应 10 kΩ。旧算例的 VIN 分压负载只保留为假设。

- **端接仿真**覆盖 96 条带标称电阻的信号网，其中 48 条为 39 Ω 的 DDR4 样本。1 MHz 至 5 GHz 共 101 点。两种截面和电路方法的最大复数差 0.001981。ngspice 在各网采样反射峰复算，最大差 4.18 × 10⁻⁸。其他接收脚开路，电阻远端为理想交流参考。
- **去耦仿真**通过 34 个 RC 网络覆盖 40 条电源轨，包含 259 个直连去耦电容，另有 14 个电阻、2 个电容。1 至 100 kHz 共 21 点。以同器件最近的 GND 焊盘作负端，分别报告 483 对供电、29 对检测、114 对功能未定的焊盘。20 µm 孔壁与理想孔壁下分别为 621、414 个不同节点对。ngspice 交叉计算 2,478 点，最大相对差 1.32 × 10⁻⁹。两种孔壁模型间最大复阻抗变化为 DAC_AVCC_AUX 上的 11.232 mΩ。
- **区分供电和检测端口**时，需分别核实正负端的功能。1 kHz 下 DDR 供电焊盘 U22.2 至 U22.4 约 0.09986 Ω，检测脚 U8.2 至 U8.1 约 0.13658 Ω，不能混为同一组。VCC_5V 约 318.31 Ω 受稳压器开路假设影响。模型将主铜岛视为等电位，未计实际装配、直流偏压降容、ESR、ESL、封装、芯片动态负载、稳压器闭环或真实激励。结果不能用作工作状态下的电源噪声预测。

[公开 NOVA 基准](lceda-20l.md)另行核对原始参考与已复现的 49 对 S4P，最大复数绝对差 1.19 × 10⁻⁹，独立 SI、PDN 程序重算均通过。该基准为概念板，不能替代 RFSoC 同版实测。

## 复算与交付

沿用上文的 Bash 变量，保留固定版本的 `runs/lceda/benchmarks/rfsoc/bpm_dfe.kicad_pcb`。本次使用 Python 3.12 基准环境及 ngspice 42。先审查逐网报告的输入、程序摘要和排除项，再向负载脚本提供已审报告摘要。下列摘要只适用于本次输入和程序版本。

```bash
D="$J/rf16"
board=(--saved "$D/project/pcb/RFSoC.epcb2" --reopened "$D/evidence/reopened.json")
"$H" scripts/lceda_board_sweep.py "${board[@]}" --out "$T/sweep"
"$H" scripts/lceda_board_sweep_compare.py "$J/sweep/rf14" "$T/sweep" --out "$T/comparison.json"
"$H" -m scripts.lceda_return "${board[@]}" --out "$T/em" --wall-um 20 \
  --margin-mm 1.6 --check-margin-mm 1.4 --pair CLK104_AMS_SYSREF_{P,N} \
  --pair /serial_port/sata_rx_{p,n} --pair /serial_port/sata_tx_{p,n} \
  --cross /serial_port/sata_{rx,tx}_n
"$H" -m scripts.lceda_load "${board[@]}" --out "$T/load" --sections "$T/sweep/report.json" \
  --sections-sha256 c2d6a843de81a3e55a1d80ea6a28376fc9beb5ce767ab5fe7ae7c74c130f93e3
```

本机保留 `$J/sweep/rf16`、`$J/em/rf16` 和 `$J/load/inward` 三份完整结果。核对保存与重开输入、求解脚本和 903 个输出文件的 SHA-256。结果包 `$J/export/RF16-SI-PDN.zip` 含三份报告、六张索引表、七份 NPZ、741 个 S2P 和五个 S4P。scikit-rf 回读端口、频点、参考阻抗及复数值。解压后运行 `sha256sum -c SHA256SUMS`。板、快照、原书、求解工件与结果包只留本机。

四仓回归结果如下。跳过项含缺少私有采集、可选求解环境和其他构建的用例。真实宿主仅验证上述 Linux 版本。

| 检查 | 结果 |
|---|---|
| PCBRouteAgent 的 `scripts/verify.py` | core 397 通过、8 跳过，full 539 通过、8 跳过。live 和 exchange 通过。基准环境另外运行 100 项电气测试，全部通过。 |
| PCBWorld-LCEDA | 715 通过、11 跳过，另有 23 个子测试通过。 |
| lceda-connect | 232 通过、15 跳过，离线打包安装通过。 |
| PCBWorld-Engine-LCEDA | 9 项测试、原生握手、三种导出器的六层与二十层检查通过。 |
