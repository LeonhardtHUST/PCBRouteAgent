# RFSoC DFE 器件模型与复算

[rf16 重铺后的通道](lceda-repour.md)接入 TI 缓冲器的输入模型后，U9.D6 到 U11.2 在 250.95 MHz 的接收电压与入射波幅值之比从 **0.888 变为 2.623**。这是相同焊盘上的小信号扫频结果。实际驱动波形、封装、实装清单、端口限值和同版测量仍缺，`productAcceptance` 保持 `null`。

## 先核对电源使能

[固定版本的原理图](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/ddr_term_reg.kicad_sch#L5782-L5808)把 U22.7、U53.7 的 EN 接到 `pwr_good`。沿 [psm 页的两处连接点](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/psm.kicad_sch#L3984-L4050)继续查，`pmbus_scl` 和 `pmbus_sda` 的支线分别在 (50.8, 218.44) 和 (40.64, 218.44) mm 接入同一条 [水平线](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/psm.kicad_sch#L5910-L5919)。[源板 U1 的 A2、A1、OE](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/bpm_dfe.kicad_pcb#L126018-L126045)也同属 `pmbus_scl`。重开清单中该网共 17 个焊盘，包括 U8.20、U10.10、U10.11、U22.7 和 U53.7。

这项合并可追溯到导入前的公开文件。DRC 通过仍需核实设计意图。应对照原始网表、装配版本和断电通断记录，确认时钟、数据、使能是否应分开。现有资料无法判定实板状态，复算保留稳压器开路条件。

## 端口与负载

- U11、U12、U20、U29、U43 至 U46 均标作 SN74LVC1G125DBVR，封装 SOT-23-5。[TI 产品页](https://www.ti.com/product/SN74LVC1G125)提供 [SCEM639 行为 SPICE](https://www.ti.com/lit/zip/SCEM639)。ngspice 42 以 PSpice 兼容模式直接加载原网表，25 °C、理想 3.3 V、OE 接地、A 静态低、Y 开路。对 A 脚做交流小信号分析，输入导纳约为 1.005 µS 加上 4.5 pF 电容的导纳。此模型由典型参数生成，未验证整个扫频范围内的高频封装响应。
- 逐网核对两端焊盘 ID。4 条 U9 输出线需反转原始二端口方向，另 4 条从前面板接插件入射。50 Ω 参考下，负载反射系数为 `Γ = (1 − 50Y)/(1 + 50Y)`，A 脚电压与入射波之比为 `(1 + Γ) S21/(1 − Γ S22)`。对照组将 A 端匹配至 50 Ω。沿用原报告的 1 MHz 至 5 GHz 共 101 个频点，取样峰值不能直接换算成实际过冲。
- 8 条通道中，U9.D6 到 U11.2 的采样电压比最高。该频点的输入反射幅值从 0.371 升至 0.867。全部通道的复反射系数和复电压比，FEM 分布参数解与细网格 FD 解最大绝对差为 0.00299，FD 粗细网格最大差为 0.00694。两种通道算法共用同一负载。原三维场报告另算 SYSREF 及 SATA，没有覆盖这 8 条线。
- U9 的 PCB 字段是 XCZU47、FFVG1517，未填完整料号。[原理图符号](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/fpga___ADCs.kicad_sch#L1798)同时出现 `XCZU47DR-1FFG1517I` 和 [`XCZU47DR-1FFVG1517I`](https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/fpga___ADCs.kicad_sch#L2722)。[AMD 封装表](https://www.amd.com/en/developer/resources/adaptive-socs-and-fpgas/package-pinout-files/zynq-ultrascale-plus-package-device-pinout-files.html)列有 XCZU47DR 的 FFVG1517 封装。实装速度等级、I/O 标准、驱动强度和压摆率待核，未套用 [AMD 仿真模型](https://www.amd.com/en/support/downloads/adaptive-socs-and-fpgas/device-models/simulation-models.html)。

## DDR 端接电源

U22 和 U53 标作 TPS51200DRCT。R182/R183、R299/R300 各为两只 10 kΩ 电阻，按 1.2 V 对半分压，假设 VTT 为 0.6 V。每路有 4 只 [10 µF](https://yageogroup.com/download/specsheet/CC0603KRX5R5BB106) 和 6 只 [0.1 µF](https://yageogroup.com/download/specsheet/CC0201KRX5R5BB104) 的 YAGEO X5R 电容。两份资料第 2 页的偏压曲线在 0.6 V 附近均下降约 1% 至 2%，本次从图上估读 1.7%。只改变这一项，保留 20 µm 孔壁假设，分别从 U22、U53 的 VO 脚 3 对 PGND 脚 4 测试无源网络。

| 每路 | 标称值 | 按典型偏压曲线估算 |
|---|---:|---:|
| 并联总电容 | 40.6 µF | 约 39.9 µF |
| VTT_PSDDR 在 1 kHz 的阻抗幅值 | 3.9201 Ω | 3.9879 Ω |
| VTT_PLDDR 在 1 kHz 的阻抗幅值 | 3.9201 Ω | 3.9879 Ω |

1 至 100 kHz 的 21 个频点上，降容后节点法与 ngspice 的最大复数相对差为 1.33 × 10⁻¹¹ 以内。[TI 指定的 DDR 最小输出电容为 20 µF](https://www.ti.com/product/TPS51200)。曲线只给典型变化，未包含装配、温度、容差、ESR、ESL 及老化的最差组合。表中阻抗不含稳压器反馈。TI 的 [PSpice 平均模型](https://www.ti.com/lit/zip/SLVM069)和[瞬态模型](https://www.ti.com/lit/zip/SLVM068)为加密库，[TINA 平均模型](https://www.ti.com/lit/zip/SLUM151)和[瞬态模型](https://www.ti.com/lit/zip/SLUM149)为专用格式，均未接入 ngspice。U2、U13、U38、U59 对应的 [LTM4644](https://www.analog.com/en/products/ltm4644.html) 模型由 LTspice 提供。

[村田 MLCC 散射参数](https://www.murata.com/en-eu/tool/data/sparameterdata/sparameter-mlcc)为无直流偏置条件下的典型值。本次未下载该库，未将其用于 YAGEO 电容。未使用要求另行接受条款的 TI IBIS 文件。模型及下载资料只在本机保留。

## 同版实测范围

[公开项目固定提交](https://github.com/jamead/rfsocdfe-hw/tree/1d2a388383ef09bb33cfe1f51446806f710e2d8b)提供板、原理图和库。查到的 [NSLS-II 定制 RFSoC DFE 介绍，第 22 页](https://proceedings.jacow.org/ibic2023/talks/mo3i01_talk.pdf#page=22)描述原型设计，[BNL 束流测试资料](https://technotes.bnl.gov/PDF?publicationId=225900#page=6)采用 ZCU208 评估板。未找到能绑定到 rf16 铜版、相同装配和探测参考面的 TDR、VNA 或负载阶跃原始数据。应记录板号、夹具去嵌、端口顺序、激励和工作状态，再与本次模型逐频比较。

## 离线复算

使用 [重铺实验](lceda-repour.md)的固定源板、逐网结果和已审负载报告。把 TI 原始 ZIP 存为 `$W/scem639.zip`，脚本会核对压缩包摘要。命令适用于 Python 3.12、仓库测试依赖和 ngspice 42，输出目录须为新路径。

```bash
J=runs/lceda/native/return
W=runs/lceda/native/automatic/models
python -m scripts.lceda_device_model --load "$J/load/inward" --sections "$J/sweep/rf16" \
  --load-sha256 c51251888b8932fffa7313236dcd99f4d24c842c22002d773c52c5c79d0ec4b2 \
  --archive "$W/scem639.zip" --out "$W/receiver-vtt-replay"
python -m unittest route_agent.tests.test_lceda_device_model
```

`report.json` 记录输入和输出摘要、端口、适用条件与数值偏差。`curves.npz` 中信号数组按 FEM、FD 粗网格、FD 细网格排列，末维是反射和电压比，名称带 `_50ohm` 的数组为匹配对照。两路 VTT 数组依次为标称与偏压估算结果。输出含厂商网表，仅用于本地复算。
