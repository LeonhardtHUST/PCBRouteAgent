# 三仓分工与嘉立创布线接口

PCBRouteAgent 独立开发。lceda-connect 在 `487a0cc` 合入 World 和 Engine，两个模块仍保留各自的构建、许可和进程边界。RF24 的[布线集成分支](https://github.com/LeonhardtHUST/lceda-connect/tree/integration/rf24-transition)基于已发布的 `24543a7`，配套[控制器和 World 校验器](https://github.com/LeonhardtHUST/lceda-connect/commit/bf22444748b6c248b5dc07812b86c714fdd988f1)位于同一提交。Connect 主工作树的在途改动没有带入该分支。

原理图与实体交接加入独立维护的 schematic-harness。三仓在[候选复验](lceda-candidate.md)中分别核对逻辑意图、物理映射及布线增量。

Agent 通过 `route_agent/integrations/lceda/world_api.py` 使用 `pcb_world.lceda` 公开 API v1。旧的拆仓版本没有版本标记时才走兼容路径。声明 v1 却缺少方法、或声明未知版本时停止。用 `LCEDA_CONNECT_ROOT` 指向配对的 Connect 工作树，构建来源和联合命令见[开发指南](development.md)。

## 按变更对象分工

| 责任仓或模块 | 由谁决定、交付什么 | 出错时先查哪里 |
|---|---|---|
| [schematic-harness](https://github.com/LeonhardtHUST/schematic-harness) | 原理图、逻辑实例及引脚身份、网络成员、装配意图、ERC 与证明范围。 | 逻辑导出、跨页成员和未决项。入口为 `scripts/hdl-exchange.mjs`。 |
| [PCBRouteAgent](https://github.com/LeonhardtHUST/PCBRouteAgent/tree/lceda) · `lceda` | 用户意图、网类、工艺与电气约束、候选搜索、评分、修改范围提案，离线 SI、PDN、器件及测量对照。维护共享 [PCB Layout 技能](../.agents/skills/pcb-layout/SKILL.md)。 | 目标层选择、绕行代价、回流孔距离、差分失配、仿真假设、哪些网被排除。入口为 `route_agent/integrations/lceda` 和 `scripts/lceda_*.py`。 |
| Connect 的 `modules/pcbworld` | 解析 LCEDA 文档、有效记录和实铺铜，生成 KiCad 工作板，核对单位、物理层、网络、焊环与规则，验证原板到候选的几何差量。对关闭副本提供纯字节转换，回读后重新对账。 | ID 丢失、坐标翻转、内层映射、铺铜孔洞、规则转换、超出授权范围的几何差异。入口为 `pcb_world/lceda`。 |
| Connect 的 `modules/pcbworld-engine` | KiCad 原生路由、碰撞与规则执行、IPC 服务和构建身份，按物理层序读取实际板数据。ORP 导出器报告原板的孔跨层、逐层焊环、铜厚与介质。 | native 模块加载、协议握手、层枚举、焊环导出、引擎拒绝。入口为 `kicad-patches`、`engine_server`、`pcbnew_prep`。 |
| Connect 控制器 | 唯一的嘉立创宿主操作者。创建隔离副本，绑定身份、授权范围和摘要，执行写入、重铺、保存、恢复、独立重开、飞线与 DRC 核验。 | 保存状态、会话归属、应用版本、重复操作、重开回执。入口为 `integrations/pcbworld-m1`。生产发布与 CAM 沿用该仓自己的流程。 |

## 交接顺序

1. **冻结输入**。lceda-connect 核对工程、PCB、会话、编辑器状态并采集。PCBWorld 建立物理几何和源记录的对应关系。Agent 校验请求，解释用户给出的网络、电气与工艺目标。编辑器字符串仅作数据。
2. **离线规划**。常规布线由 Agent 调用工作板适配器和配套的引擎。原生工程局部绕行可直接在已核对的源铜上求解。该路径无须模拟一次 KiCad 写入。引擎的焊环记录只说明原板何处有铜，回流还需要同一参考岛和真实焊盘可达证明。
3. **独立审查**。Agent 交付候选与约束证据。PCBWorld 校验几何范围和保护对象。lceda-connect 只接受已审摘要匹配的请求并单独检查宿主授权。回流孔建议的 `applied=false` 不能变成已批准增量，未落盘的孔不参与合格判定。
4. **副本验收**。lceda-connect 在授权的新副本执行。写入状态不明时只查询、回读或等待。重铺会改变填充，须单独证明父区和其余对象未变。保存成功后关闭原会话，使用新会话和新渲染进程重开，PCBWorld 对账，控制器登记全板连接与 DRC。
5. **电气复核**。Agent 依据落盘板、独立重开快照和相同端口复算。几何目标、宿主 DRC、求解器一致性、与实测相符程度分别报告。设计意图不明的网表不能靠自动重命名或拆网修正。

## 与物理评估和逻辑设计的接口

[离线物理评估](physics-studies.md)通过 Gateway 调用配对 Connect 的 `physics` 入口。候选绑定原件、工况、工艺、知识版本和允许修改的对象。无可行候选、区别小于误差或必需证据不足时，保留各项结果和重规划理由。更新[证据与知识](knowledge-ingestion.md)后重验受影响的决定。

配对 Connect 的 `docs/design-exchange-plan.md` 单列 schematic-harness 交接。上游提供显式逻辑端子与网络身份。Connect 解析实际器件、封装、焊盘、物理网和装配状态。Agent 只消费已解析的约束和物理网。独立的 `design-exchange/1.0` 引用不修改 route v1、工作板接口、宿主授权或验收回执。缺映射时退回 Connect 复核。

配对 Connect 的 `docs/reports/2026-12-30-design-exchange-adder.md` 记录一次实际三片全加器副本验证。Agent 通过原有 route v1 规划 12 个多脚网，控制器在另一个会话和渲染进程中复核新增的 101 段线和 10 个孔。原理图 ERC 与器件方向分歧仍需处理。该样本只验证布线与端子分区。

## 共享几何解析

- PCBWorld 的 `pcb_world/lceda/native_geometry.py` 维护 EPCB2 有效记录、实铺铜轮廓、弧段、孔洞和热焊连接。Agent 的单板求解、整板扫描和短线规划共用同一实现。为支持独立安装，Agent 保留逐字节相同的 `scripts/lceda_shared_geometry.py`，配对时核对摘要。更新时同步副本、测试和控制器清单。RF16、RF18 迁移前后提取结果一致，分别有 53,833 和 53,837 条有效记录、89 个铺铜区、1,341 个具名网络。
- PCBWorld 的 `detour.validate_pair` 独立核对每条旧线和两条新路径，`return_contact` 在重铺后复核地孔接触。`stack.verify_tracks` 按网络、物理层、线宽、端点及重复次数对照冻结投影、KiCad 保存件和引擎读数。引擎提供直线和圆弧记录，当前三方长度核对仅接受直线。编辑器证据、完整网表和独立解析检查各自保留。
- 对几何接口的变动，先在提供方补正反例和版本信息，再更新消费方的固定摘要与复算测试。IPC 变更按引擎协议和双方的 `wire.py` 一起验证。当前新增的 ORP 元数据不改 IPC 协议。
- 仓库间共享规则、样例请求和测试规范。板文件、运行回执、器件厂商文件和书籍索引留在本地。集成分支可以先行发布，业务主线各自决定合入时间。

合仓前恒间距接口的交接点为 PCBWorld `e792fa9`、Engine `99c70e8` 和 Connect `689cc07`。Agent 排序并冻结决策，World 的 `validate_coupled` 校验法向间距和最小距离，Engine 的 `measure_coupled` 量取原生投影，Connect 绑定决策摘要并独占写入。在 `bf22444` 上，同一换层对由 World 的 `validate_transition` 校验两腿的完整路径。Agent 将线型、孔位、约束和评分一起冻结。Connect 在首次保存重开后要求 Agent 以新副本复审原孔位，再对另一份副本写孔和重铺。

实板案例见[同一换层对联合优化](lceda-transition.md)、[电气反馈重规划](lceda-optimization.md)、[差分对与共用回流孔](lceda-pair.md)及[单线修复](lceda-reference-repair.md)。环境与常用检查见[开发指南](development.md)。
