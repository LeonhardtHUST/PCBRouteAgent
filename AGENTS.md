# PCBRouteAgent 仓库开发指南

## 开始任务

- 先运行 `git status --short --branch`，确认基线与已有改动。只处理本任务范围的文件。开发环境、命令和故障排查见 [docs/development.md](docs/development.md)。
- 阅读涉及模块的测试。对可独立验证的大任务，可以并行安排只读调查和互不重叠的实现，明确文件归属并由主负责人复验。存在前后依赖时顺序执行。
- 本分支的嘉立创决策及四仓交接见 [doc/lceda/PCBRouteAgent.md](doc/lceda/PCBRouteAgent.md)。该目录记录方案，当前可用接口以代码和开发指南为准。相邻仓库作为依赖使用，跨仓改动单独协调。

## 四仓联调

- 原生差分对、回流孔和电气复核见 [docs/lceda-pair.md](docs/lceda-pair.md)。按[四仓边界](docs/lceda-boundaries.md)同步几何读取器。先在落盘板上复核，分开报告几何、宿主、电磁模型和实测结果。

- 责任分配、接口变更和整合建议见[四仓工程边界](docs/lceda-boundaries.md)。处理参考面或换层时读[参考面修复与回流孔规划](docs/lceda-reference-repair.md)，区分绕行提案、可复用的孔、建议新增的孔和独立重开后实际存在的铜。

- 20 层接口、样板、求解方法与验收边界见 [docs/lceda-20l.md](docs/lceda-20l.md)。四仓共用 [.agents/skills/pcb-layout/SKILL.md](.agents/skills/pcb-layout/SKILL.md)，只在本地保留原书、OCR、板文件和运行工件。
- 可将离线实现交给 `pcb_offline`，将只读证据复核交给 `pcb_evidence`。派发零上下文任务时写明工作树、分支、文件归属、输入、检查和交付方式。由主负责人串行操作已授权的宿主副本，核对回执。
- 核对各仓实际路径和提交。主工作树与集成分支可以不同。写入状态未知时只查询、回读或等待。电气评审分开报告布线代理评分、公开基准复算、独立求解器偏差与样板指标。

## 修改边界

| 任务 | 入口与约束 |
|---|---|
| 规划、快照、执行、反馈 | `route_agent/core`、`snapshot`、`global_planner`、`exec`、`loop` 使用会话和能力接口，避免直接依赖具体引擎 |
| 引擎 | `route_agent/engines` 负责适配。新增驱动遵循 [扩展指南](docs/ADDING_AN_ENGINE_zh.md) 并通过 DriverConformance |
| 嘉立创 | `route_agent/integrations/lceda` 负责请求和离线工作板。PCBWorld-LCEDA 负责转换与增量对账，lceda-connect 独占宿主写入、保存、恢复和最终验收 |
| 开发工具 | `scripts/verify.py` 与 CI 共用检查入口。维护测试分层时同步更新开发指南 |

## 验证与交付

1. 为行为变化添加正例和拒绝用例。用 `python scripts/verify.py core` 做无宿主检查。改动 KiCad、执行链或评分时，配置 PCBWORLD_ROOT 并运行 `full`。更改 LCEDA 工作板流程或 IPC 时，有已验证的构建就再跑 `live`。涉及冻结请求、增量或控制器交接时，配齐相邻仓库并运行 `exchange`。
2. 在临时目录或忽略的 `runs/` 生成工件。离线任务使用副本和无模型模式。保留既有铜，拒绝未经验证的板、引擎或计划。不得用关闭来源检查或放宽断言掩盖失败。
3. 提交前核对 `git status --short`、`git diff --check`，按路径暂存，再检查 `git diff --cached --check` 和暂存内容。排除凭据、真实板、快照、运行日志、引擎二进制与外部仓库。提交示例为 `fix(lceda): 拒绝不完整的工作板结果`。
4. 汇报验证环境、实际通过与跳过项、未完成的外部依赖。分别陈述请求校验、离线布线和宿主验收结果。提交、推送和真实编辑器操作遵从当前任务授权。
