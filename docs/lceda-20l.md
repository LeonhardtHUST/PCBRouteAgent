# 嘉立创专业版二十层布线和电气验证

原生二十层 RFSoC DFE 工程另见[铺铜和布线基线](lceda-native-20l.md)、[局部修复与独立重开](lceda-native-repair.md)和[全板重铺与带负载复算](lceda-repour.md)。可选的单端阻抗标定和实铺回流约束见最后一篇。

本轮通过了三项实验。Smart Home 衍生副本用于检验多网布线、既有铜和落盘。一阶 HDI 样板用于检验两盲一埋。带指定参考层的测试板用于检验从宿主重开数据到 SI 和 PDN 求解的过程。三块板的证据各自独立，不能把测试端口的指标套用到 Smart Home。

## 四仓与版本

| 工作树 | 分支与本轮提交 | 作用 |
|---|---|---|
| PCBRouteAgent | `lceda`，从 `1450263` 至 `945fdc0` | 冻结请求、候选选择、评分复算、宿主证据复查和双求解器实验 |
| PCBWorld-LCEDA | `integration/pcbrouteagent-multinet`，`462a613` | 转换实际叠层、规则投影、保护铜和增量回读 |
| PCBWorld-Engine-LCEDA | `main`，`0ef0471`，另有指南 `027eb34` | 验证 20 层 ORP 和末内层，不改变原生 ABI |
| lceda-connect | `integration/pcbrouteagent-multinet`，`1c3e52a` | 编辑器唯一写入方，负责副本、会话、保存、重开、DRC 和多端口仿真核对 |

本机两份集成工作树在 `runs/lceda/integration-worktrees/`，均由相邻仓库的 Git worktree 管理。不能清空该目录。重建时用各自仓库的 `git worktree list` 查看分支归属。主工作树的 CAM、DFM 开发仍独立，未做合并或推送。

运行环境为 Linux 下的嘉立创专业版 4.1.128、隔离的编辑器用户和 Xvfb、Python 3.13 控制器、Python 3.12 Agent、KiCad 9.0.8、cache19、引擎接口 1.9、进程通信协议 2。原生代码摘要为 `a07aa897`，模块 SHA-256 为 `8a1a4e41cd10408ac06ed13654af10aaf9699910e34b9f769bb509bdf2413e47`。

## 宿主记录

每次使用新的工作副本和预览修订号。已写入任务只做恢复和回读。所有通过行均有磁盘变化、独立 session 和 renderer、重开的宿主采样、控制器恢复及 `verify-plan` 重算证据。编辑器已自行落盘，无需额外调用保存。表中列的是宿主 DRC。

| 副本 | 目标网 | 保留线孔 | 新增线 / 孔 | 全板飞线 | DRC | run 前缀 |
|---|---:|---:|---:|---:|---:|---|
| Smart Home 14 层 | 8 | 426 | 12 / 3 | 8 → 0 | 17 → 1 | `975860ee` |
| Smart Home 16 层 | 16 | 418 | 23 / 4 | 16 → 0 | 33 → 1 | `29c7bf0a` |
| Smart Home 18 层 | 24 | 410 | 31 / 4 | 24 → 0 | 49 → 1 | `0ebe3541` |
| Smart Home 20 层 | 32 | 402 | 45 / 8 | 32 → 0 | 65 → 1 | `451a9b27` |
| 一阶 HDI 20 层 | 3 | 0 | 23 / 6 | 4 → 0 | 7 → 0 | `2039030c` |
| 100 µm 测试板 | 2 | 12 | 5 / 0 | 3 → 0 | 5 → 0 | `cbd4cb61` |
| 148 µm 测试板 | 2 | 12 | 5 / 0 | 3 → 0 | 5 → 0 | `47d0b41f` |
| 148 µm 短供电路径 | 2 | 12 | 6 / 0 | 3 → 0 | 5 → 0 | `b556084c` |

Smart Home 源自真实双层项目。准备脚本只移除授权桥接线，按原物理厚度构造测试叠层，不能视作原生量产 20 层板。四次均在 `$1N138` 上使用指定末内层，嘉立创编号依次为 26、28、30、32。20 层板顶层新增 27 条、末内层 1 条、底层 17 条。原有一条 Netlist Error 对应 Import Changes，前后均存在。独立离线源规则复算的间距错误为 0。保留引擎保守规则和源规则两份原始计数，详情见[既有工程规则说明](lceda-scale-acceptance.md)。

HDI 样板把 D2 移至底面，生成时去掉旧位置关联的三条 GND 引线，写入基线没有已有铜。LED_X 依次使用 1→15、15→32、32→2，另有 3 个通孔。激光孔 4 mil，机械埋孔 12 mil，孔盘 24 mil。测得总厚 1.60002 mm，激光孔、埋孔厚径比分别为 0.8465、4.31842。首版源规则允许 5.9843 mil，控制器按 6 mil 的孔盘到异网走线门槛在写入前拒绝。新样板将相关源间距改成 0.18 mm，实测最小值 7.0866 mil。写后首次诊断仍有 4 根飞线，原会话刷新和独立重开两次均归零。孔间距检查未发现违规。工艺范围依据[嘉立创加工能力](https://www.jlc.com/portal/vtechnology.html)和[HDI 说明](https://jlcpcb.com/pcb-fabrication/hdi-pcb)。样板芯板介质厚度按实验总厚分配，尚无板厂选料、阻抗工程确认或 CAM 签核。

复查时到 `runs/lceda/project-<id>/` 查看 `request.json`、`agent/delta.json`、`agent/routing/offline.json`、`disk.json`、`reopened.json` 和 `verified.json`。源项目在 `source-project-<id>/`，外部复算摘要在 `runtime-logs/project-<id>-{host,plan}.json`。本机 `runtime-logs/versions20.txt` 保存各轮部署版本。Smart Home 使用 Agent / 控制器 / 转换器 `1450263 / 724b13f / d9bb177`，HDI 使用 `55a1186 / 696c346 / 462a613`，最终短供电板使用 `1db7d43 / 1c3e52a / 462a613`。后续差分评分修正另有单测，不追溯更换已封存的程序。

## 规划与评分

有序 `nets` 与 `netRoutes` 仍是铜变更授权。多网可附带 `electricalIntent.nets`，仅指向已授权目标网。未声明的网沿用原布线策略。可选 `fabricationProfile` 目前只支持 `jlc-hdi-1`，要求显式三孔链。控制器预览、确认和重放使用同一组参数。它不是板厂目录选择器；跨厂数据按[只读工艺回执](fabrication-evidence.md)交接。具体 JSON 由下文测试板脚本写入 `stack-proof.json`。

- `signal` 按新增长度和过孔比较，`ground` 另计铜段方块数。两类可指定 `referenceNet` 与 `referenceLayers`。
- `highSpeed`、`clock`、`differential` 需要参考面、`impedanceOhm`、`delayPsPerMm`、`maxDelayPs`。差分对需互指 `mate` 且 `maxSkewPs` 和其余目标一致。双方均有新增铜时才比较偏斜。目标阻抗交由场求解核验。
- `power` 需要参考面、`voltageV`、`rippleV`、`stepA`、`bandHz` 和工作温度下的 `resistivityOhmM`。按 ΔV/ΔI 求目标阻抗，按 ρℓ/(wt) 累加新增铜段直流电阻作为候选代价。支路电流和交流阻抗另行求解。
- 对普通网，先独立重开候选，检查连通、角度、保护铜和 DRC。同一步首次完成后最多再试 3 个候选，仍受原尝试总数限制。代价越低越好，等分保留先到者。显式三孔链走独立受限路径。评分权重属于搜索策略，不能当作板厂规则。参考面检查仅接受有证据的填充多边形，或起止横坐标相同且连续重叠的同网水平铜带。按完整线宽与端帽核查相邻层投影。未覆盖按整段计罚，缺少参考资料时拒绝相关请求。

四仓共享 [PCB Layout 技能](../.agents/skills/pcb-layout/SKILL.md)，计算规则和原书页码见其 references。8 份 PDF 共 2,566 页。1,636 页有可提取文本，另有 3 张封面、9 张空白或仅页眉页，918 页走本机 Tesseract，其中 1 页为纯图。索引不等于逐页人工核读。PDN 第 4 章缺失，第 5 章存在重复或跳页。私有索引保留在 `runs/lceda/books/`。

## 公开参考与独立交叉验证

主基准是 [NOVA AX16 Rev 0.6](https://github.com/seteiro/nova-ax16-20l-pcb/tree/16dbcc835e12b8d64b3ab6b13eff5f0b9216fe40)。这是有完整模型和公开参考曲线的 20 层概念板。原作者程序在单独目录从板文件重新求解。自编求解器独立解析 KiCad 源板，不导入上游求解代码、矩阵或网格。

| 检查 | 结果 |
|---|---|
| 原模型重放 | 核对 26 项输入、55 份发布文件。49 组 S4P 各 4,001 点，全部 3,136,784 个复数最大绝对误差 1.192×10⁻⁹。5 条 PDN 曲线各 12,001 点，最大绝对误差 6×10⁻¹⁰ mΩ |
| 重放差异 | 8 处 DC 网格统计不同，计数最大相差 7，比较器容差为 10。两轨逐焊球压降最大差值 0.000017511 mV。保留差异，未要求网格逐字节相同 |
| 独立 SI | 二次三角元、表面电流积分、散射递推，49 对 × 95%、100%、105% 压合条件。静态阻抗最大相对误差 0.111%，飞行时间 0.00745%，双窗口 TDR 中值 0.175%。15.25、16 GHz 插损最大差值 0.04142、0.04218 dB。网格变化上限 0.584% |
| SI 反例 | 介质减薄 5% 时，16 对 QSFP 静态阻抗均低于 95 Ω。两段 TDR 中值都没有发现这项违规。取消背钻后 QSFP2_RX1 的 15.25 GHz 插损从 2.272 增到 6.010 dB |
| 独立 DC | 85 °C 核心 60 A、67 球，最差压降 17.63227 mV，参考 17.64516 mV。VDDQ 8 A、238 球，最差压降 8.11012 mV，参考 8.08087 mV。逐球最大相对误差 0.434% |
| 独立 PDN | 重新划分铜片网格，173 条去耦支路、120 端口，10 kHz 至 30 MHz 共五工况。标称峰值 2.08121 mΩ，参考 2.07989 mΩ。C80/L120/ESR200 峰值 2.42557 mΩ，参考 2.42888 mΩ |
| PDN 全频误差 | 按参考 RMS 归一，最大 NRMSE 0.08553%，峰幅最大相对误差 0.15014%，峰频偏差 0%，网格变化最大 0.13588%。ngspice 另核验五个峰点。两组最大值落在 30 MHz 上边界 |

独立 SI 的限值为阻抗和延时 5%、插损 0.5 dB。PDN 限值为全频 NRMSE 10%、峰值 10%、峰频 5%、DC 5%。网格细化变化限值 3%。这些是实验判据。参考板仍受平滑铜、近似过孔、理想 AC 连接、简化 VRM 和电容模型限制。DC 只计算正电源铜路。此次选择异求解器交叉验证，没有同版实物测量。

辅助样本也已下载并实际运行。[RFSoC DFE](https://github.com/jamead/rfsocdfe-hw/tree/1d2a388383ef09bb33cfe1f51446806f710e2d8b) 20 层板的 PS_DDR4_A3 表层线宽 0.13716 mm，铜厚 0.042672 mm，介质 0.09652 mm，Dk 3.75。仅做裸线截面对照，FD 与 FEM 分别为 57.042 和 57.067 Ω。[OpenSIPI Olympus](https://github.com/rivosinc/opensipi/tree/3fcfe815f7fcf49ea82e358591b9c570e65f6c32/examples/Olympus) 的 4 个 PDN 文件各 626 点，参考阻抗 0.1 Ω。控制器与 scikit-rf 的全矩阵解析一致。两个辅助样本均未充当其他板的参考曲线。

### 复算公开基准

以下从仓库根目录运行。使用隔离的 Python 3.12、ngspice 42 和 KLU。工作目录下的第三方求解程序须按锁定版本审阅，原始发布件与复算输出必须分离。

```bash
B="$PWD/runs/lceda/benchmarks"
mkdir -p "$B"
uv venv --python 3.12 "$B/env"
P="$B/env/bin/python"
uv pip install --python "$P" numpy==2.5.5 scipy==1.18.1 shapely==2.2.0 \
  scikit-rf==2.3.0 matplotlib==3.11.2 triangle==20250106 sexpdata==1.0.2 \
  networkx==3.7 pandas==3.1.2 scikit-fem==13.0.0 reportlab==5.2.0
git clone --filter=blob:none --no-checkout https://github.com/seteiro/nova-ax16-20l-pcb.git "$B/nova"
git -C "$B/nova" checkout 16dbcc835e12b8d64b3ab6b13eff5f0b9216fe40 -- \
  hardware sim audit bom LICENSES releases/rev06/si releases/rev06/pi \
  releases/rev06/manufacturing releases/rev06/SHA256SUMS
mkdir "$B/replay"
mkdir -p "$B/replay/docs/figures" "$B/replay/releases/rev06/si/touchstone"
cp -r "$B/nova"/{hardware,sim,audit,bom} "$B/replay/"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MPLBACKEND=Agg
(cd "$B/replay/sim" && "$P" -c 'import eval_rev06_compare as r; r.study(r.power); r.study(r.serial)')
"$P" scripts/check_lceda_nova_replay.py
"$P" scripts/lceda_nova_si.py
"$P" scripts/lceda_nova_pdn.py
```

比较报告分别是 `replay-comparison.json`、`independent-si/summary.json` 和 `independent-pi/report.json`。核对 `replay_passed`、`passed` 和 `matched`。每份脚本独立执行自己的检查。运行前归档已有结果或选择干净的实验目录。

## 实际重开测试板

源自控制器的 MIT Blink 样板。D2 在顶层，LED_X 为 R1.2 到 D2.1 的 14.45006 mm 测试线。V_LED 以 D1.2 为源、C1.1 为去耦端、R1.1 为观察端。两网线宽都是 0.254 mm。内层 15 由 5 条相互覆盖的 98 mil GND 铜带组成连续参考区，2 个 GND 通孔连接回路。先前的独立 PLANE 和 POUR 试验均缺少宿主基线 DRC，已经中止且没有写入。导出的 POUR 填充使用 `complexPolygon`。本次证据不能证明通用平面填充的宿主往返已通过。

板上介质 Dk 4.2、Df 0.017，阻焊 Dk 3.3、Df 0.02。材料和负载由本次实验显式指定。固定电源为 3.3 V，噪声预算 50 mV，阶跃 0.1 A，目标 0.5 Ω。源阻抗为 10 mΩ 串联 1 nH，去耦为 10 µF、ESR 10 mΩ 和 ESL 0.5 nH。没有将这些值当作原 LED 电路或 Smart Home 的实测参数。

第一条路径由三角形有限元提取截面参数，使用分布参数传输线和节点导纳矩阵。第二条路径由有限差分独立提取截面参数，在 ngspice 进行 16 段与 32 段 π 网络求解。两者共用有限厚度光滑铜表面阻抗和近似回流宽度。SI 采用 50 Ω 双端口，1 MHz 至 5 GHz 共 101 点。PDN 做独立直流工作点和 10 kHz 至 30 MHz 共 121 个交流点。用实际重开线段和焊盘端点建图，核对磁盘叠层和导出的物性。模型假定均匀表层微带，未求解整板三维回流、焊盘、连接器、封装、温升或真实器件波形。

| 改动 | 阻抗 FEM / FD | PDN 最大值 FEM / ngspice | 目标 |
|---|---:|---:|---|
| 表层介质 100 µm | 39.332 / 39.319 Ω | 0.67458 / 0.67439 Ω | 两者都未达到 |
| 表层介质 148 µm | 50.112 / 50.094 Ω | 0.79222 / 0.79198 Ω | 电源未达到 |
| 148 µm，D1 向负载移动 310 mil 后重新布线 | 50.112 / 50.094 Ω | 0.33484 / 0.33476 Ω | 两者均达到 |

最终设计的延时为 85.640 / 85.636 ps，5 GHz 插损为 0.31027 / 0.31059 dB，DC 等效电阻为 24.331 mΩ。全频复阻抗 NRMSE 为 0.02274%。三个设计的最大阻抗都在 30 MHz，不能外推更高频率。该结果验证的是受控测试板级模型，未对 32 网工程或 HDI 工程给出产品电气认证。

### 生成和复核

在配对工作树中先设置[开发环境](development.md)。为每次尝试选新目录。以 `--layers 20 --first-order` 单独生成 HDI 样板，输出的 `netRoutes` 和 `fabricationProfile` 随控制器预览一起提交。仿真样板则采用下面的流程。

```bash
python "$LCEDA_CONNECT_ROOT/scripts/prepare-routing-multilayer.py" --layers 20 --output "$CONTROL"
python scripts/prepare_lceda_coupon.py "$CONTROL" "$SAMPLE" --outer-um 148 --short-rail
# 由控制器使用 $SAMPLE/stack-proof.json 中的 pcb、nets、netRoutes 和 electricalIntent。
# 对预览修订号执行一次确认，待宿主恢复为 verified 后，在相同运行环境下执行。
"$P" scripts/lceda_coupon_sim.py --run "$RUN" --source "$SAMPLE/project/board20.eprj3" \
  --agent-python "$LCEDA_ROUTING_AGENT_PYTHON" \
  --controller "$LCEDA_CONNECT_ROOT/integrations/pcbworld-m1/project_route.py" \
  --controller-python "$CONTROLLER_PYTHON" --collector "$COLLECTOR" --out "$NEW_OUTPUT"
```

试验对照分别用 `--outer-um 100` 和 `--outer-um 148`，省略 `--short-rail`。控制器 Python、采集器、受信任 Agent、引擎及工作板转换器应与该轮档案匹配。程序会重新执行控制器恢复和 `verify-plan`。输出目录须不存在。退出码 0 表示交叉核验和目标都通过，2 表示求解器结果一致但目标未达成。异常或交叉核验失败返回 1。

`report.json` 记录输入、求解代码及文件摘要、端口、网络、叠层、模型、误差和判定。`fem.s2p`、`fd16.s2p` 和 `fd32.s2p` 按 S11、S21、S12、S22 顺序输出。`pdn.csv` 包含 DC 与逐频复阻抗。两套 ngspice 子目录保留原始网表、日志和结果。本轮结果目录位于 `runs/lceda/benchmarks/coupon-{100,148,short}-final/`，交付压缩包只含摘要和数值结果。
