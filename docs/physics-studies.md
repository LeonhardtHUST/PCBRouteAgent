# 离线物理评估与独立回读

[study.py](../route_agent/integrations/lceda/study.py) 独立接收 Connect PhysicsRequest v1。原有布线请求、World 接口和宿主写入流程保持不变。Agent 只能在已授权的离线目录中委托 Connect 计算。它不会打开编辑器、保存工程、安装工具、执行请求提供的脚本或控制上电。

## 复验

从 Agent 仓库根目录运行。前两项只需要 Agent 开发环境，使用 [Connect 契约快照和合成试片](../route_agent/tests/fixtures/lceda/physics)。第三项使用相邻的 Connect 仓库、已构建的 CLI 和 MCP，运行前按 Connect 的物理模块说明准备环境。

```sh
python -m unittest route_agent.tests.test_lceda_study_contract route_agent.tests.test_lceda_evidence_gate route_agent.tests.test_lceda_study_cli
python scripts/verify.py core
python ../lceda-connect/scripts/verify-pcbphysics.py --agent .
```

Connect 维护 `integrations/pcbphysics/contracts/{request,observation,artifacts}-v1.json`。默认读取相邻仓库，也可由可信调用方传入安装包内的 `contracts` 目录。Agent 按排序后的 JSON 摘要核对两个公开契约。快照仅供离线测试，升级时从提供方重新生成并复验跨仓调用。混合板样例由 Connect 的 `mixed-si.json` 和 `mixed-heat.json` 合并相同字段得到。两项评估共享同一份铜、工艺和生产交换证据。

预检按任务、保真度和解析出的后端验明求解器。例如自动选择 L3 信号分析对应 openEMS，Palace 的端口分析需显式指定。组合不匹配时不调度计算。同一批内，不同的 `specDigest` 不得复用任务或尝试编号。相同请求由本批缓存返回。外部后端按任务核对粗细两套结果及必要的中间数据，文件不得缺失、为空或重复。Connect 从原文件验证摘要，Agent 核对收到的清单。超预算导致本次评估不可用。缺失必需的绝缘证据时，每个候选都进入人工队列。数值比较直接使用观测和误差的十进制值，区间在边界相接时不能据此优选。

## 用命令行比较两份试片

激活已安装 Agent 的 Python 环境。`routeagent-lceda study` 从启动环境的 `LCEDA_CONNECT_ROOT` 或相邻的 `lceda-connect` 读取 `dist/cli.mjs` 和公开契约。若后端需要运行时配置，先将 `LCEDA_PHYSICS_CONFIG` 设为配置文件的绝对路径。使用 npm 包时，`LCEDA_CONNECT_ROOT` 指向包根，样例从单独的 Connect 源码仓库读取。

以下命令从相邻仓库复制试片几何。原板中段宽 1.2 mm，第二份改为 0.2 mm，电流均为 4 A。两份都按 303.15 K 的峰温上限和 30 mV 的压降上限检查。

```sh
sample=../lceda-connect/modules/pcbphysics/fixtures/analytic.json
work=$(mktemp -d)
python - "$sample" "$work" <<'PY'
import json, sys
from copy import deepcopy
from pathlib import Path

source, work = map(Path, sys.argv[1:])
request = json.loads(source.read_bytes())
base = request["ir"]
narrow = deepcopy(base)
next(t for t in narrow["tracks"] if t["id"] == "mid")["widthNm"] = 200000
boards = {"baseline": {"ir": base}, "narrow": {"ir": narrow}}
(work / "boards.json").write_text(json.dumps(boards))
drop = [r for r in request["requirements"] if r["quantity"] == "voltageDrop"]
(work / "drop.json").write_text(json.dumps(request | {"requirements": drop}))
PY

routeagent-lceda study "$sample" --out "$work/compare" --max-calls 2 \
  --candidates "$work/boards.json" --mutable-track mid \
  --require-domain power --require-domain thermal
routeagent-lceda study "$work/drop.json" --out "$work/drop" \
  --require-domain power --require-domain thermal
```

在 `analytic` 一维模型下，`baseline` 的峰温约为 301.27 K，压降约为 13.10 mV。`narrow` 的压降约为 29.49 mV，峰温约为 313.95 K，热检查失败。第一条命令选中 `baseline`。第二条命令只提供了压降硬限。压降检查通过，但 `missingDomains` 含 `thermal`，结果为 `HOLD`，不会选出方案。

命令接收一份未带 `study` 的 PhysicsRequest v1，默认任务名为 `study`。多个任务共用一个模板文件时，顶层只含整数 `schemaVersion` 和对象 `studies`。版本必须为 1，`studies` 按任务名保存每份完整请求。省略 `--candidates` 就只评估原始几何。`--mutable-track` 和 `--require-domain` 可重复指定。命令只调用 Connect 的 `physics prepare`、`physics run`、`physics result`。

输入和控制器回复均为严格 JSON 对象，每份上限 4 MiB。候选数与任务数的乘积最多 64。按候选数重复计算模板文件大小，再加上按任务数重复计算的候选文件大小，总计不得超过 16 MiB。`--max-calls` 默认 1，范围 1 到 64。单次计算仍受模板的时间、内存、磁盘和线程预算约束。

`--out` 必须指向新目录。目录内保留按 `specDigest` 命名的请求、`jobs/` 和 `decision.json`。标准输出中的 `record` 给出决策文件路径。写出决策时退出码为 0，请读取 `decision` 区分 `PASS`、`FAIL` 和 `HOLD`。输入或安装检查失败返回 `rejected` 和退出码 1。状态未知时保留原目录，按记录里的 `jobId` 在 Connect 查询，勿重跑。

## 区分工况变化和几何变化

改动电容的等效串联电阻（ESR）会改变电路模型。候选文件无权改动这个参数。以下两份独立请求只在 ESR 上有差异，沿用上例的临时目录，并要求 Connect 能调用 ngspice。

```sh
for name in ripple ripple-excess; do
  routeagent-lceda study "../lceda-connect/modules/pcbphysics/fixtures/$name.json" \
    --out "$work/$name" --require-domain power_ripple
done
```

在 ngspice 42 的合成试片仿真中，ESR 为 20 mΩ 时纹波约为 4.63 mV 峰峰值，ESR 为 100 mΩ 时约为 21.67 mV 峰峰值。后者超过 10 mV 上限，判为 `FAIL`。两次仿真的负载阶跃下冲均未超过 300 mV，记录中仍保留这项通过的判据。

## 从已确认的项目要求生成任务

调用方先用 World 和 Engine 核对目标范围、保护铜、连通性、DRC 和工艺，再交付冻结请求。工况、端口、规则来源、硬限、允许变化的对象和预算由调用方指定。知识卡仅作提示。缺少适用资料时，保留召回、丢弃和缺失记录，不据此填入限值。

可信适配器实现同步 `invoke(tool, args) -> dict`，绑定固定可执行文件或 MCP 会话以及授权工作目录。适配器只接收以下三种调用。

| 工具 | 参数 | 核对项 |
|---|---|---|
| `physics_prepare` | `request` | 端口、源板、几何、工艺、模型、后端、资源预算、交换文件和钻孔证据 |
| `physics_run` | `jobId`、`revision` | 同一任务与版本，新的执行编号或已完成的回执 |
| `physics_result` | `jobId` | 完整观测、执行编号、判据、工件清单及摘要，与执行回执一致 |

`run_study(request, invoke=invoke)` 评估一项完整请求。批量入口的最小用法如下，`si` 和 `heat` 为两个未附 `study` 的 PhysicsRequest v1 字典。

```python
from route_agent.integrations.lceda.study import evaluate_candidates

record = evaluate_candidates(
    {"signal": si, "temperature": heat},
    {"baseline": {"ir": si["ir"]}},
    required_domains=("si", "power", "thermal"),
    invoke=invoke,
    max_calls=2,
)
```

`required_domains` 指定必查领域。`hardDomains` 按任务类型、硬判据、物理量和单位列出模板要求检查的领域。每项任务仍须独立通过。知识卡、`domainIds`、偏好和只读报告均不增加覆盖范围。

| 必查领域 | 可计入的硬判据 |
|---|---|
| `si` | `si` 任务的阻抗、时延或支持的 S 参数幅值 |
| `dc_ir` | `dc_ir` 或 `electrothermal` 任务的电阻、压降或损耗 |
| `power_ripple`、`load_step` | 对应任务的纹波或阶跃响应指标 |
| `power` | 上述直流、纹波或阶跃检查中的任一项。需要兼查时分别列出各领域 |
| `thermal` | `thermal` 或 `electrothermal` 任务的 `maxTemperature` 上限，单位 K，实际观测须为 `field_max` |
| `capacitance` | `capacitance` 任务的电容或互电容，单位 F |
| `insulation` | 当前缺少可复核的爬电距离和电气间隙检查，始终列入缺项。故障和绝缘任务另交人工复核 |

当前候选只接受 `ir`。默认冻结整板。使用合成试片时，调用方可以通过 `mutable_tracks=("strip",)` 允许改变指定线段的宽度。已有交换文件仍须与新铜一致。真实工程和工艺、层序、网络、端点、过孔及铺铜变化需要重新冻结并验算。候选无法替换项目限值、预算或插入新的命令。

## 预算、结果和比较

- `ToolGateway` 只暴露 `evaluate_physics(specDigest)`。摘要绑定完整请求、候选和知识版本。任务内重复的摘要复用同一回执。作业状态未知时按回执在 Connect 查询或恢复，不能重新派发。切勿把超时、取消或缺少后端当成设计超限。
- `max_calls` 限制整批计算次数。按任务名登记 `refinements={"signal": [{"backend": "openems", "fidelity": "L3"}]}` 并设置 `max_refinements` 才允许精化。也可为纹波或阶跃任务预先登记更小的 `maxStepS`。精化同时消耗两项预算，保留上一轮观测。缺输入、硬限超标和人工复核均不会触发自动重试。
- [证据检查](../route_agent/integrations/lceda/evidence_gate.py)逐项核对观测量、单位、端口和空间范围。时间步差、网格差和模型估值不能替代经确认的误差界。只有已登记的 R0 合成试片允许比较估值。其中仅 L1 解析模型的 `model_estimate` 允许不填误差幅值。其他缺幅值的读数保留未定。其他工况可单独报告有界判据，当前仍保留工程复核。对上限要求，整个区间都达标才通过，整个区间都超限才判违反，其余保留未定。
- 只有硬限通过的候选进入比较。`preference` 中单一上限表示越小越好，单一下限表示越大越好。`reportOnly` 只报告读数。每个目标都要核对空间范围和误差类型。任一不一致就保留全部合格候选并返回 `incomparable_evidence`。相同工况、求解版本和保真度下，[Pareto 比较](../route_agent/integrations/lceda/feedback.py)保留无法由区间分开的候选。缺误差数据、多个非支配候选或无法比较时不按名称选优。唯一已确认的候选也不代表测出了改善。

`DecisionRecord` 保留每项请求、结果、失败原因、知识版本、预算和排序依据。业务判定见 `decision`，求解状态见 `observation.status`。即使试片通过，`productAcceptance` 仍为空。两仓验收脚本另存版本与工作树摘要。

## 独立重开后核对

控制器在已获授权的副本上保存并独立重开，World 复核实际铜和网络。先在控制器单独固定原始 `decisionDigest`。调用 `reconcile_readback(record, readback, decision_digest=固定摘要)` 时提供来自控制器的新证据。

| FinalReadback v1 字段 | 来源和要求 |
|---|---|
| `schemaVersion`、`decisionDigest`、`candidateDigest`、`knowledgeRelease` | 版本为 1，绑定原决策、选中候选和复验时知识版本 |
| `saved`、`reopened` | 各有非空字符串 `session`、正整数 `renderer`、`binding` 和文件 `sha256`。两次会话和渲染进程各自不同，文件摘要相同 |
| 两次 `binding` | 必须完全一致。`project` 是工程副本目录路径的 SHA-256，由 Connect 独立复算。`pcb` 等于 `pcbUuid`，`tab` 等于 `pcb + "@" + project`。路径摘要与 `projectUuid` 分开核对 |
| `reopened` 的板级字段 | `projectUuid`、`pcbUuid`、新 `revision` 和 `sourceSnapshotId`、重开后提取的 `ir`、`protectedCopperUnchanged`、`drcAdded`、`ratsnestAdded`、`connectivityLost` |
| `models` | 每个任务名对应新快照的 `request`（尚未附 study）、新预检的 `modelDigest` 和 `backendIdentity` |

核对时从新请求重算工况摘要。身份、实际铜、工况、模型或规则有变化时返回 `replanRequired` 和差异原因，保留原决策，重新规划或补算。此函数只核对已有证据的一致性，不连接宿主，也不发起写入。单元测试中的回读来自合成数据。`inheritEvidence` 为真也只表示这份评估的输入仍匹配，`hostAcceptance` 和 `productAcceptance` 均为空。真实宿主和同版实物测量需另行验收。
