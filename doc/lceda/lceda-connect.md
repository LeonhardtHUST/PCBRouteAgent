# lceda-connect 开发需求 · 接入 PCBRouteAgent 求解器

## 二十层联合验证

集成分支 `integration/pcbrouteagent-multinet` 已提交至 `1c3e52a`。控制器接收 `--electrical-intent` 与 `--fabrication-profile jlc-hdi-1`，校验多网回执及一阶盲埋孔。首次样板孔线间距未达 6 mil，现从源规则设置 0.18 mm。仿真侧严格比较所有端口、频率与参考阻抗。主工作树独立的 CAM 变更保持原状。详见[验收数据与复算步骤](../../docs/lceda-20l.md)。下文保留各阶段记录。

## 原生复杂项目回执

本地 `integration/pcbrouteagent-multinet` 分支已有双内层、多网及原生复杂项目支持，原开发工作树仍独立维护。官方导入生成的 EPRJ3 工程说明文件纳入冻结清单，历史公制孔及多网新增的默认公制通孔按严格原盘、冻结计划、源 getter 和具体规则证明尺寸。圆形和长圆焊盘使用真实铜轮廓判断接触。具名公制孔、精确半格坐标和原始 Import Changes 诊断已依据四层和 32 网真实宿主证据增加严格复核。最终本地集成提交 `531da1d`，双层至 32 网、四层四网及十二层 32 网正式宿主验收通过。十二层任务自动落盘、两次独立重开、401 个既有铜保护及全板连通复核均通过，原有一项 Import Changes 保留。连接及源规则精确审计绑定离线报告与独立回放。增量见[复杂工程控制器补丁](patches/lceda-connect-complex.patch)与[规模化记录](../../docs/lceda-scale-acceptance.md)。

## 多网控制器交接

请在前一轮双内层补丁基础上审核[多网控制器补丁](patches/lceda-connect-multinet.patch)。CLI 和 MCP 支持有序 `netRoutes`，预览、确认、Agent 请求、逐网许可、增量及回执相互绑定。控制器要求一次写入、完整原铜与新增图元回读、全板飞线与 DRC 验收、独立重开和可复算回执。仅在现有严格诊断条件满足时允许诊断刷新。双层多网也执行严格的坐标序列化证明及磁盘核对。2、4、6、8、10、12 层真实三网副本全部通过写入、自动落盘、独立重开及全板零飞线、零 DRC。实机和失败归档见[多网验收记录](../../docs/lceda-multinet-acceptance.md)。

## 双内层授权与 Agent 诊断重载补丁

本轮已在隔离副本完成四层、六层、八层、十层、十二层具名盲埋孔 Agent 宿主验收。双内层参数冻结、源板与快照复核、零长飞线诊断刷新、最终重开与 DRC 均已接通。标准 TS CLI 和 MCP 也提供有序双内层及三孔参数，发行清单补齐相关 Python 模块。请审核并应用[控制器补丁](patches/lceda-connect.patch)，实测与回执见[新一轮多层报告](../../docs/lceda-via-chain-acceptance.md)。原始毫米默认值与盲孔 getter 的精度差异仍按既有严格规则处理，本轮验收样板明确采用 24/12 mil 尺寸。

## 四层和六层实测后的待办

在本地 `91d84b7` 已有 Agent 预检、单网写入、保存、重开、单内层授权和命名盲孔接口。以下为 Linux 4.1.128 的新增联调需求，可按[多层联调记录](../../docs/lceda-multilayer-acceptance.md)定位样本。旧方案留作历史背景。

1. **显式授权两个内层。** 四层和六层开板后，`AUTO_ROUTER.layers` 从磁盘的 `[1,2,12,15,16]` 或 `[1,2,12,15,18]` 恢复为 `[1,2,12]`。控制器在 `agent-baseline` 拒绝，未写入。请与 PCBWorld-LCEDA 协调可选的有序双内层和三条具名规则参数，保持原自动布线设置，绑定预览、确认、求解、结果和回放。要求两层均为可写信号层，实际出线且按顺序连接。与单层、单规则及叠孔模式互斥。保留源与快照严格对账。
2. **让 Agent 的诊断重载可回放。** `project_route.evaluate` 已调用 `agent_serialized`，但失败后 `verify_before_reload` 使用未归一化的五位坐标与四位磁盘值比较，`replay` 也拒绝 Agent 的 `refreshed` 记录。建议在写后和回放时共用逐图元的序列化校验，保留原始飞线端点与新增图元 ID 对应关系。仅允许已自动落盘、全板只剩新增孔处精确零长断点的任务做只读诊断。绑定刷新和独立重开的会话、渲染器、磁盘哈希和图元。两次都要求零飞线、零 DRC，禁止补写和补存。
3. **核实具名孔尺寸。** 默认毫米模板下，计划孔径为 24.01579/12.0078 mil，序列化为 24.0158/12.0078，盲孔 getter 返回 24/12。当前通孔的度量单位特例不覆盖盲孔。请明确尺寸转换的证据要求，不能一律扩大误差。24/12 mil 精确尺寸另有独立对照。
4. **隔离启动。** `project_route.py` 在添加可信脚本目录前导入了 `agent_zones`，直接 `python -I -B .../project_route.py` 会失败。建议调整导入顺序并覆盖隔离模式的预览及恢复测试。

## 初始调研

**目标**　在 `routing project` 和 MCP 工具 `eda_route_project` 中新增 `engine=pcbrouteagent`，保留 native 与 fastroute 的既有行为。控制器负责工程副本、用户确认、实际写入、验收和恢复。首轮只开放双层单网、直线和普通通孔。

调研基线为 PCBRouteAgent `origin/multi-engine@e632d8a`、lceda-connect `925f319`、PCBWorld-LCEDA `66a79f2`、PCBWorld-Engine-LCEDA `93c65b3`。调研包含本地未提交内容，提交号仅作定位。以下为开发建议，尚未完成四仓联调。文中源码路径相对于本仓库。

## 现状与改动点

现有流程见 `docs/m1.md`。下表中 Python 文件位于 `integrations/pcbworld-m1/`。

| 优先级 | 位置 | 开发需求 |
|---|---|---|
| P0 | `src/commands/projectRoute.ts`、`project_route.py` | 扩展 TS 枚举、Python 参数、预检、确认、运行分派和恢复白名单。检查所有 native/外部二分逻辑，避免新选项落入原生分支 |
| P0 | 建议新增 `agent_solver.py` | 用独立进程启动配置好的 Agent，分别配置解释器与入口。冻结目标板、宿主快照和请求，限制运行时间并隔离每次输出。异常、过期结果或不完整输出均停止 |
| P0 | `user_verify.py`、`project_route.py` | 验证身份与目标、独立复核增量，复用 `verify_plan`、写前漂移检查、`client.write`、`validate_ack`、`check_write_ids`、回读和重开验收 |
| P0 | 建议新增 `agent_evidence.py` | 为 Agent 增加独立离线恢复路径，复核冻结输入、前后板、计划和宿主回执。恢复时禁止重新求解、补写或补保存 |
| P1 | CLI/MCP 说明和测试 | 补充本机配置、版本兼容、预检与确认示例、恢复样例。多层、盲埋孔、叠孔和远程模型另行开放 |

## 需要特别处理的边界

- `user_solver.py:decode` 绑定 FastRoute 0.1.14 和 SES、求解报告。现有 `project_route.py` 恢复时会按这些材料重算计划。应按引擎分派验证器，保留原分支的检查。
- 确认摘要绑定引擎、板 UUID、目标网络、任务配置、源文件及求解器身份。写前核实副本、原工程和编辑器状态。如求解耗时导致会话过期，废弃该计划。
- 控制器与 Agent 可使用不同 Python 环境。现有采集器有固定版本，新增复核模块需明确打包来源和版本，避免直接依赖开发机相邻目录。首轮可先在同一操作系统联调。
- 写入结果未知时保留证据，按现有状态机隔离或标记未验证。独立重开确认目标飞线消失、非目标飞线保持、保护铜未变、计划与实物相符、DRC 完整且无新增违规。单列已有网表错误。

## 验收用例

1. 用假求解器覆盖 CLI 和 MCP 的预检、确认和恢复。预检不能写入，确认一次最多派发一次。既有两种求解方式回归通过。
2. 拒绝错板、旧任务、缺失目标网、额外网络、锁定层、重叠铜、超限、证据篡改、超时和源文件变化，检查实际写入次数为零。
3. 模拟写后断连和提前落盘，验证恢复只读。真实双层样板保留原件摘要、写前后快照、独立重开和 DRC 差异报告。历史 FastRoute 样板记录只能作对照。

## 跨仓接口提案 v1

首轮使用双层板、单个有飞线的网络、直线和普通通孔。由 lceda-connect 在私有任务目录冻结输入，调用独立的 PCBRouteAgent 进程。Agent 在自己的 Python 环境中调用 PCBWorld-LCEDA 完成转换和增量提取，通过 PCBWorld 调用独立 PNS 引擎。只有 lceda-connect 操作嘉立创工程副本。

| 交接 | 约定 |
|---|---|
| 控制器 → Agent | `request.json` 包含 `schemaVersion=1`、`runId`、`boardUuid`、`nets`、`sourceDigest`、`sourcePath`、`snapshotPath`。后两者指向任务目录内的目标 .epcb2 和宿主基线 JSON |
| Agent → PCBWorld-LCEDA | 传入上述身份、目标网络、输入文件与独立输出目录。转换时保留已有铜，输出工作板、规则文件、几何映射和对账报告 |
| Agent → 控制器 | `result.json` 回显版本、任务、板、网络和基线摘要。成功返回 `status=planned`、`plan` 和证据清单，失败返回 `status=rejected` 和原因，禁止附带可执行计划 |
| 控制器 → 嘉立创 | 重验身份、基线和计划后仅写副本。仅宿主完成保存、独立重开及验收后可报告 `verified` |

建议 `sourceDigest` 使用冻结的 .epcb2 原始字节的 SHA-256，宿主快照摘要、规则文件摘要、求解配置、构建身份和输出摘要另存证据清单。写前另查工程和编辑器状态漂移。任务路径相对任务目录解析，跨平台调用需先约定目录映射。

沿用现有双层板计划格式。以下仅示意字段，坐标与尺寸单位为 mil，图层使用嘉立创物理层 ID。证据字段放在 `plan` 外。

```json
{
  "unit": "mil",
  "lines": [
    {"net": "SDA", "layer": 1, "x1": 100, "y1": 100, "x2": 200, "y2": 100, "width": 6}
  ],
  "vias": [
    {"net": "SDA", "x": 200, "y": 100, "diameter": 24, "drill": 12, "layers": [1, 2]}
  ]
}
```

线和孔各最多 1024 个，图元网络集合须恰好等于请求集合。示例不代表已布通的板。建议三仓共用一份成功样本和一组拒绝样本，联调前锁定协议版本。
