# 三仓布线联调与多网回溯

2027-01-01。先冻结物理网络和约束，再生成候选。schematic-harness 提供逻辑原件，lceda-connect 负责实体映射、冻结输入、工作板和宿主核验，PCBRouteAgent 负责搜索候选和离线复算。职责和接口见[三仓分工](lceda-boundaries.md)。

## 后网受阻时如何换路

[多网规划器](../route_agent/integrations/lceda/multi.py)始终按请求中的 `nets` 和 `netRoutes` 顺序工作。每个阶段从独立重开的上一份工作板开始，只添加当前网络的铜。先尝试原有走法。如果后面的普通网络耗尽搜索，就回到上一个可改选的普通网络，从它之前的工作板重新出发。程序同时恢复差分配对信息，排除这个前缀下已经试过的整网增量。线段反向和列表重排算同一个候选，层、宽度、孔跨和图元重复次数都参与比较。

整次作业最多回退四次。每次普通网络搜索仍限制为 128 个步骤、256 次尝试。指定孔链按原规则重放。前网有多个焊盘时，重试仍可能走到相同的局部前缀，因此不能保证找到所有可行解。输入身份、板层、规则、读回和已有铜的检查保持有效。所有分支都失败时不发布部分增量。

`python scripts/verify.py exchange` 会从 World 的 v1 样本临时生成[两网交叉反例](../route_agent/tests/lceda_crossing.py)。底层既有 GND 线挡住短网 SCL 的过孔位置。禁止回溯时，SDA 在顶层横贯板面，SCL 失败。启用回溯后，SDA 中段改走底层，SCL 在顶层直连，原有两段线和一个孔保留。紧凑双层格式只有统一尺寸，新增线宽、孔径和外径按整数纳米与冻结值核对。带模板的工程继续使用 World 的分层上下限。

## 复验三仓全加器

[候选核对](../route_agent/integrations/lceda/candidate_evidence.py)接收可信控制器请求、Connect 的 `agent_evidence.validate` 和外部预审的七份原始文件 SHA-256。五项输入为 request、source、snapshot、config、host，另两项是 result 与 delta。复验前后检查这些文件及派生报告，保留保护铜计数、引擎绑定状态和逐网连通证据。控制器仅记录路径时，`enginePinned=false`。仅有候选不能授予写入权限。

[全加器复验脚本](../scripts/verify-adder-candidate.py)复用 Connect 对 `reviewed-adder-snapshot/1` 的固定摘要和逐盘核对，重新提取历史工作板增量。加上 `--reroute` 后，脚本另建临时目录，从冻结输入完整求解，再独立重建基线，逐项比较线孔计划。需要按[开发指南](development.md)配对的本地引擎、Node、可信 Connect 源码及私有归档。`LIB` 指向系统库查询归档，`HOST` 指向含受审 `review.json` 和 `linux/` 的目录。不要用新采集文件覆盖旧记录。

```bash
H="$(realpath ../schematic-harness)"
python -IB "$LCEDA_CONNECT_ROOT/scripts/verify-design-exchange.py" --harness "$H" --require-pages
python -IB scripts/verify-adder-candidate.py --harness "$H" --library "$LIB" --host "$HOST" --reroute
```

跨语言检查需要 jsonschema。仅有公开仓库时可运行第一条和 `exchange`。第二条的 `matchedNewPlan=true` 表示新方案与已审样本完全相同。其他可行方案需要单独审查。该脚本不执行宿主命令，也没有定义通用实体交换格式。Connect 的 `design-exchange/1.0` 仍保留三个空物理阶段。D1 至 D3 的 2.0 方案仍是提案。

## 本轮证据

- schematic-harness 的 `916ee9f` 较原 R12 基线 `dc4c628` 前进六次提交，`examples/design-exchange` 未变。保留原始组合。新基线上的两项补丁在独立分支 `96b9972` 复验。单页、带证明与跨页逻辑包通过 Connect 校验。单页和跨页原件分别通过同版摘要检查，互换摘要遭拒。逻辑包核对不代表重跑 Lean 或 Windows 桌面。交接中的 capture32 两个预览字段保留既有缓存来源。
- Connect 的 `1a07ec8` 与本地 `a054153` 在相关路由入口一致。逐孔核对另用 `0890246`。Agent 从 `49a93ae` 接入后续的 `d600fa6`、`86ba0d9` 和 `7285360`。前两项修复 GPU 候选的纳米精度和 PNS 启动后线宽，后一项更新 K11/K12 [知识包](knowledge-ingestion.md)。R12 原始 Agent 补丁列表为空。
- 本轮最终配对为 Agent `d9c44bf`、Connect `2e4f668`、harness `96b9972`。跨语言交换、求解器契约、原生交叉算例、全加器历史重算和从头求解均通过。后两仓使用独立工作树，不代表补丁已进入主线。
- 本轮在 Linux 上使用 Engine 1.9、IPC 2、原生构建 `a07aa897`。下表列出 KiCad 工作板的结果。飞线只统计目标网。DRC 列保留工作板全部记录。

| 冻结请求 | 保留线 / 孔 | 新增线 / 孔 | 飞线 | DRC |
|---|---:|---:|---:|---:|
| 双层交叉反例 | 2 / 1 | 4 / 2 | 2 → 0 | 6 → 4 |
| 全加器 12 网 | 0 / 0 | 101 / 10 | 25 → 0 | 25 → 0 |
| 全加器衍生副本 11 网，配对逐孔补丁 | 3 / 2 | 97 / 8 | 24 → 0 | 24 → 0 |
| Smart Home 衍生副本 20 层 32 网 | 378 / 24 | 45 / 8 | 32 → 0 | 113 → 32 |

11 网副本在未含逐孔补丁的组合上报 `unproven historical via geometry`。保留拒绝结果，不修改原始快照。32 网板的 32 条记录中，26 条来自保守线距，按源规则仍有 6 条记录，源规则错误数为 0。

全加器的历史宿主记录另有 42 盘、17 个网络，其中 5 个是单脚网。历史宿主 DRC 从 37 降至 0，独立重开通过。此次只重放回执。库修订未确认，18 个引脚方向冲突仍保留在该版证据中。物理投影不支持部分封装图元，且缺孔壁镀厚。物理与生产验收仍待完成。

## 11 网副本的独立交叉检查

Connect 同事用 `0890246` 与 Agent `86ba0d9` 在两份 Linux 副本上完成写入和独立重开。随后本仓在 Connect `2e4f668` 工作树调用 `project_route.replay`，两份重放摘要均与各自的 `verified.json` 一致。再次从冻结输入求解，得到的计划与两份归档的 `agent/delta.json` 中的 `plan` 逐项相等。控制器记录了 B 网三段线和两个孔，宿主飞线从 24 降到 0，宿主 DRC 从 35 降到 0。两次均由编辑器自动落盘，`explicitSave=false`。该次交叉检查未发起新的宿主写入。矩形板框检查在较新的 Connect 工作树上离线复验，不追溯为原实机版本的能力。
