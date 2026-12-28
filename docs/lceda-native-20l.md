# 原生二十层 RFSoC DFE 布线与仿真

[原设计](https://github.com/jamead/rfsocdfe-hw/tree/1d2a388383ef09bb33cfe1f51446806f710e2d8b)的 KiCad 文件含 20 个铜层、19 层介质，含阻焊总厚约 3.328 mm。这里的“原生”指源设计本来就有 20 层。嘉立创专业版运行的是从该设计转换的 PCB 工程副本，未转入原理图，不能据此确认原理图一致性或板厂可制造性。原设计文件、宿主快照、临时副本和求解器的逐点输出只放在本机。

**后续的 [rf14 局部修复和电气复核](lceda-native-repair.md) 已在独立重开后确认全板 0 飞线、0 条 DRC 违规。** 本文保留上一轮 `rf12` 基线，当时仍有 70 条违规和四条 RF 开路支节。

[早期实验](lceda-20l.md)另有 Smart Home 32 网、两盲一埋和 NOVA AX16 公开曲线复现。那些试验的网络数、孔型及仿真参考值都只属于各自的板。

## 工程基线

转换器锁定 `bpm_dfe.kicad_pcb`、同版工程参数和嘉立创工程模板的 SHA-256。PCB 源文件摘要为 `9b35377a3fe57ae93daa9bceebd7369e0743818275aa13d17aa2d7fd660be98b`。V5 保留 930 个器件、1,341 个有名称的网络、5,356 个过孔。20 层顺序为 1、15 到 32、2。

- 28,443 条直线保留原几何。另将 6 条弧离散为 50 条线，弦高限值 1 µm。两个散热焊盘各由五片接地矩形合并，合并前后按面积与轮廓核对。37 个纯钢网图形不计入电气焊盘。29 个非金属化孔和 6,339 个铜焊盘合计 6,368 个焊盘图元。
- 81 个源区域按物理层拆为 89 个区域。由嘉立创重新铺铜、保存并读回。检查实铺的填充路径、圆弧、热焊盘连接线和内孔。旧版的凸多边形检查无法覆盖这类几何。父轮廓用来约束填充边界，计算回流覆盖时只取实铺铜。
- 原板磁盘有 28,493 条线，宿主逐图元接口返回 28,470 条。其余 23 条均短于 0.1 mil，完整线宽和两端圆帽被同网焊盘或过孔覆盖，最小余量 2.319 mil。布线保留这些记录。孔径以磁盘和导出源为准，另记接口对部分孔径的取整。
- KiCad 10.0.7 重铺后有 24 处未连，嘉立创完整副本有 25 根飞线，按网多一根 VCC_3.3V。U9.B6 过孔盘离 L7 实铺铜约 1.33 mil。部分层的区域间距按该层较大的间距投影。只有 9 处未连的两端对象都能逐一对上，不能将同网计数相等解释成端点全部相同。
- KiCad 的 J9、J13、J14、J15 连接器自定义焊盘存在锚点短接诊断。转换仅保留其多边形外形，另有 5 个零尺寸内层孔环按缺失处理。KiCad 自身的锚点诊断、叠层和规则投影均须在制造前另审。

## 布线与复查

先在重铺完成的完整副本上核对快照与磁盘，再移除 PLL OUT0 正负两线和 U4.XA 的 10 个授权线段。预备板是本轮已有铜保护的起点。增加 9 段时钟和晶振线，另外 103 段用于接通基线飞线。时钟对按 12 mil 中心距生成 45° 引出，线宽 4.2 mil。先检查长度差和异网间距，再合并用本板端点生成的外层补线。按线段、焊盘、过孔、板框、实际分层间距表和通路复查，合并后最低间距余量 0.15 mil。这里的补线脚本只适用于锁定的 RFSoC 版本。

四条 SSMP 的连接在顶层借用同网过孔。保留原有铜使 L18 留下 33.3 至 37.1 mm 开路支节，新增线的 L2 参考也有局部缺口。即使直流已通，仍须重新设计 RF 过渡并验证反射、耦合和回流。这些连接不能据本次结果放行。

普通 PCBWorld 严格请求仍拒绝本板未建模的过孔环和特殊焊盘。这里由 PCBRouteAgent 生成受限线段计划，lceda-connect 调用官方编辑器 API。没有把离线检查板的结果当作宿主连通性。较早的 RF05 样本在配对 KiCad 引擎另存并重开后，122 个区域的 38,562 个内孔和 2,582,161 个缓存顶点未变，但它在两个编辑器中的飞线计数不同。该样本的追加 KiCad 离线 DRC 运行超过 30 分钟后停止，未取得统计。最终副本的全板 DRC 取自嘉立创宿主。

## 复算输入

使用 [开发环境](development.md)和[仿真环境](lceda-20l.md)。在项目根目录运行。以下路径指向已保留在本机的材料，新输出目录不能与既有运行目录重名。

```bash
N=runs/lceda/native
PY=runs/lceda/benchmarks/env/bin/python
"$PY" scripts/prepare_lceda_rfsoc.py "$N/rebuild-v5"
"$PY" scripts/lceda_rfsoc_readback.py "$N/rf07/project/pcb/RFSoC.epcb2" \
    "$N/rf07/evidence/snapshot.json" \
    --drc "$N/board/kicad10/source-drc.json" "$N/rf07/evidence/details.json"
proof="$N/board/v5/cut/stack-proof.json"
"$PY" scripts/lceda_rfsoc_route_plan.py "$N/rf07" "$proof" "$N/rebuild-escape"
"$PY" scripts/lceda_native_short_routes.py "$N/rf07" "$proof" "$N/rebuild-escape" "$N/rebuild-plan"
```

`rf07` 来自对完整工程副本调用 `rebuildAllCopperRegions()`、保存、采集全板及[检查 DRC](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_drc.check.html)。直接转换的 `cut` 目录仅用于核对断线清单，尚无实铺铜，不能用作本轮写入输入。复算预备板摘要为 `0ed2cd8072c3804678b4a71c43a4b2973da409981da4c63e43a110e1b638e8d7`，112 段计划文件摘要为 `e5b621a89f46c803c5dca8fb582603dda8a5cce4eb5f1cbc3cc7bdaffe3eecd0`。

控制器使用隔离配置的 Linux 专业版 4.1.128 和 Python 3.13。详见配套仓的 `docs/m1.md` 与 `integrations/pcbworld-m1/native_board.py`。只在全新副本运行一次 `apply_copy`。检查写入前、写入后和独立重开的会话、规则、逐对象状态、完整导出源、磁盘记录、飞线和 DRC 叶子。回执不明时只读复查，禁止重复派发。大快照使用单次调用内的 gzip、完整性检查及临时文件。写入前在同一调用中核对整份源正文的 SHA-256，避开脚本大小限制。

## 工程副本的布线记录

Linux 嘉立创专业版在 `rf12` 上返回 112 个不同的新增 ID。顶层 58 段，底层 54 段。没有新建过孔、重铺铜或删除既有走线。写入前有 28 根飞线，含受控断开的三条测试网。写后飞线和 54 条连接错误归零，显式保存返回 `true`。

保存前后对比磁盘原始行，53,991 行变为 54,103 行。既有记录中只有 PCB 文档头的 client、version、updateTime 和原文件末行出现字节差异。末行是长 310,344 字节的 POURED 记录，追加 112 个 LINE 时在其末尾补了一个记录分隔符，填充正文逐字节相同。新增 ID 与写入回执一一对应。

独立重开后的渲染器编号从 3 变为 4，会话 ID 不同，项目、PCB 和页签身份一致。保存时、关板后、独立重开后磁盘 SHA-256 都是 `0f8658a2569095d4d84f3c313617cc42666373225f0a0b8a1c0682898e0fffc6`。重开快照 SHA-256 为 `6ca5494b79b27a83817044ed65cf5ccb74d0e0a7a6afb732ba49384371817346`。

| 阶段 | 飞线 | 连接错误 | 孔径 | 间距 | DRC 总数 |
|---|---:|---:|---:|---:|---:|
| 完整转换板 | 25 | 48 | 64 | 6 | 118 |
| 受控断线后 | 28 | 54 | 64 | 6 | 124 |
| 写入后 | 0 | 0 | 64 | 6 | 70 |
| 独立重开 | 0 | 0 | 64 | 6 | 70 |

写后与重开的 DRC 叶子按对象和内容逐条相同，70 条均在布线前存在，并可对上 KiCad 源对象。全部 28,483 段原线、5,356 个过孔和 89 个区域的填充记录保留。89 个区域均有实铺，磁盘、导出源和图元回读在纳米网格上核对了 874 个图形、38,104 个内孔，图形中有 713 条热焊盘连接线。20 层间距表仍全部启用。最终磁盘有 28,595 条线，图元接口返回 28,572 条，差的仍是前述 23 条短线。

以下命令仅从已封存目录复查，不打开编辑器。使用本地已核对版本的两个集成工作树。

```bash
export C="$PWD/runs/lceda/integration-worktrees/lceda-connect/integrations/pcbworld-m1"
export W="$PWD/runs/lceda/integration-worktrees/PCBWorld-LCEDA"
.venv/bin/python -I -B - <<'PY'
from pathlib import Path
import json, os, sys, tempfile
n = Path("runs/lceda/native")
control = Path(os.environ["C"])
sys.path.insert(0, str(control))
import native_board, trial
with tempfile.TemporaryDirectory() as stage:
    pins = json.loads((control / "manifest.json").read_bytes())
    trial.stage_project_collector(Path(os.environ["W"]), Path(stage), pins)
    sys.path.insert(0, stage)
    reviewed = native_board.replay(n / "rf12", n / "plan-b/project/pcb/RFSoC.epcb2",
                                   json.loads((n / "combined/plan.json").read_bytes()))
    if reviewed != json.loads((n / "rf12/evidence/verified.json").read_bytes()):
        raise ValueError("receipt mismatch")
    print(reviewed["reopened"], reviewed["copper"])
PY
```

## 仿真边界

三条信号线按两端 50 Ω 的单端通道计算。对 PLL 的等间距平行段另取奇模截面。使用有限元与有限差分独立求横截面，再分别用分布参数模型和 ngspice 16、32 段梯形网络扫频。阻焊材料参数缺失，取 Dk 3.5、Df 0.02。模型使用 20 °C 光滑铜，未建模器件、封装、弯折和完整差分耦合。

VIN_12V 的输入边界取 10 mΩ 和 1 nH，旧算例假设 R234、R235 共 11 kΩ，U42.7 按开路处理。后续核对发现 R235 的标注与料号冲突，见[负载筛选](lceda-repour.md#端接与去耦)。实际 L2 上存在开窗，均匀参考面近似不能覆盖所有回流效应。另用有限元和边界元独立求新接通的 VCC_PSM_3.3V 底层支路直流电阻。两孔缘作为等势端口，包含焊盘扩展电流，未计入孔壁、连接器、自热及其余层。缺少整机负载波形、同版实测与厂商叠层确认，本次不能判定整板高速及电源指标是否达标。

## 重开后的实算结果

下表第一列数值来自有限元，第二列来自有限差分或对应的 32 段 ngspice 模型。最后一行第二列为边界元解。

| 对象 | 第一种求解 | 第二种求解 | 解释 |
|---|---:|---:|---|
| PLL OUT0+ / OUT0− | 13.6754 ps | 13.6748 ps | 两线各 2.46104 mm，单端模型下同长、同延时 |
| PLL 局部差分阻抗 | 109.689 Ω | 109.644 Ω | 平行段 1.65470 mm，中心距 0.3048 mm |
| U4.XA | 52.410 Ω | 52.392 Ω | 2.82653 mm，三条时钟和晶振线的 L2 全宽投影都被覆盖 |
| VIN_12V 直流端口阻抗 | 27.7464 mΩ | 27.7464 mΩ | 原有走线 9.13724 mm，其中 2.02660 mm 未获完整的 L2 投影覆盖 |
| VIN_12V 带内最大值 | 442.115 mΩ | 442.023 mΩ | 两者均在 30 MHz 上边界，不能据此定位带外峰值 |
| VCC_PSM_3.3V 孔缘间电阻 | 17.7034 mΩ | 17.7098 mΩ | J1.5 至同网过孔，新增 5 段共 12.01743 mm，相差 0.0362% |

信号扫频从 1 MHz 至 5 GHz，每条 101 点。三条线的最大插损差 0.000105 dB，复数 S 参数最大绝对差 0.0001622。VIN_12V 按直流和 10 kHz 至 30 MHz 的 121 个交流点求解，复阻抗全频 NRMSE 为 0.0200%。用 scikit-rf 重读 9 份 S2P，复查频率、无源性和互易性。另将 850 个梯形网络求解点与 ngspice 原始输出逐点核对。数值吻合只支持上述模型和端口。

```bash
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
D="$N/rf12"
"$PY" scripts/lceda_native_sim.py --saved "$D/project/pcb/RFSoC.epcb2" \
    --reopened "$D/evidence/reopened.json" --receipt "$D/evidence/reopened-intent.json" \
    --out "$N/electrical/recheck"
"$PY" scripts/lceda_native_branch_dc.py --saved "$D/project/pcb/RFSoC.epcb2" \
    --reopened "$D/evidence/reopened.json" --plan "$N/combined/plan.json" \
    --out "$N/electrical/recheck-dc.json"
```

复算用 Python 3.12 和 ngspice 42。求解器核对源文件、端口、层叠、实铺参考面与实际走线，报告记录输入输出摘要。`--receipt` 仅绑定回执文件的摘要，会话身份和宿主结果由控制器复核。

## 交付与限制

- PCBRouteAgent 的 `lceda` 分支提交了规划、转换、仿真和测试。PCBWorld-LCEDA `282efbd` 支持复杂铜区，lceda-connect `404f55d` 和 `6e846dd` 校验采集器、写入和保存重开。两者均在 `integration/pcbrouteagent-multinet`。PCBWorld-Engine-LCEDA 沿用 `027eb34`，配对构建的 C++ 摘要前缀为 `a07aa897`。
- 早期副本分别遇到打开超时、CLI 脚本超过 1 MiB、管道返回截断、扩展环境缺少 Web Crypto 摘要接口。出错副本没有继续写入。最终版用本地临时文件读完整响应，写前在宿主核对 UTF-8 正文摘要。摘要函数已用不同块长度和真实板的整份正文对照 Python hashlib。
- 查看 `rf12/evidence/verified.json`、`rf12-replay.json`、`rf12-raw.json`、`rf12-readback.json` 及 `electrical/rf12-final/report.json`。仿真数据包只包含复核摘要、网络参数、数值曲线和逐点求解输入输出。PCB 文件与完整宿主快照独立保留在运行目录。
- 复验时 `core` 运行 330 项，`full` 运行 472 项，各跳过 7 项。`live` 和 `exchange` 均通过。基准环境另跑 36 项大板和有限元专项测试，全部通过。控制器回归 237 项，跳过 16 项。PCBWorld 回归 633 项通过，18 项跳过。打包清单中的 31 个控制器文件已逐项比对。未在 Windows 重新运行本次大板验收。
