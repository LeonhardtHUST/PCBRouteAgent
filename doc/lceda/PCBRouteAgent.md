# PCBRouteAgent 接入嘉立创专业版的分支选择与开发任务

## 二十层联合验证

当前 `lceda` 分支支持 2 至 20 个偶数铜层、最多 32 个目标网。多网请求可冻结电气意图和一阶 HDI 工艺。按网类对独立重开且合规的候选评分，另行导出真实重开测试板的 SI 与 PDN 双求解结果。本仓维护四仓共享的 PCB Layout 技能及本地索引生成器。详见[验收数据与复算步骤](../../docs/lceda-20l.md)。下文保留各阶段记录。

## 复杂真实工程与32网

已实现真实连接簇备用锚点、精确目标结束动作、原铜共线合并风险检查以及冻结源 Track–Track 规则复算。Smart Home 双层 4、8、16、24、32 网、四层四网和十二层 32 网的真实工程副本均通过离线求解与专业版宿主写入、保存和独立重开。十二层 32 网保护 401 个既有铜图元，新增 50 线、11 孔，其中包含 I1/I10 具名盲埋孔路径及 I2 指定内层。全部网络连通，精确源规则错误为 0，宿主保留原有的一项 Import Changes。详见[规模化联调记录](../../docs/lceda-scale-acceptance.md)。

## 多网络累计布线

本仓的 `lceda` 分支已支持 2 至 32 个有序目标网络。冻结请求中的 `netRoutes` 逐项确定自动层、单指定内层或双内层及具名三孔链。每网独立求解、保存与重开复核，保护原始铜和前序网络的新增铜；所有目标经最后一次对账形成统一增量，由控制器单次写入。2、4、6、8、10、12 层真实副本均通过三网布线和全板连通验收，最终宿主 DRC 为 0。详见[多网验收记录](../../docs/lceda-multinet-acceptance.md)。

## 双内层与宿主诊断复核

本仓已绑定冻结的 `manualLayers` 与 `viaChain` 字段，支持由预览授权的有序三孔路径及诊断刷新后的回执复核。四层、六层、八层、十层、十二层指定单内层和盲埋孔 Agent 宿主验收均通过，详见[新一轮多层报告](../../docs/lceda-via-chain-acceptance.md)。两个依赖补丁见[交接目录](patches/README.md)。

## 多层联调更新

实际开发分支为 `lceda`。当时的阶段目标为不超过 12 层。目前支持 2、4、6、8、10、12 的偶数铜层组合。单网工作板已接入 `via_chain`，入口和验收命令见[开发指南](../../docs/development.md)。真实工程、诊断性重开与离线复算的证据分列在[多层联调记录](../../docs/lceda-multilayer-acceptance.md)。本节以下保留初始调研。

## 初始调研

**从 `multi-engine` 新建 `lceda`，先复用 `--engine kicad`。** 对外由 lceda-connect 增加 `pcbrouteagent` 求解方式。Agent 在 KiCad 工作板上做逐步布线，嘉立创负责最终验收。

调研基线为 PCBRouteAgent `origin/multi-engine@e632d8a`、lceda-connect `925f319`、PCBWorld-LCEDA `66a79f2`、PCBWorld-Engine-LCEDA `93c65b3`。调研包含本地未提交内容，提交号仅作定位。以下为开发建议，尚未完成四仓联调。文中源码路径相对于本仓库。

## 分支决策

| 项目 | main · bbc3741 | multi-engine · e632d8a |
|---|---|---|
| 引擎边界 | `route_agent/exec/adapter.py` 直接依赖 KiCadEngine | `core/driver.py`、`core/session.py` 分开管理引擎与会话 |
| 加载和评分 | 流程内处理 KiCad 工程和评分 | `core/registry.py` 注册插件，各引擎提供评估器 |
| 扩展基础 | 固定 PCBWorld 子模块 b3d62f5 | KiCad、Allegro、sim 和 `testing/conformance.py`，需显式配置外部 PCBWorld |
| 适用场景 | 可用于一次性转换实验 | 适合长期集成和未来原生驱动 |

两个提交的文件树相差 67 个文件，新增 7179 行、删除 1057 行。本地完整历史中 `git merge-base main origin/multi-engine` 无共同祖先。建议独立开分支，按需移植后续修复。表中简写路径位于目标分支的 `route_agent/` 下。可用 `git show origin/multi-engine:docs/ADDING_AN_ENGINE_zh.md` 查阅扩展指南。

## 本仓开发顺序

1. 在 `route_agent/engines/kicad/paths.py` 和引擎状态输出中记录实际导入的 `pcb_world`、`eval` 路径和 IPC 握手身份。现有路径只追加到 sys.path，版本检测固定读 build_rl，可能误报外置构建。遇到不匹配应中止。
2. 建议新增 `route_agent/integrations/lceda/`，提供无交互任务入口、请求校验、运行编排和结果封装。调 PCBWorld-LCEDA 的选板、转换和对账接口。可先使用冻结工作板做测试。
3. 复用 `cli/pipeline.py` 和 `engines/kicad/driver.py`。核对请求网名与实际工作集完全一致，拒绝空集、数字网名歧义和被过滤的目标。快照、执行、评分会重开文件，各阶段使用同一冻结输入，结果另存。禁止把 session.save 映射为编辑器写入。
4. 首轮关闭模型、拆线、推挤重试、修角和最终清理。仍要对比所有既有铜。检查目标连通、DRC、工作板保存和重开结果，再调用 PCBWorld-LCEDA 提取增量。保留前后工作板及验证证据，不能只看进程退出码或评分。
5. 后续再测多网、多层和模型重规划。若宿主具备逐步走线、撤销及检查点语义，再考虑实现独立 LCEDA Driver 并运行一致性测试。

## 离线冒烟测试

以下命令用于目标分支，假定外置引擎已通过双仓验证、已激活 PCBWorld 环境，并准备好包含 SDA 飞线的工作板。命令只生成本地结果。

```bash
export PCBWORLD_ROOT="$(cd ../PCBWorld-LCEDA && pwd)"
export PCBWORLD_ENGINE_HOME="$(cd ../PCBWorld-Engine-LCEDA && pwd)"
export PCBWORLD_KICAD_RL_BUILD_DIR="$PCBWORLD_ROOT/var/builds/lceda-local"
python -m route_agent.cli.pipeline bench workspace/board.kicad_pcb \
  --pro workspace/board.kicad_pro --out workspace/result \
  --engine kicad --routing hops --provider none --nets SDA \
  --no-shove-fallback --ripup-cap 0 --no-angle-repair --no-final-cleanup
```

## 验收与交接

- 正例使用有保护铜的双层单网样板。验证 checkpoint、回退、重新选网、布通、保存、重开和增量提取，输出可供控制器独立核验的证据。
- 反例覆盖错板、缺网、几何未验证、引擎身份不符、未布通、已有铜变化和进程中断。均不得交付可写计划。
- 联调按引擎验证 → 离线转换与布线 → 增量预览 → 嘉立创副本验收推进。用 Blink 建立对照时单列已有 Import Changes，记录目标飞线、DRC 差异、线长、孔数、耗时及重开结果。

| 交接文件 | 所需交付 |
|---|---|
| [PCBWorld-Engine-LCEDA](PCBWorld-Engine-LCEDA.md) | 真实构建身份、逐步布线与回滚验证 |
| [PCBWorld-LCEDA](PCBWorld-LCEDA.md) | 精确选板、严格转换、增量提取与证据复核 |
| [lceda-connect](lceda-connect.md) | 第三种求解方式、工程副本和宿主验收 |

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
