# 原生 20 层 RFSoC 的差分对与共用回流孔

以 RF21 为起点的后续实验见[恒间距、等长补偿与电气反馈](lceda-optimization.md)。

嘉立创 EDA 专业版 4.1.128 在三个新工程副本中分别完成改线、单侧约束地孔、双侧约束地孔的验证。每次写入后均显式保存，关闭编辑器，再用不同会话和渲染进程打开。写后与重开的全板飞线和 DRC 违规均为 0。三份工程保留在本机。

## 两处改动

| 工程 | 来源与改动 | 重开核对 |
|---|---|---|
| RF16 | 已重铺的原生基线 | 20 层、1,341 个具名网络。时钟负线有五处参考覆盖缺口 |
| RF19 | 从 RF16 同时替换 DAC 时钟正负线各一段 | 移除两线后的 2 条飞线和 4 项连接错误全部消除，新增十段，另保留 28,577 段、5,352 个过孔、930 个器件和 6,368 个焊盘 |
| RF20 | 从 RF19 在 SATA TX_N 附近加一个 GND 通孔 | 孔 ID `7673ac33324cad40`，重铺 89/89 区 |
| RF21 | 从 RF19 用 SATA TX_N 与 TX_P 共同约束一个 GND 通孔 | 孔 ID `b9572b91ab7ea6c5`，重铺 89/89 区 |

两条 DAC 时钟线均无换层，回流孔实验选用同板的 SATA 过渡。RF20 与 RF21 各有 28,587 段线、5,353 个过孔。两次都复核了原有走线、过孔、器件、铺铜父区和其他保护记录。实铺铜回读有 875 个形状，含 713 个热焊连接，38,050 个孔洞。两份副本之间没有叠加地孔。

## 联合搜索与等长补偿

`route_agent.integrations.lceda.pair.plan_pair` 对同一外层的两条已核验路径求解。每腿最多改一段未锁定的水平或竖直线，保持原端点和线宽，用两个 45° 斜段接入偏移线。先搜索缺口附近的最小可行横移，再根据斜段增加的长度反推配对横移，试取相邻编辑器刻度。若只有长度差超限，则仅调整短腿。按最终路径核算间距，在原始参考岛上复查全长、线宽和端帽。路径含换层、多段缺口、源规则无法匹配或预算内无解时拒绝。

- 实铺 GND 参考为物理 L2（宿主 ID 15），追到 J11.2。线宽 3.1 mil，板内最小线间距 3.5 mil，两线实际最小边距 36.9 mil。两条独立 SSMP 引线间距较大，实验没有验证紧耦合差分对的恒定间距。
- N、P 线分别偏移 −0.7500、−0.7499 mil。负线的 0.860195 mm 缺口消失，最终整条线的最小参考余量分别为 0.462906、0.912601 mil。RF16 的 N、P 长度为 28.950378、28.950381 mm，RF19 为 28.966160、28.966161 mm。
- [先前的单线实验](lceda-reference-repair.md) RF18 留下 15.779 µm 长度差。用同一算法离线只调 P 线也能补偿。联合修复从 RF16 的 3.027 nm 减至 0.923 nm。独立取两网做 KiCad 物理层投影，原生网格读数为 3.144 → 0.659 nm。两者都表示设计坐标下的中心线差，不能据此承诺成品公差或时钟偏斜。

## 共用回流孔

先沿信号路径追到两片参考铜，确认两腿共用相同铜岛，按实际焊环核对接地路径。优先复用合格回流孔。指定 `--mate` 后，在以两个信号孔为圆心的距离约束交集中搜索，先减小两侧距离差，再缩短较远距离。网格最细为 0.25 mil，落点四舍五入后重新核对。拒绝板边、线路、焊盘、其他过孔、钻孔和锁定约束冲突。只有显式指定全层焊环尺寸并能重铺时，才允许暂时让已核实来源的填充和热焊连接参与重建。

两副本的孔外径 18 mil，钻径 8 mil，贯穿全板。两片参考铜为 L2、L19（ID 15、32），接地锚孔 `59bcdc69950166ec` 连至 P10.45。重铺后均检查锚孔与新孔的焊环和同岛接触。RF20 到 N 的距离从 3.1250 缩至 0.5750 mm。RF21 到 N、P 的距离从 3.1250、3.0414 缩至 0.7483、0.7826 mm。双侧均在试验上限 0.8 mm 内。RF20、RF21 的最小参考焊环外铜余量分别为 0.555、7.375 mil。

## 电气证据

[五窗三维静电求解](lceda-pair-fields.md)同时求解两条时钟线、有限地铜、地孔和介质。五个缺口附近的差模电容增量为 0.163 至 0.380 fF。四面体独立装配与三棱柱装配所得增量相差最多 0.0252 fF。绝对电容受边界和网格影响明显，五个窗口不可直接相加。

SATA 窗口用实际地铜、换层孔和回流孔做局部准静态 PEEC，假设孔壁 20 µm。下表为 500 MHz 幅值。近端、远端耦合的激励是 RX_N，受扰线为 TX_N。差模和模式转换在单独的 TX_P、TX_N 模型上计算。

| 指标 | RF16 | RF20 | RF21 |
|---|---:|---:|---:|
| 跨对近端耦合 | 0.053201 | 0.023129 | 0.025466 |
| 跨对远端耦合 | 0.048802 | 0.018887 | 0.021128 |
| TX 差模转共模 Scd21 | 0.006575 | 0.010307 | 0.007176 |
| TX 差模传输 Sdd21 | 0.998873 | 0.998850 | 0.998877 |

优先验证 RF21 的共用孔方案。它满足两侧距离限制，模式转换低于 RF20，代价是跨对远端耦合较 RF20 高。RF21 与 RF16 的 Scd21 幅值差约 0.00060，小于 RF16 最后两档网格之间的最大复数差 0.00103。Sdd21 的微小变化也不足以判断改善。只求解了 10、100、500 MHz，未计封装、中间平面和完整焊盘场，不能据此判定 SATA 性能合格。

[电源铜面复算](lceda-plane-resistance.md)固定电极和窗口。相对 RF19，RF20 在 200 mil 方窗内每层 X、Y 向电阻增加 135.59、207.46 µΩ，RF21 增加 144.76、209.06 µΩ。改变窗口会改变结论。全板理想平面模型与局部避空模型分开报告。

全板扫描逐端口配对 741 条信号和 313 个电源分支。RF16 至 RF21 只有两条 DAC 时钟曲线发生变化。带负载的 96 条信号、34 个无源供电网络（40 条电源轨，626 个端口）和器件模型的数组均相同。电源模型将铺铜视为等电位，未计入地孔避空造成的局部电阻变化。2,478 个 PDN 采样点与 ngspice 的最大相对偏差为 1.33 × 10⁻⁹ 以内。该对照检查同一电路的数值解。

### 产品级判据还缺哪些证据

[冻结源板](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/bpm_dfe.kicad_pcb#L60714-L60731)将 U9.N5、N4 标为 DAC 时钟输入。按 [AMD DS926 表 3](https://docs.amd.com/r/en-US/ds926-zynq-ultrascale-plus-rfsoc/RF-Converters-Clocking-Characteristics)中 ZU4xDR 的外部时钟条件做筛查。假设旁路 PLL、理想交流耦合、两路 50 Ω 源、片内浮接 100 Ω 差分终端，求解共模反射。在端口要求 0.9 至 2.8 VppD，且正弦峰值斜率 πfVppD 至少 4 V/ns。该斜率只是必要条件。91 个采样点覆盖 500.9 MHz 至 5 GHz。例如 RF21 在最低采样点需要约 2.658 至 2.928 VppD 的差分入射波。该值依赖两腿独立的平面传输模型，不能当作发生器设置。

仍需核对具体速度等级、实装时钟源、48% 至 52% 占空比、抖动、成品叠层和封装。[TI 器件复算及网表疑点](lceda-device-models.md)对其他端口有效，不能代替这对时钟的输入验证。公开的 [BNL 运行资料](https://technotes.bnl.gov/PDF?publicationId=225900#page=6)使用 ZCU208 评估板。未找到与此设计修订、测量端口及工作点匹配的去嵌 S 参数、实测时钟波形、负载阶跃和电源阻抗。保留 `productAcceptance=null`。

## 离线复算

在仓库根目录使用基准 Python 环境。下列命令仅生成提案或分析已重开的副本。输出文件须为新文件，脚本不会调起编辑器。

```bash
N=runs/lceda/native
P="$N/pair"
B=runs/lceda/benchmarks/env/bin/python
export PCBWORLD_ROOT="$PWD/runs/lceda/integration-worktrees/PCBWorld-LCEDA"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
"$B" -m scripts.lceda_pair_repair \
  --saved "$N/return/rf16/project/pcb/RFSoC.epcb2" --reopened "$N/return/rf16/evidence/reopened.json" \
  --net /fpga___DACs/SSMP_DAC_CONN_N --mate /fpga___DACs/SSMP_DAC_CONN_P --reference GND \
  --step-mil 0.25 --max-offset-mil 2 --margin-mil 0.25 --max-extra-mil 1 --max-skew-mm 0.00001 \
  --out "$P/new-request.json"
"$B" -m scripts.lceda_native_returns \
  --saved "$P/rf19/project/pcb/RFSoC.epcb2" --reopened "$P/rf19/evidence/reopened.json" \
  --net /serial_port/sata_tx_n --mate /serial_port/sata_tx_p --reference GND \
  --trial-max-mm 0.8 --repour-via-mil 18 8 --verify "$P/rf21-via.json"
"$B" -m scripts.lceda_clock_input --sweep "$P/sweep/rf21" \
  --sha256 "$(cat "$P/sweep/rf21.sha")" --out "$P/clock21-check.json"
```

`--max-skew-mm` 约束设计中心线长度差。此处选择 10 nm 作为算法回归测试。去掉回流孔命令的 `--mate` 并将 `--verify` 的文件改为 `rf19-via.json` 可复现 RF20。将输入切到 RF21，保留双侧约束并移除 `--repour-via-mil` 和 `--verify`，应返回 `reuse` 和同一孔 ID。

依照[四仓边界](lceda-boundaries.md)，双线请求由 PCBWorld 独立验证，控制器在独立副本使用 `apply_detour(..., pair=True)`。加孔前须另行审查并绑定提案摘要。只有控制器的 `native_repour.apply` 和后续 `replay` 均通过，才把新孔计入回流结果。每轮复算先核对保存板、快照、求解程序和输出摘要。原始板、回执、厂商模型和求解工件留在本机。

本机 `$P/export` 有主包 `RF16-RF20-SI-PDN.zip` 和增量包 `RF20-RF21-SI-PDN-delta.zip`，共 743 个 S2P 和 15 个 S4P。分别解压，在各自的目录执行 `sha256sum -c SHA256SUMS`。增量包只列出有变化的场解和对照数据，平面扫描、负载和器件曲线复用主包的 RF20 结果。
