# PCBWorld-Engine-LCEDA 联调需求 · PCBRouteAgent 逐步布线

## 二十层联合验证

`main` 上的 `0ef0471` 新增 20 层原生导出回读、末内层用途与厚度验证。IPC 仍为 1.9，C++ 摘要 `a07aa897`，沿用配对的 cache19 构建。不要将嘉立创层号 32 与 KiCad 的 In18.Cu 枚举 38 混用。详见[验收数据与复算步骤](../../docs/lceda-20l.md)。下文保留各阶段记录。

## 复杂板多网引擎验证

配对 IPC `4c479af` 已提供 `get_connected_points` 真实铜连接簇与指定 `.kicad_dru` 的独立 DRC 检查。使用该版本完成 Smart Home 双层及十二层 32 网累计离线求解与最终宿主结果的独立复算，具名盲埋孔跨度核验通过，精确源规则错误为 0。当前引擎继续复用。直接连接簇锚点和真实几何证据见[规模化联调记录](../../docs/lceda-scale-acceptance.md)。

## 多网工作板复验

继续使用配对的 `4c479af` 构建，依次选网并在新增铜保留的工作板上求解。实机发现专业版会忽略极短新增线，近重合异层铜也可能在 KiCad 已连通时仍产生宿主飞线。本仓通过候选几何核验和双面外置通孔扇出处理这些差异。现有 IPC 已覆盖 2、4、6、8、10、12 层真实三网副本的工作板求解与复算。本轮没有新增引擎补丁，详细证据见[多网验收记录](../../docs/lceda-multinet-acceptance.md)。

## 配对引擎复验

继续使用 `4c479af`、IPC 1.9、`cache19` 与 C++ 摘要 `a07aa897` 的已校验构建。本轮四层至十二层偶数层指定内层布线及具名盲埋孔 Agent 宿主验收均使用该构建，暂未发现新增引擎接口缺口。参见[新一轮多层报告](../../docs/lceda-via-chain-acceptance.md)。

## 多层实测更新

本地 `4c479af` 配合 `cache19` 构建，IPC 1.9、C++ 摘要 `a07aa897`。已完成四层和六层三孔工作板求解与独立增量复算，以及 8、10、12 层单内层离线检查。本轮未复现需要修改引擎的故障。当前阻塞点是宿主层授权和写后诊断，见[多层联调记录](../../docs/lceda-multilayer-acceptance.md)。以下保留初始调研。

## 初始调研

**首轮交付为可复现的引擎构建和兼容性验证报告。** 继续使用独立 KiCad PNS 服务和现有 IPC。仅在复现接口缺口后进行针对性修改。工程格式转换由 PCBWorld-LCEDA 负责，编辑器写入及最终 DRC 由 lceda-connect 负责。

调研基线为 PCBRouteAgent `origin/multi-engine@e632d8a`、lceda-connect `925f319`、PCBWorld-LCEDA `66a79f2`、PCBWorld-Engine-LCEDA `93c65b3`。调研包含本地未提交内容，提交号仅作定位。以下为开发建议，尚未完成四仓联调。文中源码路径相对于本仓库。

## 调用边界

PCBRouteAgent 的 KiCadDriver 经 PCBWorld-LCEDA 的 KiCadEngine 调用 `engine_server/rl_engine_server.py`。Agent 在 KiCad 工作板上执行布线、回退和重试。引擎只需处理该工作板，无需读取 eprj3、调用嘉立创客户端、处理模型请求或生成宿主写回计划。

现有服务通过协议 2 握手提供模块身份与能力信息，单进程只维护一个活动 router。PCBWorld-LCEDA 的默认子模块与本次外置版本可能不同。应核实运行中的模块，避免仅凭目录名或版本文本判定通过。

## P0 验证矩阵

| 项目 | 操作与通过条件 |
|---|---|
| 构建身份 | 记录引擎提交、嵌套 KiCad 提交、未提交差异、构建目录、实际模块路径、摘要、协议与能力。错误版本或缺失必要能力应能被调用端识别 |
| 基础连接性 | 双层样板读取层映射、已有线孔、焊盘、规则、飞线及 pad groups。重建连接性后同一状态下结果一致 |
| 逐步走线 | 覆盖选网、start_route、route_to、route_via、finish、cancel_route。检查实际端点、过孔落点、层和活动会话，记录失败原因 |
| 回退 | 保存 checkpoint，执行成功和受阻动作，restore 后比较几何、连通性与 DRC，重新选网继续布线，释放句柄。失败时检查活动状态，避免假设 finish 失败会自动取消 |
| 铜保护 | 锁定已有铜，验证布线不会改变保护对象。能区分无铜弧和无查询能力，普通孔能读出可靠跨度，未知跨度可被上层拒绝 |
| 持久化 | 另存工作板，关闭并通过新会话重开，核对线孔、规则、飞线和 DRC。验证进程退出后不复用旧检查点 |
| 进程隔离 | 默认关闭进程复用跑基准，再单独启用复用回归。交替打开两块不同规则的板，确认跨会话无规则或状态残留 |

## 联调方法

以下命令从 **PCBWorld-LCEDA 仓库根目录** 执行，依赖其 Python 环境和已检出的引擎嵌套子模块。示例使用独立构建目录。先核对该目录未被其他版本占用。

```bash
export PCBWORLD_ENGINE_HOME="$(cd ../PCBWorld-Engine-LCEDA && pwd)"
export PCBWORLD_KICAD_RL_BUILD_DIR="$PWD/var/builds/lceda-local"
unset PCBWORLD_KICAD_RL_MODULE_DIR PCBWORLD_ENGINE_ALLOW_MISMATCH BUILD_DIR
bash tools/setup/build_engine.sh
KICAD_ENGINE_REUSE=0 bash tools/setup/verify_engine_pair.sh
KICAD_ENGINE_REUSE=1 bash tools/setup/verify_engine_pair.sh
```

配对脚本覆盖基础联调。另需使用 PCBRouteAgent 的 `origin/multi-engine` 驱动跑双层单网样板，检查上述逐步动作及保存重开行为。参考 PCBWorld-LCEDA 中的 `docs/LCEDA_ENGINE_INTEGRATION.md` 和 `docs/LCEDA_ROUTING_SESSION_DRAFT.md`。后者是早期接口草案，实际调用以目标分支的 `route_agent/engines/kicad/driver.py` 为准。

## 交付内容

- 可复现版本组合、构建命令、握手身份和两种复用模式的验证日志。
- 逐项记录通过、失败或未覆盖，附失败输入、最小动作序列、预期和实际几何差异。若需改变 IPC 字段，说明兼容策略并同步 PCBWorld 客户端。
- 区分引擎验证、Agent 离线布通和嘉立创宿主验收。引擎验证通过仅证明工作板上的能力。
