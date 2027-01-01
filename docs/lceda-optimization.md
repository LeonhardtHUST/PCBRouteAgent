# 恒间距差分对与 SI、PDN 反馈

**RF24 通过了副本写入和重开检查，产品级电气验收仍未完成。** RF21 的 ADC 对已有连续参考面，原始几何长度差只有 1.554 nm。本次要求走线发生非零偏移并增加共用地孔，用来检验自动规划和重铺反馈。若无需移动导线，不应据此建议改版。

后续在 RF24 副本上对同一换层差分对完成联合实验，详见[换层差分对](lceda-transition.md)。下文保留 RF21 至 RF24 的原始命令和历史组合。

## 规划器适用范围

- `route_agent/integrations/lceda/coupled.py` 在指定的平行等宽线段上生成两组五段绕行，保留原端点。按 45° 斜线的公法线错开拐点，逐段检查正投影重叠、法向边距和全路径最小间距。间距容差为两个编辑器刻度，即 0.0002 mil，仍须满足板规。等长微调受间距和覆盖约束，不能满足时逐刻度退回。大失配由 `plan_matched` 在允许调长的扇出段尝试补偿。扇出和主段分别输出，扇出写入后须根据新快照重算主段。锁定及导入的非网格线只参与长度、覆盖和间距计算。
- 同一换层差分对使用 `scripts.lceda_via_feedback.plan_transition`。输入是经审查的孔位、两段顶层走线范围、几何障碍、层序和电源铜窗。每个孔位先求固定电极直流解，再把孔作为障碍重新规划双线。仅对可行的完整组合求局部 PEEC。六层合成算例有两个偏移和两个地孔位置，其中一个组合间距不足。另三个组合分别求解，固定孔位改变走线时，模式转换随之变化。此路径只输出离线候选。
- RF21 上符合紧耦合条件的 ADC 时钟对在顶层，两腿均没有换层孔。实际回流孔针对另一对跨层的 CLK104_AMS_SYSREF。故实板按两个不相交的窗口组合选优。程序拒绝用这一模式给共用信号网或重叠窗口拼接独立得分。无法从这次实板推断同一换层对的联合写入效果。
- `route_agent/integrations/lceda/feedback.py` 先排除违反硬限制的组合，再求 Pareto 前沿。每项成本按当轮可行取值范围归一化，最小化最大加权损失，再比较损失总和和稳定标识。默认等权。命令行可用 `--weights` 调偏好，`--limits` 设置额外硬限制。缺值、非有限值、来源不同或端口不匹配时拒绝比较。重开复算若超出原限制则返回 `replanRequired=true`。缺失电极拒绝计分，程序不会自动重试写板。

RF21 实验的硬限制是全线长度差不超过 0.00001 mm、两条信号孔到共用地孔都不超过 0.8 mm。优化项为粗细两档中较大的 |Cdc|/Cdd 和 |ΔCdd|、三频中最大的 |Scd21|、三层两方向中最大的电阻增量。这些是实验参数，产品预算另需提供。

## 三次副本写入

专业版 4.1.128 关闭原编辑器后，用独立会话和渲染进程重开同一副本。三个副本写后和重开后均为全板 0 飞线、0 DRC。下表中的摘要对应落盘 PCB。

| 副本 | 来源和操作 | SHA-256 |
|---|---|---|
| RF21 | [既有原生 20 层基线](lceda-pair.md) | `a105193a8842cf52dea44196240b44a56e54c884b50af3f92cfc812a3abca909` |
| RF22 | RF21 的 ADC 时钟两线替换为十段 | `1cdfe8460e6944999fa6cf2e666384298cbbecb8afbb24e84ff832ec6c00c5a2` |
| RF23 | RF22 加入孔位 0，重铺 89/89 区 | `392deee6db7994c87f87ce18503355327e855150a0b32a0513ba57196bae2f44` |
| RF24 | RF22 另建副本，采用重选孔位 4，重铺 89/89 区 | `aefdfeecc2733fb7a268572985d5d86004d21b2f9606ccc85afea3abb20d1c7a` |

RF22 移除两段后暂时出现 2 条飞线、4 项连接错误，写入后清零。保护了其余 28,585 段线、5,353 个孔、930 个器件和 89 个铺铜区。RF23、RF24 各保留 RF22 的 28,595 段线和旧孔，只允许新增一个 GND 通孔和实铺填充变化。两孔均为 18/8 mil，复核了到 J7.A08 的接地路径和 L2、L19 的铜接触。

ADC 线宽 3.1 mil，目标边距 3.65 mil，规则下限 3.5 mil。P/N 分别偏移 2.1001、2.1000 mil，整条路径几何长度差降到 0.550 nm。独立投影到 KiCad 9.0.8 的 1 nm 网格，27 段线的 182 组跨腿距离中最小边距 92,707 nm，五组法向边距为 92,710、92,710.767、92,707、92,710.767、92,710 nm。最短共同投影约 4.42 µm。投影全长差为 0.931 nm。数字精度不表示制造公差或封装端时延。

## 电气反馈改变了哪一步

首轮从 2,797 个合法网格点中选六个代表点，与六种双线偏移形成 36 个组合，六个在前沿。初选孔位 0 的中心为 (1524.9221, 490.0033) mil。按间距规则预测的避空半径为 28.685 mil，RF23 实铺圆弧半径为 32.785 mil，三层电源铜在窗口底边均缺 26.432 mil。初次直流增量预测 2.285 mΩ 因而失去可比性。

`replan` 绑定 RF22 的写入决策、RF23 的回执和两次独立重开记录，复核原电极与基线解。以实铺轮廓到孔心的最小距离加 0.03 mil 离散余量校准同尺寸孔的圆形避空，不缩小板规。排除孔位 0、1、2、5，重算 3、4 的电源平面电阻，再对 12 个组合重新排序。保留 ADC 方案 0，改选 (1525.0420, 496.0021) mil 的孔位 4。两次决策的走线几何相同，未重复写线。

| 指标 | RF21 | RF23 | RF24 |
|---|---:|---:|---:|
| SYSREF P/N 最近回流距离，mm | 1.2415 / 1.2197 | 0.6648 / 0.6768 | 0.7287 / 0.7397 |
| 500 MHz 模式转换幅值 | 0.0005060 | 0.0000319 | 0.0000897 |
| 500 MHz 差模传输幅值 | 0.9988455 | 0.9988451 | 0.9988427 |
| 500 MHz 近端 / 远端耦合 | 0.02324 / 0.01834 | 0.00698 / 0.00449 | 0.00795 / 0.00492 |

500 MHz 是模型采样点。三次网格细化的模式转换差分别约 0.000380、0.000043、0.000396，无法据此确定两处新孔谁的模式转换更低。ADC 三维静电窗的细网格差模电容由 87.414 增至 88.756 fF，交叉项由 0.378 降至 0.357 fF。该窗只含目标两线、相邻地铜、地孔和介质。没有包含所有邻线、封装、损耗和宽带端口。

### 局部电源平面

电极窗口为 X 1475–1575、Y 460–530 mil。层 ID 20、22、23 对应 VCC_3.3V、ADC_AVCC_AUX、VCC_5V。采用 17.272 µm 铜厚、1.724×10⁻⁸ Ω·m 电阻率和 20 µm 假设孔壁。两方向分别施加 1 V 与 0 V，其他边界绝缘。

- 四整边电极下 RF23 增量未知。RF24 相对 RF22 的 X/Y 增量预测为 6.381/1.058 mΩ，重开轮廓一次元解为 6.331/1.057 mΩ。同弓高独立二次元组装求得 6.337/1.057 mΩ。圆弧弓高从 0.02 降至 0.00125 mil 后，二次元解为 6.365/1.058 mΩ。
- 另以相同的分段电极比较两孔。只把底边电极改为 X 1475–1505 和 1545–1575 mil 两段。细化二次元解显示 RF24 相对 RF23 的 X/Y 增量约为 +0.983/+0.080 mΩ。**RF24 恢复了完整测量窗口，同时付出了更高的局部电阻代价。** 两种电极口径不能混算。

RF21 到 RF24 逐端口对应 741 条信号与 313 个电源分支，只有两条 ADC 线的扫描数组不同。带负载的 166 个数组和器件模型的 21 个数组均相同。负载模型按等电位平面处理，不能反映上述局部变化。扫描的 84 个 ngspice 对照点最大绝对差约 3.84×10⁻¹¹，带负载 PDN 的 2,478 个对照点最大相对差约 1.32×10⁻⁹。这些对照只验证相同模型的数值一致性。

## 产品级还要核对什么

[源板 AD5/AD4 引脚](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/bpm_dfe.kicad_pcb#L51255-L51270)是 Tile 225 的时钟输入。[AMD DS889 表 6](https://docs.amd.com/api/khub/documents/Pa6T7NxoJJAPnqu~CbhDfg/content#page=8)给出的 ZU47DR 配置为 Dual ADC。根据 [DS926 表 3](https://docs.amd.com/r/en-US/ds926-zynq-ultrascale-plus-rfsoc/RF-Converters-Clocking-Characteristics)，`lceda_clock_input --mode adc-dual` 按旁路 PLL 的 1–5 GHz 范围筛查。采用 50 Ω 源、理想外部交流耦合、跨线 100 Ω 负载、正弦斜率和两条独立单端线模型。RF24 的 81 个采样点在这些假设下共有的入射幅度区间约为 1.411–3.049 VppD。芯片端为 0.9–2.8 VppD。该区间仅给必要条件，不覆盖连续频带、封装偏斜、抖动和真实源端失配。

- [公开固件](https://github.com/NSLS-II/rfsoc-dfe/blob/323b3d35d7b84820c3d69bcdb9fde4c09f32be01/src/hw/tcl/system.tcl#L269-L288)配置 ADC2、ADC3 的 PLL，与 J9/J13 直送 Tile 225 的假设不同。需确认实装芯片、实际时钟通路、外部隔直和寄存器回读。
- [主机连接器表](https://docs.amd.com/r/en-US/ug1437-clk104/SAMTEC-LPAM-Host-Interface-Connector)将 B8/B9 接至 SDCLKout3。[初始化表](https://github.com/NSLS-II/rfsoc-dfe/blob/323b3d35d7b84820c3d69bcdb9fde4c09f32be01/src/sw/src/i2c_devices.c#L15-L34)对 0x10E 写入 0x78。按 [TI 数据手册表 24](https://www.ti.com/lit/ds/snas605/snas605.pdf#page=66)，该输出组在这份配置中断电。另有 [R255、R256 标值和料号冲突](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/fpga___DACs.kicad_sch#L40449-L40568)，不能用 0 Ω 或 500 Ω 替代装配确认。局部 SI 端口止于电阻前。
- 仍缺本次板版号、叠层和装配一致的去嵌四端口或示波数据、供电端口、负载阶跃、噪声预算和阻抗实测。公开的 [IPAC 2024 束流结果](https://proceedings.jacow.org/ipac2024/pdf/WEPG08.pdf)采用不同平台。所有报告的 `productAcceptance` 保留为空。

## 离线复算

在仓库根目录使用基准环境和本机已有副本。先用下面的命令重算最初六条走线和六个孔位。求解会占用较多内存，输出目录应为空。

```bash
set -e
N="$PWD/runs/lceda/native"
B="$N/pair/rf21"
Z="$N/optimize"
D="$(mktemp -d)"
P="$PWD/runs/lceda/benchmarks/env/bin/python"
export PCBWORLD_ROOT="$PWD/runs/lceda/integration-worktrees/PCBWorld-LCEDA"
export PYTHONPATH="$PCBWORLD_ROOT:$PWD"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
i=0
for dx in 2.1 2.5 3 -2.1 -2.5 -3; do
  "$P" -m scripts.lceda_coupled --saved "$B/project/pcb/RFSoC.epcb2" \
    --reopened "$B/evidence/reopened.json" --net /fpga___ADCs/SSMP_ADC_CONN_P \
    --mate /fpga___ADCs/SSMP_ADC_CONN_N --reference GND \
    --line d43a6c7f23346688 --mate-line e00e7853c434a425 --margin-mil .25 \
    --start-mil 816.5 --end-mil 826.5 --gap-mil 3.65 --offset-mil "$dx" \
    --out "$D/$i.json" > "$D/$i.plan.json"
  i=$((i+1))
done
"$P" -m scripts.lceda_coupled_field --before "$B" --window-mil -114 788 -40 855 \
  --gap-mil 3.65 --out "$D/fields.json" "$D"/[0-5].json
"$P" -m scripts.lceda_via_feedback evaluate --before "$B" --pair CLK104_AMS_SYSREF_{P,N} \
  --trial-max-mm .8 --repour-via-mil 18 8 --window-mil 1475 460 1575 530 --wall-um 20 \
  --target-mil 1525 490 --target-mil 1524 490 --target-mil 1526 490 \
  --target-mil 1525 493 --target-mil 1525 496 --target-mil 1525 500 --out "$D/vias"
"$P" -m scripts.lceda_optimize --fields "$D/fields.json" --vias "$D/vias/scores.json" \
  --max-skew-mm .00001 --max-mm .8 --out "$D/decision" --pairs "$D"/[0-5].json
```

`selection.json` 绑定求解输入和两项提案，`request.json` 绑定决策。Connect 以 `pair=True` 和原始决策字节执行双线副本审查。后续孔位必须用 `scripts.lceda_via_feedback.rebind` 在重开后的 RF22 重新检查同一点。没有经过授权的宿主操作时，只允许在已保存的副本上离线复算。以下命令使用真实写入时冻结的文件，避免把新跑出的结果误认为原回执。

```bash
"$P" -m scripts.lceda_via_feedback replan --before "$Z/rf22" --after "$Z/rf23" \
  --review "$Z/review22.json" --scores "$Z/vias/scores.json" --decision "$Z/decision" --out "$D/vias24"
"$P" -m scripts.lceda_optimize --fields "$Z/fields.json" --vias "$D/vias24/scores.json" \
  --max-skew-mm .00001 --max-mm .8 --out "$D/decision24" --pairs "$Z"/tight/[0-5].json
"$P" -m scripts.lceda_coupled_field --before "$B" --reopened "$Z/rf22" \
  --repour "$Z/rf24" "$Z/review24.json" --window-mil -114 788 -40 855 --gap-mil 3.65 \
  --out "$D/fields24.json" "$D/decision24/request.json"
"$P" -m scripts.lceda_via_feedback verify --before "$Z/rf22" --after "$Z/rf24" \
  --review "$Z/review24.json" --window-mil 1475 460 1575 530 --wall-um 20 --out "$D/recheck24"
"$P" -m scripts.lceda_optimize --fields "$Z/fields.json" --vias "$D/vias24/scores.json" \
  --max-skew-mm .00001 --max-mm .8 --out "$D/readback24.json" --pairs "$Z"/tight/[0-5].json \
  --readback "$D/fields24.json" "$D/recheck24/verified.json"
```

如果对 RF23 执行 `verify`，应得到含 `pdnComplete=false` 的部分报告及非零退出码。遇到未知写入状态，只查询或回读。运行目录、原板、重开快照和器件资料均留在本机。
