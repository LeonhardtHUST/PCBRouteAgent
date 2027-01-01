# 维护 pcb-layout 知识库

运行时只读取随 Agent 分发的[知识包](../route_agent/knowledge/manifest.json)。`K1-20261229` 至 `K12-20261230` 共 51 张卡，50 张仅供提示，绝缘卡保留人工复核。卡片不授予执行权限，也不给项目设限值。使用方法见[证据要求](../.agents/skills/pcb-layout/references/evidence-policy.md)和[离线物理评估](physics-studies.md)。

## 复验与定位

在 Agent 源码根目录运行。以下检查只使用公开资料、合成数据和本地工程记录，无需原书、编辑器或求解器。

```sh
python -m scripts.lceda_layout_knowledge
python -m scripts.lceda_layout_knowledge --index
python -m scripts.lceda_layout_knowledge --test-claims
python -m unittest route_agent.tests.test_lceda_layout_sources route_agent.tests.test_lceda_layout_catalog route_agent.tests.test_lceda_layout_knowledge
```

第一条命令核对文件摘要、页码、卡片结构、复审和准入记录，输出 `release`。`--index` 按来源和物理页反查卡片，也列出未读闭区间、观测量、单位、变量、标签、所需证据和测试 ID。由卡片的 `sourceRefs` 可回到具体版次、印刷页和图表。`--test-claims` 执行所有卡片登记的 `testIds`，包括暂缓准入的卡。缺少测试、跳过或失败都会返回非零状态。

| 卡片 | 测试 ID | 检查内容 |
| --- | --- | --- |
| [PI.PDN.BAND.001](../route_agent/knowledge/cards/PI.PDN.BAND.001.json) | `test_pi_band` | 同一带内读数下，区分带外峰导致的超限和缺少时域证据 |
| [PI.PDN.PATH.001](../route_agent/knowledge/cards/PI.PDN.PATH.001.json) | `test_pdn_path` | 两个安装支路的并联峰与单支路自谐振不同 |
| [POWER.RIPPLE.BUCK.001](../route_agent/knowledge/cards/POWER.RIPPLE.BUCK.001.json) | `test_buck_ripple` | 用电感电流峰峰值复算连续导通时的理想电容纹波 |
| [SI.RETURN.REFERENCE.001](../route_agent/knowledge/cards/SI.RETURN.REFERENCE.001.json) | `test_return_reference` | 区分完整参考铜、开槽和异网参考 |
| [THERM.OBSERVATION.001](../route_agent/knowledge/cards/THERM.OBSERVATION.001.json) | `test_thermal_support` | 路径平均与单点值均不能验收区域峰温 |
| [INSULATION.COVERAGE.001](../route_agent/knowledge/cards/INSULATION.COVERAGE.001.json) | `test_insulation_scope` | 二维间距检查通过仍需人工复核 |
| [NUM.COMPARISON.001](../route_agent/knowledge/cards/NUM.COMPARISON.001.json) | `test_comparison_resolution` | 候选差距小于网格差异时不选优 |
| [INGEST.OCR.001](../route_agent/knowledge/cards/INGEST.OCR.001.json) | `test_ocr_unit_conflict` | 拒绝用单位冲突的页生成数值推导 |
| [NUM.FDTD.WINDOW.001](../route_agent/knowledge/cards/NUM.FDTD.WINDOW.001.json) | `test_fdtd_boundary_window` | 移动外边界，首波时间不变而反射推迟 |
| [NUM.ECFDTD.SAMPLING.001](../route_agent/knowledge/cards/NUM.ECFDTD.SAMPLING.001.json) | `test_ecfdtd_staggered_sampling` | 半时间步错配造成相位偏差，两点平均又会影响振幅 |
| [NUM.VECTORFIT.PHASE.001](../route_agent/knowledge/cards/NUM.VECTORFIT.PHASE.001.json) | `test_vectorfit_phase_passivity` | 稳定极点和幅值吻合仍可在扫频范围外出现负实部 |
| [SI.PEEC.LOOP.001](../route_agent/knowledge/cards/SI.PEEC.LOOP.001.json) | `test_peec_loop_orientation` | 改变回程支路参考方向时同步变换互感符号，环路电压应不变 |
| [SI.RETURN.GRID.001](../route_agent/knowledge/cards/SI.RETURN.GRID.001.json) | `test_return_grid_contacts` | 检查回流导体两端能否接入，不能只数接地孔 |
| [SI.RETURN.SHARED.001](../route_agent/knowledge/cards/SI.RETURN.SHARED.001.json) | `test_shared_return_reference` | 核对接收端参考电位改变引起的电平差 |
| [PI.PDN.CHARGE.001](../route_agent/knowledge/cards/PI.PDN.CHARGE.001.json) | `test_bulk_charge_extrema` | 累计供需电流差，比较中途峰值和结束时的电荷 |
| [PI.PDN.FIXTURE.001](../route_agent/knowledge/cards/PI.PDN.FIXTURE.001.json) | `test_esr_fixture_compensation` | 检查夹具补偿过量对 ESR 及阻抗峰的影响 |
| [PI.PDN.MOUNT.001](../route_agent/knowledge/cards/PI.PDN.MOUNT.001.json) | `test_mounted_equal_resonance` | 对比同一谐振点两侧的安装阻抗 |
| [NUM.PDN.DELAY.001](../route_agent/knowledge/cards/NUM.PDN.DELAY.001.json) | `test_short_line_electrical_length` | 比较集总电感与分布参数模型在极点附近的差异 |
| [PI.PDN.SHEET.001](../route_agent/knowledge/cards/PI.PDN.SHEET.001.json) | `test_broadside_square_spacing` | 分别改变回流间距与理想方形导体边长 |
| [PI.PDN.SHORT.001](../route_agent/knowledge/cards/PI.PDN.SHORT.001.json) | `test_short_port_reflection_resolution` | 验证仅靠反射幅度或低精度读数无法恢复端口阻抗 |
| [PI.CAVITY.PARALLEL.001](../route_agent/knowledge/cards/PI.CAVITY.PARALLEL.001.json) | `test_cavity_parallel_floor` | 共用段已达到预算时增加并联数量仍超标 |
| [SI.CAVITY.BALANCE.001](../route_agent/knowledge/cards/SI.CAVITY.BALANCE.001.json) | `test_cavity_transfer_imbalance` | 分别改变电流平衡、传递路径和相位 |
| [SI.CAVITY.RING.001](../route_agent/knowledge/cards/SI.CAVITY.RING.001.json) | `test_cavity_repeated_pulse_phase` | 比较同极性与交替极性的重复激励 |
| [PI.PDN.ACTIVITY.001](../route_agent/knowledge/cards/PI.PDN.ACTIVITY.001.json) | `test_die_charge_sharing_peak_activity` | 相同平均负载电容下比较均匀和集中切换的最大压降 |
| [PI.PDN.DIEPORT.001](../route_agent/knowledge/cards/PI.PDN.DIEPORT.001.json) | `test_die_port_termination_ranking` | 检查板端和芯片端的阻抗排序是否相同 |
| [PI.PDN.PACKAGETAP.001](../route_agent/knowledge/cards/PI.PDN.PACKAGETAP.001.json) | `test_package_tap_needs_split_impedance` | 固定总电感，只改变去耦接入点和两边的分配 |
| [PI.PDN.SPLIT.001](../route_agent/knowledge/cards/PI.PDN.SPLIT.001.json) | `test_parallel_mlcc_split_peak_tradeoff` | 跟踪增减同型号电容后向相反方向变化的两侧峰值 |
| [PI.PDN.EDGEBALANCE.001](../route_agent/knowledge/cards/PI.PDN.EDGEBALANCE.001.json) | `test_pdn_edge_capacitance_harmonic` | 对称边沿的基波抵消，二倍频仍有分量 |
| [PI.PDN.MULTIMODE.001](../route_agent/knowledge/cards/PI.PDN.MULTIMODE.001.json) | `test_pdn_two_modes_continuous_history` | 全频阻抗有上界，连续激励仍会叠加越限 |
| [PI.PDN.OFFSET.001](../route_agent/knowledge/cards/PI.PDN.OFFSET.001.json) | `test_pdn_dc_shift_equal_swing` | 同一峰峰值在不同直流工作点的最低电压 |
| [PI.PDN.PULSEWIDTH.001](../route_agent/knowledge/cards/PI.PDN.PULSEWIDTH.001.json) | `test_pdn_pulse_width_capacitance_bias` | 等电荷脉冲的期间极值和撤销后余振 |
| [POWER.BOOST.COPPER.001](../route_agent/knowledge/cards/POWER.BOOST.COPPER.001.json) | `test_boost_winding_gain_turnover` | 升压级达到同一输出电压的两组占空比与铜损 |
| [POWER.BOOST.EXTREMA.001](../route_agent/knowledge/cards/POWER.BOOST.EXTREMA.001.json) | `test_boost_capacitor_interior_peak` | 关断段电容电流过零使电压峰提前 |
| [POWER.BUCK.VALLEY.001](../route_agent/knowledge/cards/POWER.BUCK.VALLEY.001.json) | `test_buck_periodic_valley` | 用周期平衡与电感谷值判断连续导通条件 |
| [POWER.SWITCH.RMS.001](../route_agent/knowledge/cards/POWER.SWITCH.RMS.001.json) | `test_mosfet_rms_linear_ramp` | 按全周期积分开关电流平方核对导通损耗 |
| [PI.PDN.DIERESISTANCE.001](../route_agent/knowledge/cards/PI.PDN.DIERESISTANCE.001.json) | `test_pdn_die_resistance_partition` | 相同外测串联阻抗下的两种直流供电路径 |
| [PI.PDN.PINARRAY.001](../route_agent/knowledge/cards/PI.PDN.PINARRAY.001.json) | `test_pdn_pin_array_assignment` | 相同针数、不同排列的回路电感 |
| [PI.PDN.RAMPSHAPE.001](../route_agent/knowledge/cards/PI.PDN.RAMPSHAPE.001.json) | `test_pdn_equal_rise_different_shape` | 相同上升时间下的局部压降和余振 |
| [PI.PDN.SENSESKEW.001](../route_agent/knowledge/cards/PI.PDN.SENSESKEW.001.json) | `test_pdn_sense_skew_false_pass` | 两通道延时差造成的假越限和漏报 |
| [POWER.DCM.BOOST.001](../route_agent/knowledge/cards/POWER.DCM.BOOST.001.json) | `test_dcm_boost_diode_charge_and_gain` | 用二极管电荷核验升压正根 |
| [POWER.DCM.BOUNDARY.001](../route_agent/knowledge/cards/POWER.DCM.BOUNDARY.001.json) | `test_dcm_critical_load_interior_minimum` | 只查占空比两端会漏掉中间断续区 |
| [POWER.DCM.IDLE.001](../route_agent/knowledge/cards/POWER.DCM.IDLE.001.json) | `test_dcm_buck_zero_interval_rejection` | 拒绝零宽和负宽的零电流段 |
| [POWER.DCM.RIPPLE.001](../route_agent/knowledge/cards/POWER.DCM.RIPPLE.001.json) | `test_dcm_buck_ripple_same_peak` | 电流峰值相同时，电容纹波随总导通占比先增后减 |
| [PI.PDN.ASYMMETRY.001](../route_agent/knowledge/cards/PI.PDN.ASYMMETRY.001.json) | `test_pdn_change_one_branch_inductance` | 同样降低一条支路的电感，换一只电容后并联峰可能反向变化 |
| [PI.PDN.BIASCURVE.001](../route_agent/knowledge/cards/PI.PDN.BIASCURVE.001.json) | `test_pdn_differential_bias_discharge` | 起点容值相同的两条偏压曲线，放出相同电荷后压降分处阈值两侧 |
| [PI.PDN.CAPTOP.001](../route_agent/knowledge/cards/PI.PDN.CAPTOP.001.json) | `test_pdn_cap_top_transfer_not_driving_point` | 分别核对板端的驱动点阻抗与器件顶部探测的转移阻抗 |
| [PI.PDN.LADDERLOSS.001](../route_agent/knowledge/cards/PI.PDN.LADDERLOSS.001.json) | `test_pdn_ladder_section_loss_scaling` | 增加模型段数时核对整件损耗，避免每段重复使用整件电阻 |
| [POWER.SWITCH.CAPACITANCE.001](../route_agent/knowledge/cards/POWER.SWITCH.CAPACITANCE.001.json) | `test_switch_capacitance_energy_and_discharge_boundary` | 积分非线性电容的储能，并区分放电、回收和耗散 |
| [POWER.SWITCH.DEADTIME.001](../route_agent/knowledge/cards/POWER.SWITCH.DEADTIME.001.json) | `test_switch_deadtime_clamp_and_polarity` | 根据电流方向与实际关断窗口判断触轨时刻及二极管续流电荷 |
| [POWER.SWITCH.OVERLAP.001](../route_agent/knowledge/cards/POWER.SWITCH.OVERLAP.001.json) | `test_switch_overlap_sequence_and_tail` | 分段积分开通与关断能量，核对周期平均功率及截断尾流的漏计量 |
| [POWER.SWITCH.RECOVERY.001](../route_agent/knowledge/cards/POWER.SWITCH.RECOVERY.001.json) | `test_switch_recovery_area_and_energy_balance` | 按恢复窗口与周期能量差交叉检查，避免漏计或重复计算恢复损耗 |

## 私有来源与覆盖

用 [sources.json](../route_agent/knowledge/index/sources.json) 登记作品 `workId`、版本、文件摘要、页数和已知缺口。按文件 SHA-256 识别副本，译本与分章共享作品 ID，各自保留物理页。未核对的书目信息不推定为已取得全文。文件缺失或出现未登记版本时，清册保留 `missing` 或 `unregistered`，命令返回非零状态。

仅在有权访问原件的本地环境运行。使用 Poppler 的 `pdftotext` 读取 PDF。安装了 DjVuLibre 的 `djvused` 时逐页提取 DjVu，避免跳过无文本层的页面。工具缺失时保留 `unsupported_format`。可选的 `--legacy-index` 校验[旧索引](../.agents/skills/pcb-layout/references/sources.md)和逐页文本摘要，复用 8 份 PDF 的 2,566 页。无旧索引时只提取原生文本层，扫描页须另行核对。

```sh
umask 077
python -m scripts.lceda_layout_catalog "$BOOK_DIR" --legacy-index "$LEGACY_INDEX" --output "$PRIVATE_OUTPUT"
```

输入可以有多个目录或文件。输出使用仓库外的私有目录，或忽略的 `runs/`。保留 `manifest-<摘要>.json` 与 `pages-<摘要>.json`，用 `pagesSha256` 找到对应页表。清册记录原件位置、解析器版本或旧索引摘要、读取状态、未读区间和问题。不要把这些文件、原文、扫描图或 OCR 放入仓库、提示、CI、普通日志或外部服务。

本批清点 66 份文件共 17,810 页。排除 28 份制图资料后，38 份文件对应 33 部作品，共 13,676 页。覆盖统计采用中文 PDN 全本，另列 5 份英文分册的 918 页。工程记录 [RF16/RF21](lceda-pair.md) 按行定位，单独计数。

| 统计口径 | 去重后的 12,758 页 |
| --- | --- |
| 文本层或旧索引有文本 | 12,671 页，含 DjVu 的 357 页 |
| 无文本 | 75 页待看图，其中 DjVu 第 242、314、352 页无文本层。另有旧索引认定的 3 张封面和 9 页空白或页眉线 |
| 已核对原页 | 544 页。181 页提取了相关内容，351 页仅查阅，11 页无新增方法，1 页因截断受阻 |
| 未读 | 12,214 页，按文件查看 `--index` 的 `unreadRanges` |

解析成功不计入阅读覆盖。[原页记录](../route_agent/knowledge/index/readings.json)共 548 页，其中 4 页用于核对英文 PDN 第 5 章的重复与缺口。中文译本第 4、5、7、8、9、10 章已逐页核对。式 5-9 的符号仍待查。表 10-19 的文本层把阻抗单位读成 mQ、mH，页图核对为 mΩ。保留冲突历史，禁止自动替换或导入示例数值。ASME V&V 20 文件止于印刷第 1 页未完句。旧五书复审台账、原 71 条书目及待补规范见 `pending`，不并入本批覆盖。

## 从原页到准入

1. 按来源摘要、章节和物理页闭区间分配唯一提取人。另记相邻定义、图注、续表或脚注的上下文范围。A 逐页核对，记录 `inspected`、`extracted`、`no_method` 或 `blocked`。未登记的页默认为未读。只有图或表的页仍需查看。
2. 按[卡片结构](../route_agent/knowledge/schema/knowledge-card-v1.json)写原创方法，标清适用条件、例外、符号、单位、推导前提、必要观测和反例。给新行为配上可执行测试。术语、版本或条件有分歧时在[关联表](../route_agent/knowledge/index/links.json)记录冲突，暂缓召回。
3. [B](../route_agent/knowledge/reviews/K1-20261229-B.json) 先看原页独立列出方法，再对照 A 的提取结果找遗漏。[C](../route_agent/knowledge/reviews/K1-20261229-C.json) 逐卡反查原页、变量和适用范围。首批 B 核对 39 页，C 反查 30 个不同的 PDF 页，两者还核对了 RF 记录。每张卡均保留两个方向的复审结果，重复查看不增加覆盖数。
   第二批 [B](../route_agent/knowledge/reviews/K2-20261230-B.json) 核对 Yee、Liebig、Vector Fitting 和 Ruehli 的全部 39 页。[C](../route_agent/knowledge/reviews/K2-20261230-C.json) 反查 17 个引用页和 6 个上下文页。四项算例均为独立构造。保留 A 提出的 9 处疑点，以及 B、C 分别找到的附录公式和图文时间步出入，不用这些位置自动生成数值输入。
   第三批 [B](../route_agent/knowledge/reviews/K3-20261230-B.json) 核对 TI 与 Smith 的 31 页，新增 27 页。[C](../route_agent/knowledge/reviews/K3-20261230-C.json) 反查 20 页。五张卡补充回流路径、过孔共用阻抗、支路安装和电荷估算，测试覆盖段内电流穿零以及地铜旁路。
   第四批 [B](../route_agent/knowledge/reviews/K4-20261230-B.json) 核对中文 PDN 第 4 章及上下文共 39 页，新增 36 页。[C](../route_agent/knowledge/reviews/K4-20261230-C.json) 反查 18 页。宽厚比提示、时间单位和回波损耗用词有出入，不采用原页数值门限。三张卡仅适用于理想模型。短接仅指模型端接，测试覆盖跨极点采样、低精度舍入和只有反射幅度的反例。
   第五批 [B](../route_agent/knowledge/reviews/K5-20261230-B.json) 查阅中文 PDN 第 7 章和上下文 38 页，新增 34 页。[C](../route_agent/knowledge/reviews/K5-20261230-C.json) 反查 17 页。第 243 页的峰值比基准不明。三项复算都用自设参数，覆盖并联支路共用电抗恰好达到目标、差模激励为零、相反极性的脉冲相隔半周期等情况。
   第六批 [B](../route_agent/knowledge/reviews/K6-20261230-B.json) 查阅中文 PDN 第 8 章与上下文 71 页，新增 66 页。[C](../route_agent/knowledge/reviews/K6-20261230-C.json) 反查 20 页。复核后撤销第 280 页疑点，补记两处待核项。共 47 项数值或使用条件暂不采纳。测试覆盖活动分布、端口选择、封装接入点和峰值移频。
   第七批 [B](../route_agent/knowledge/reviews/K7-20261230-B.json) 逐页核对中文 PDN 第 9 章与上下文 63 页，新增 57 页。[C](../route_agent/knowledge/reviews/K7-20261230-C.json) 反查 27 页。38 项数值或使用条件待核。双模态样例从零初始储能开始。两段连续激励时测算压降为 55.781 mV。快段推迟 2 µs 后，全时域压降上界约为 47.953 mV，低于样例的 50 mV 限值。
   第八批 [B](../route_agent/knowledge/reviews/K8-20261230-B.json) 核对《Fundamentals of Power Electronics》第三版第 2、3 章与上下文 60 页，新增 48 页。[C](../route_agent/knowledge/reviews/K8-20261230-C.json) 反查 30 页。6 处疑点单列。第 57、58 个 PDF 页面分别对应印刷第 41、43 页。四个例子检验连续导通、升压纹波极值与绕组损耗、开关有效值。
   第九批 [B](../route_agent/knowledge/reviews/K9-20261230-B.json) 核对中文 PDN 第 10 章与上下文 77 页，新增 71 页。[C](../route_agent/knowledge/reviews/K9-20261230-C.json) 反查 12 页。43 项正文疑点、两项上下文疑点和复核新增的两项均保留。用合成例子验证供回针排列、电流斜率、负载路径和通道时延。
   第十批 [B](../route_agent/knowledge/reviews/K10-20261230-B.json) 核对断续导通章节和上下文 34 页，新增 28 页。[C](../route_agent/knowledge/reviews/K10-20261230-C.json) 反查 19 页。两张初稿未纳入建议。重新核对导言定位，修订了“导通时长不同必然导致纹波不同”的概括，并补上两种不同占比产生相同纹波的反例。两位复核人均重新核验了修订版原始字节。
   第十一批 [B](../route_agent/knowledge/reviews/K11-20261230-B.json) 核对中文 PDN 第 5 章及中英文旁证 100 页，新增 36 页。[C](../route_agent/knowledge/reviews/K11-20261230-C.json) 反查 52 页。补测两种容值曲线精确达到可用电荷上限与相邻浮点值的情况。图 5-30 有三列无法按列示尺寸复算，保留数值限制。
   第十二批 [B](../route_agent/knowledge/reviews/K12-20261230-B.json) 核对开关器件章节及上下文 70 页，新增 67 页。[C](../route_agent/knowledge/reviews/K12-20261230-C.json) 反查 32 页。开通能量的推导补入两段线性斜坡条件，并将符号、量纲和器件额定条件等七处疑点单列。印刷页 133 后为 135，未补记第 134 页。

4. 协调人按[准入记录](../route_agent/knowledge/reviews/admission.json)选取两人均对同一字节摘要给出 `advisory_only` 的候选卡。首批保留原格式。新批次依次加入 `additionalBatches`，按批号和卡片字节独立核验。拒绝跨批冒用、重复准入及作者自审。合规条款、绝缘卡、已作废或暂缓的卡不得进入提示清单。风险判定仍需项目证据和有权限的人员复核。
5. 原件、解析器、卡片或复审有变更时保留旧版本，定位受影响的测试和决策。更换原件后从未读状态开始。修改卡片后重新独立复审，不能沿用旧摘要。完成核对后执行 `python -m scripts.lceda_layout_knowledge --write-manifest`，再复跑本页检查及 `python scripts/verify.py core`。仅在全部通过后固定新版本，重新评估依赖旧版本的任务。
