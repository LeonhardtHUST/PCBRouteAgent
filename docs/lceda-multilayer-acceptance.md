# 嘉立创专业版多层工程副本联调

本文记录上一轮联调。从后续[双内层盲埋孔 Agent 验收](lceda-via-chain-acceptance.md)可查看跨仓补丁、正式具名孔验收和高层实机结果。

2026-12-26 在 Linux x64 专业版 4.1.128.eafc08c8 上执行。本轮目标为四层、六层，工程范围为不超过 12 层的偶数铜层。使用 MIT Blink 派生的文件夹工程，在隔离账户下打开嘉立创客户端。所有写入只发生在各自新建的工程副本上。未操作用户原板，未进行生产板或工艺签核。

## PCBRouteAgent 指定内层验收

控制器使用 `--engine pcbrouteagent` 和随包入口。每次只布 `LED_X`。物理层序按顶到底列出，数字为嘉立创层 ID。表内三项数据依次为写前、写后、独立重开。DRC 列为嘉立创全板结果。

| 工程 | 物理层序 | 指定层 | 新增线段 | 新增孔 | 全板飞线 | 全板 DRC | 控制器恢复 |
|---|---|---|---|---|---|---|---|
| 四层 | 1、15、16、2 | 16 | 顶层 2、内层 16 上 2 | 通孔 2 | 1 → 0 → 0 | 2 → 0 → 0 | verified |
| 六层 | 1、15、16、17、18、2 | 18 | 顶层 2、内层 18 上 2 | 通孔 2 | 1 → 0 → 0 | 2 → 0 → 0 | verified |

两份工程各保留 24 段线和 4 个孔。控制器用 `--manual-layer` 绑定指定层，校验了写入响应、图元 ID、未改动铜、层规则和磁盘文件。客户端已经自动落盘，没有再次发送显式保存。关闭后以不同会话和渲染器打开同一工程与 PCB，核对原工程 5 个文件摘要，独立复算工作板增量并执行控制器 `--recover`。未测显式保存分支。

| 任务 | 运行编号 | 保存后 PCB 的 SHA-256 |
|---|---|---|
| 四层 16 | `project-67c2f6a8a7be465ebf5cbb15cbac6e53` | `5e4d44615a173624c514554b3d16e2bb4dd8af4defd239af0061b3359b8ff5ea` |
| 六层 18 | `project-9493318cace14d2baeab2dc8039a80e6` | `6c6e03f789ffe13716cfc5485d88dee2629e831d87719cd561d603f954ed3d93` |

样板由 lceda-connect 的 `scripts/prepare-routing-multilayer.py` 生成。四层使用 `--layers 4 --barrier`，六层使用 `--six --barrier --hdi`。为单独测量最后一个网络，在预览前生成额外的独立测试输入。采用已验收的四层同布局样板 `project-24b54c33114c43ea8873bb99b1bf0106` 的重开记录，仅移植其相对基线新增的 `GND`、`V_LED` 共 17 段线、4 个通孔，保持原有 7 段线。新输入使用精确的 24/12 mil 默认孔径组合。每份输入均重新采集，按原始铜保护全部预布线。

另用未经预布的四层样板 `project-b1ee1645bbba4463a1aadd5ddcc946ff` 验证了部分布线。目标飞线 1 → 0，全板飞线 5 → 4，连接错误 9 → 7，写后与重开一致。其余网络仍未完成，该任务的 verified 只证明单网目标及无新增错误。

## 命名盲孔与埋孔

### Agent 盲孔诊断

在预布的四层和六层样板上分别指定 `--manual-layer` 和 `--blind-rule`。四层输入在预览前另配置了对应层序的具名孔规则。两份工程均新增 4 段线和 2 个 24/12 mil 盲孔。未对失败任务重发写入或保存。

| 工程 | 运行编号 | 规则与跨度 | 渲染器 | 只读重开前后相同的 PCB 摘要 |
|---|---|---|---|---|
| 四层 | `project-11a15b37c9234a248002840ec5f2607c` | TopInner2，1 至 16，经过 15 | 6 → 3 | `9ac825f762c65558f11dc44db9396f1c06547009ffed6674e3780312f13f4768` |
| 六层 | `project-e135f44235d244da893f62d4750525b0` | TopInner1，1 至 15 | 3 → 5 | `03bf166130991b22f5a9af2fd82519155d3751bdf98e1cbd2d1a0862c6159c3c` |

两次写后序列化校验通过，飞线从 1 变成两条新盲孔处的零长飞线，连接错误从 2 变为 4。控制器在 `geometry-or-drc` 阶段停止。独立只读重开前后用 `check_disk` 对账，另用 `check_sessions` 核对同板绑定、不同会话及渲染器。经 `agent_serialized`、`verify_reloaded` 与 `verify` 核对，重开后图元一致，飞线 0，DRC 0。**两次控制器恢复仍报告 `disk-changed`，本仓返回 `unverified`。** 独立诊断保存在 `runs/lceda/diagnostic-<运行编号>`，与原始失败回执隔离。

另有六层原始毫米默认值对照 `project-552094e909594ebbb5b6c6b7085973d0`。计划外径和钻孔为 24.01579/12.0078 mil，文档记录为 24.0158/12.0078，getter 返回 24/12。写后有两条零长飞线，控制器拒绝验收。此副本只保留失败现场。

### Agent 三孔路径

四层 `project-9c216d85383b4a7da7b6cbcc2c52c800` 和六层 `project-a3b483ac99814c4b84a13bd4db1ff84a` 在开板前分别指定了自动布线层 `[1,2,12,15,16]` 和 `[1,2,12,15,18]`。开板采集均返回 `[1,2,12]`。两个内层仍是可写信号层，但不在自动布线许可内。控制器严格比对磁盘与宿主规则，在 `agent-baseline` 停止。两个任务均无写入意图。当前单一 `manualLayer` 不能同时授权两个内层。

另按 PCBWorld-LCEDA 的 `test_new_buried_via_between_blind_vias` 做隔离模拟。仅在离线样本内模拟宿主保留自动层设置，使用不同的任务 ID 和目录，未将模拟快照或计划交给编辑器。通过外部三孔入口及本仓 `plan` 分别求解，`verify-plan` 从冻结输入复算，两次计划相同。

| 样本 | 规则顺序 | 实际经过的层 | 新增 | 工作板飞线 | 引擎 DRC 计数 |
|---|---|---|---|---|---|
| 四层 | TopInner1、Inner1Inner2、TopInner2 | 1 → 15 → 16 → 1 | 6 线、2 盲孔、1 埋孔 | 1 → 0 | 3 → 2 |
| 六层 | TopInner1、Inner1Inner4、TopInner4 | 1 → 15 → 18 → 1 | 6 线、2 盲孔、1 埋孔 | 1 → 0 | 3 → 2 |

### FastRoute 宿主对照

使用同一套 lceda-connect 控制器和受校验的 FastRoute，目标网为 `GND`、`LED_X`、`V_LED`。这一组用于确认嘉立创的具名孔写入、自动落盘、诊断刷新及独立重开行为。求解、层许可和重载回放均走 FastRoute 分支，不计入 PCBRouteAgent 的验收。

| 工程 | 运行编号 | 新增盲孔 | 新增埋孔 | 控制器恢复 |
|---|---|---|---|---|
| 四层 | `project-198e6b4e4c5046a7b4e81c1814490ccd` | TopInner1，1 至 15 | Inner1Inner2，15 至 16 | verified |
| 六层 | `project-8fc3eada10234ef880468adc3215af47` | TopInner1，1 至 15 | Inner1Inner4，15 至 18 | verified |

六层使用生成器的 `--six --barrier --hdi --inner-guard` 样板。四层是专门派生的输入，先生成四层外层障碍样板，在预览前写入对应四层的具名规则，并加入六层样板中相同的内层 15 防护线和顶层至 15 的 VCC 盲孔。原生成器的 `--hdi` 开关仅对六层以上开放。

两次均保留 8 段线和 1 个盲孔，新增 21 段线、3 个通孔，另在 `V_LED` 各新增表中两枚具名孔。六层埋孔实际跨过 15、16、17、18。客户端自动落盘。写前、写后、诊断刷新、独立重开的飞线依次为 5 → 3 → 0 → 0，DRC 为 9 → 5 → 0 → 0。两份归档另经原控制器 `--recover` 复核通过。

## 8 至 12 层离线范围

使用 lceda-connect 既有高层板归档中的原始板和未修改的开板采集，生成新的本地单网请求。各板指定最靠近底层的内层，分别完成 `plan` 和 `verify-plan`。均为新增 4 段线和 2 个通孔，目标飞线 1 → 0，工作板引擎 DRC 9 → 8。本次未对这三份工程执行编辑器写入、保存或重开。

| 铜层数 | 指定层 | 采集编号 |
|---|---|---|
| 8 | 20 | `project-397f32d2517c456ebd1d5763c2621ed7` |
| 10 | 22 | `project-9cc2506f62a545af8d99518dfa803437` |
| 12 | 24 | `project-7577b8bbf0054b73ba022dd1bf4f0b55` |

## 环境及复核

| 本地依赖 | 检查的提交 | 与本轮相关的能力 |
|---|---|---|
| lceda-connect | `91d84b7` | 多层 Agent、逐项序列化校验、受保护平面与实心覆铜，标准入口限单一人工内层 |
| PCBWorld-LCEDA | `b0064b8` | 具名三孔、冻结铜区、分割平面和增量重开复核 |
| PCBWorld-Engine-LCEDA | `4c479af` | IPC 1.9、构建 cache19、C++ 摘要 `a07aa897`，原生模块 SHA-256 为 `8a1a4e41cd10408ac06ed13654af10aaf9699910e34b9f769bb509bdf2413e47` |

本机工程、采集和日志仅保存在 Git 忽略的 `runs/lceda` 中。复核以下两个任务只读取回执，不打开客户端。需要配套的可信控制器与采集器。离线三孔命令见[开发指南](development.md#两个内层之间换层)，宿主待办见 [lceda-connect 交接](../doc/lceda/lceda-connect.md)及 [PCBWorld-LCEDA 交接](../doc/lceda/PCBWorld-LCEDA.md)。

```bash
runtime="$HOME/.local/share/lceda-connect/routing"
for item in 67c2f6a8a7be465ebf5cbb15cbac6e53/four 9493318cace14d2baeab2dc8039a80e6/six; do
  id="project-${item%/*}"
  python -m route_agent.integrations.lceda.host \
    --run "runs/lceda/$id" --source "runs/lceda/source-$id/${item#*/}.eprj3" \
    --controller "$LCEDA_CONNECT_ROOT/integrations/pcbworld-m1/project_route.py" \
    --python "$runtime/venv/bin/python" --collector "$runtime/collector"
done
```
