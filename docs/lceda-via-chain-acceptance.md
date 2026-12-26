# 嘉立创专业版 4 至 12 层 Agent 联调

后续多网协议和真实工程副本验收见[嘉立创专业版多网络 Agent 联调](lceda-multinet-acceptance.md)。

2026-12-26（Linux x64，专业版 4.1.128.eafc08c8）。本轮沿用 [此前的多层工程副本验收](lceda-multilayer-acceptance.md) 样板。使用 [样板生成工具](../scripts/prepare_lceda_acceptance.py) 派生五份测试输入，预布经过历史宿主回执验证的非目标网络铜线，保持原自动布线规则 `[1,2,12]`，设置精确 24/12 mil 默认孔径和相应物理层的具名孔规则。每次预览和确认后，控制器创建一份独立新工程，只处理 `LED_X`。

## 依赖和交接

| 仓库 | 本轮检查的本地提交 | 联调方案 |
|---|---|---|
| lceda-connect | `83d2076`（实测基线 `91d84b7`） | [控制器及标准 CLI/MCP 补丁](../doc/lceda/patches/lceda-connect.patch) |
| PCBWorld-LCEDA | `b0064b8` | [双内层转换与三孔复验补丁](../doc/lceda/patches/PCBWorld-LCEDA.patch) |
| PCBWorld-Engine-LCEDA | `4c479af` | IPC 1.9，cache19，C++ 摘要 `a07aa897`，原生模块 SHA-256 `8a1a4e41cd10408ac06ed13654af10aaf9699910e34b9f769bb509bdf2413e47` |

联调期间 lceda-connect 持续更新 CAM、Gerber 与生产精度相关功能，收尾检查最新本地提交为 `83d2076`，涉及源泪滴闭合核验。本轮使用的 Python 路由接口及标准 CLI/MCP 路由文件保持相同，补丁在最新工作树上通过 `git apply --check`。两份补丁均在独立临时依赖目录中应用。补丁应用及契约见[交接说明](../doc/lceda/patches/README.md)。

## 单一指定内层实机验收

使用现有原始控制器及转换器的 `--manual-layer`，每份副本保留原有 24 段线和 4 个过孔。新增 4 段线（顶层 2 段、指定内层 2 段），通孔 2 个。客户端自动落盘，独立重开均使用不同会话和渲染器。归档后另以 `--recover`、`route_agent.integrations.lceda.host` 及 `verify-plan` 独立复核。

| 层数 | 指定内层 ID | 工程运行编号 | 全板飞线（前、后、重开） | 全板 DRC（前、后、重开） | 控制器 |
|---|---|---|---|---|---|
| 8 | 20 | `project-cf2a71406ec54a08b1f76fbdc573d2da` | 1 → 0 → 0 | 2 → 0 → 0 | verified |
| 10 | 22 | `project-4f8dec94a0744a5dae0b4df27f926fbe` | 1 → 0 → 0 | 2 → 0 → 0 | verified |
| 12 | 24 | `project-3f34e17d95054a39ab154091feed0f93` | 1 → 0 → 0 | 2 → 0 → 0 | verified |

| 层数 | 落盘 PCB SHA-256 |
|---|---|
| 8 | `11517f1dd0253b5b8f6d430602ca5d581d902853af1681a6e975c7722a207be8` |
| 10 | `9e9de8e95400bf42863fe581205e152caceb5022439af407703b78d7a2b312c4` |
| 12 | `74c94399b028afad29c6cf4a60c1077bbbda430ad4abe4ec94734731fdaa7d5c` |

此前的四层内层 16 和六层内层 18 同样通过正式验收。

## 双内层盲埋孔 Agent 实机验收

使用应用两份补丁的控制器与 PCBWorld。双内层以 `manualLayers` 有序授权，三孔规则由同一预览修订摘要冻结。每个孔位互相分离，入口盲孔连接顶层 1 至内层 15，埋孔从 15 到指定末端内层，出口盲孔回到顶层 1。原板布线规则不发生变更。

| 层数 | 手工授权层 | 孔规则 | 运行编号 | 飞线（写前、写后、刷新、重开） | DRC（同序） | 控制器 |
|---|---|---|---|---|---|---|
| 4 | 15、16 | TopInner1、Inner1Inner2、TopInner2 | `project-4057fb79b8d143eab93f3d390ed3b7ed` | 1 → 4 → 0 → 0 | 2 → 7 → 0 → 0 | verified |
| 6 | 15、18 | TopInner1、Inner1Inner4、TopInner4 | `project-52684bbf6bcf48dbbb0d8c1fad415e0a` | 1 → 4 → 0 → 0 | 2 → 7 → 0 → 0 | verified |
| 8 | 15、20 | TopInner1、Inner1Inner6、TopInner6 | `project-61572ea4f0404319a3aeaef0c70ed91d` | 1 → 4 → 0 → 0 | 2 → 7 → 0 → 0 | verified |
| 10 | 15、22 | TopInner1、Inner1Inner8、TopInner8 | `project-1742a513c64f4850ab5102b786516ac5` | 1 → 4 → 0 → 0 | 2 → 7 → 0 → 0 | verified |
| 12 | 15、24 | TopInner1、Inner1Inner10、TopInner10 | `project-1fc5bb26f8804d90920ee5a3acb721ae` | 1 → 4 → 0 → 0 | 2 → 7 → 0 → 0 | verified |

每次回执确认新铜共 6 段线和 3 个命名孔，保留 28 个既有线孔。独立 `verify-plan` 从冻结输入重建工作板并返回 `recomputed`。

| 层数 | 写前、刷新、重开渲染器 | 落盘 PCB SHA-256 |
|---|---|---|
| 4 | 3、4、5 | `41fd44a3fbfcbf024d02a0b64ed1283503a235e76c9c7ddf21bdfc018d35bad6` |
| 6 | 6、7、8 | `66ddc36b47b43c666337780ef12c1661d57c11bb58495911317e2a50c3fa3511` |
| 8 | 3、4、5 | `048f2ac7e5188c28c1bd265cb30838705155c1d019534c0a69bd6d2170d6508c` |
| 10 | 12、13、14 | `444ffff33b35098590d0a1eadfb48e9297eca229b418065b38fbb51f051a56bd` |
| 12 | 15、16、17 | `67201a11906241d2740f2a70a4816485a2d0a847c6b46f9d0ad8c64313089cc7` |

八层首次三孔任务 `project-c341d74fa6194206ba757241c498bd4f` 的飞线为 1 → 4 → 0 → 0，DRC 为 2 → 7 → 0 → 0。最终关闭独立重开会话时，控制器检测到另一个会话消失（`closed-peer-missing`），因此未形成完整验收回执。归档中保留了全部四阶段采集和相同的磁盘摘要，恢复返回 `disk-changed`。复测使用新的预览、工程副本和独立客户端，表中的八层正式验收通过。

## 验收归档及复核

已保存的工程、预检源文件、请求及原始回读均位于本机 Git 忽略的 `runs/lceda/project-<编号>` 与 `runs/lceda/source-project-<编号>` 目录内。由于客户端自主落盘，正式通过的任务均报告 `explicitSave=false`；本轮未触发显式保存分支。

对三孔任务使用已应用补丁的可信控制器和采集器。控制器 `--recover` 验证原始响应、源绑定、写入后的诊断刷新与最终重开、保护铜和落盘摘要。本仓 `host` 命令接着验证原始源文件和冻结授权、统计实际新增层与孔跨度。可按表中编号运行下例。

```bash
id=project-1fc5bb26f8804d90920ee5a3acb721ae
runtime="$HOME/.local/share/lceda-connect/routing"
python -m route_agent.integrations.lceda.host \
  --run "runs/lceda/$id" --source "runs/lceda/source-$id/board12.eprj3" \
  --controller "$CONNECT_CHECKOUT/integrations/pcbworld-m1/project_route.py" \
  --python "$runtime/venv/bin/python" --collector "$runtime/collector"
```

相同配对引擎及转换器环境内独立复算工作板的命令如下。

```bash
job="runs/lceda/$id/agent"
python -m route_agent.integrations.lceda.cli verify-plan "$job/request.json" --run "$job"
```

## 自动化检查

- 本仓 `core` 219 项、`full` 361 项，分别跳过 4 项（三个不支持 autoroute 的模拟引擎事务测试，一个缺少数据集的打包测试）。`live`、`exchange` 配对 IPC 检查通过。
- PCBWorld-LCEDA 补丁的多层及盲埋孔相关 IPC 测试 37 项通过、7 项跳过。独立六层未修改自动布线层规则的双内层三孔复算通过。
- lceda-connect 补丁的相关 Python 测试 66 项通过、3 项跳过，CLI/MCP 相关 TS 测试 25 项通过，相关文件的格式、Lint、TypeScript 检查通过。npm 打包清单复验所需控制器模块均在包内。
- 本仓两个跨仓补丁在对应的原始仓库检验可应用，实机使用的隔离 Python 路由文件也通过补丁反向检查。
