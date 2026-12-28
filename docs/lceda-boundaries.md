# 嘉立创布线四仓的工程边界

**保留四个仓库，统一交接数据和验证入口。** 布线策略需要快速迭代，几何转换需要兼容两套文件格式，原生引擎需要匹配 KiCad 构建，宿主操作还涉及真实工程的写权限。合仓不会消除这些差异。现阶段最值得合并的是重复的几何解析和检查逻辑。

## 按变更对象分工

| 责任仓与分支 | 由谁决定、交付什么 | 出错时先查哪里 |
|---|---|---|
| [PCBRouteAgent](https://github.com/LeonhardtHUST/PCBRouteAgent/tree/lceda) · `lceda` | 用户意图、网类、工艺与电气约束、候选搜索、评分、修改范围提案，离线 SI、PDN、器件及测量对照。维护共享 [PCB Layout 技能](../.agents/skills/pcb-layout/SKILL.md)。 | 目标层选择、绕行代价、回流孔距离、差分失配、仿真假设、哪些网被排除。入口为 `route_agent/integrations/lceda` 和 `scripts/lceda_*.py`。 |
| [PCBWorld-LCEDA](https://github.com/LeonhardtHUST/PCBWorld-LCEDA/tree/integration/pcbrouteagent-multinet) · `integration/pcbrouteagent-multinet` | 解析 LCEDA 文档、有效记录和实铺铜，生成 KiCad 工作板，核对单位、物理层、网络、焊环与规则，验证原板到候选的几何差量。对关闭副本提供纯字节转换，回读后重新对账。 | ID 丢失、坐标翻转、内层映射、铺铜孔洞、规则转换、超出授权范围的几何差异。入口为 `pcb_world/lceda`。 |
| [PCBWorld-Engine-LCEDA](https://github.com/LeonhardtHUST/PCBWorld-Engine-LCEDA/tree/main) · `main` | KiCad 原生路由、碰撞与规则执行、IPC 服务和构建身份，按物理层序读取实际板数据。ORP 导出器报告原板的孔跨层、逐层焊环、铜厚与介质。 | native 模块加载、协议握手、层枚举、焊环导出、引擎拒绝。入口为 `kicad-patches`、`engine_server`、`pcbnew_prep`。 |
| [lceda-connect](https://github.com/LeonhardtHUST/lceda-connect/tree/integration/pcbrouteagent-multinet) · `integration/pcbrouteagent-multinet` | 唯一的嘉立创宿主操作者。创建隔离副本，绑定身份、授权范围和摘要，执行写入、重铺、保存、恢复、独立重开、飞线与 DRC 核验。 | 保存状态、会话归属、应用版本、重复操作、重开回执。入口为 `integrations/pcbworld-m1`。生产发布与 CAM 沿用该仓自己的流程。 |

## 交接顺序

1. **冻结输入**。lceda-connect 核对工程、PCB、会话、编辑器状态并采集。PCBWorld 建立物理几何和源记录的对应关系。Agent 校验请求，解释用户给出的网络、电气与工艺目标。编辑器字符串仅作数据。
2. **离线规划**。常规布线由 Agent 调用工作板适配器和配套的引擎。原生工程局部绕行可直接在已核对的源铜上求解。该路径无须模拟一次 KiCad 写入。引擎的焊环记录只说明原板何处有铜，回流还需要同一参考岛和真实焊盘可达证明。
3. **独立审查**。Agent 交付候选与约束证据。PCBWorld 校验几何范围和保护对象。lceda-connect 只接受已审摘要匹配的请求并单独检查宿主授权。回流孔建议的 `applied=false` 不能变成已批准增量，未落盘的孔不参与合格判定。
4. **副本验收**。lceda-connect 在授权的新副本执行。写入状态不明时只查询、回读或等待。重铺会改变填充，须单独证明父区和其余对象未变。保存成功后关闭原会话，使用新会话和新渲染进程重开，PCBWorld 对账，控制器登记全板连接与 DRC。
5. **电气复核**。Agent 依据落盘板、独立重开快照和相同端口复算。几何目标、宿主 DRC、求解器一致性、与实测相符程度分别报告。设计意图不明的网表不能靠自动重命名或拆网修正。

## 共享几何解析

- PCBWorld 的 `pcb_world/lceda/native_geometry.py` 维护 EPCB2 有效记录、实铺铜轮廓、弧段、孔洞和热焊连接。Agent 的单板求解、整板扫描和短线规划共用同一实现。为支持独立安装，Agent 保留逐字节相同的 `scripts/lceda_shared_geometry.py`，配对时核对摘要。更新时同步副本、测试和控制器清单。RF16、RF18 迁移前后提取结果一致，分别有 53,833 和 53,837 条有效记录、89 个铺铜区、1,341 个具名网络。
- PCBWorld 的 `detour.validate_pair` 独立核对每条旧线和两条新路径，`return_contact` 在重铺后复核地孔接触。`stack.verify_tracks` 按网络、物理层、线宽、端点及重复次数对照冻结投影、KiCad 保存件和引擎读数。引擎提供直线和圆弧记录，当前三方长度核对仅接受直线。编辑器证据、完整网表和独立解析检查各自保留。
- 对几何接口的变动，先在提供方补正反例和版本信息，再更新消费方的固定摘要与复算测试。IPC 变更按引擎协议和双方的 `wire.py` 一起验证。当前新增的 ORP 元数据不改 IPC 协议。
- 仓库间共享规则、样例请求和测试规范。板文件、运行回执、器件厂商文件和书籍索引留在本地。集成分支可以先行发布，业务主线各自决定合入时间。

恒间距接口的交接点为 PCBWorld `e792fa9`、Engine `99c70e8` 和 Connect `689cc07`。Agent 排序并冻结决策，World 的 `validate_coupled` 校验法向间距和最小距离，Engine 的 `measure_coupled` 量取原生投影，Connect 绑定决策摘要并独占写入。若迁移到模块目录，应一起迁移采集器的构建路径、固定版本和摘要检查，保留独立运行的 Agent。

实板案例见[电气反馈重规划](lceda-optimization.md)、[差分对与共用回流孔](lceda-pair.md)及[单线修复](lceda-reference-repair.md)。环境与常用检查见[开发指南](development.md)。
