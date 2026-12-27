# 多层布线跨仓联调补丁

本目录保存待转达的相邻仓库改动。补丁用于独立开发副本，需由对应仓库维护者审核合入。PCBRouteAgent 在本仓维护请求协议、离线工作板复验及宿主证据复核。

规模化联调已基于相邻仓当前提交创建独立的本地 `integration/pcbrouteagent-multinet` 主题分支，顺序提交这两轮补丁。原开发工作树未切换分支。具体提交、复杂工程准入与 32 网离线容量证据见[规模化联调记录](../../../docs/lceda-scale-acceptance.md)。

| 补丁 | 对应基线 | 内容 |
|---|---|---|
| `lceda-connect.patch` | `91d84b7` | 双内层及三孔规则经预览授权、冻结、交接、写入、保存与恢复复核。修复已自动落盘的具名孔零长飞线诊断重载及发行入口 |
| `PCBWorld-LCEDA.patch` | `b0064b8` | 显式双内层许可、冻结几何及映射、具名三孔求解和独立工作板复验 |
| `lceda-connect-multinet.patch` | 已应用 `lceda-connect.patch` | 有序多网冻结、逐网授权、累计增量单次写入、诊断重载及标准 CLI/MCP |
| `PCBWorld-LCEDA-multinet.patch` | 已应用 `PCBWorld-LCEDA.patch` | 每网工作板授权、逐网连接状态、累积增量保护及最终全目标复算 |
| `lceda-connect-complex.patch` | 已应用 `lceda-connect-multinet.patch` | 原生工程文件清单、公制旧孔及新孔源/磁盘复验、精确源间距回执、封闭式调用错误阶段、圆形及长圆焊盘接触、具名公制孔、精确半格与原有网表诊断 |
| `PCBWorld-LCEDA-complex.patch` | 已应用 `PCBWorld-LCEDA-multinet.patch` | 有效日志、NPTH、真实孔偏移、板框与整数网格、源规则几何及历史删除保护 |

在与基线相符的独立 checkout 中运行以下命令，分别核对并应用补丁。变量指向本仓补丁和对应仓库的独立 checkout。

```bash
git -C "$CONNECT_CHECKOUT" apply --check "$PATCH_DIR/lceda-connect.patch"
git -C "$WORLD_CHECKOUT" apply --check "$PATCH_DIR/PCBWorld-LCEDA.patch"
git -C "$CONNECT_CHECKOUT" apply "$PATCH_DIR/lceda-connect.patch"
git -C "$WORLD_CHECKOUT" apply "$PATCH_DIR/PCBWorld-LCEDA.patch"
git -C "$CONNECT_CHECKOUT" apply --check "$PATCH_DIR/lceda-connect-multinet.patch"
git -C "$WORLD_CHECKOUT" apply --check "$PATCH_DIR/PCBWorld-LCEDA-multinet.patch"
git -C "$CONNECT_CHECKOUT" apply "$PATCH_DIR/lceda-connect-multinet.patch"
git -C "$WORLD_CHECKOUT" apply "$PATCH_DIR/PCBWorld-LCEDA-multinet.patch"
git -C "$CONNECT_CHECKOUT" apply --check "$PATCH_DIR/lceda-connect-complex.patch"
git -C "$WORLD_CHECKOUT" apply --check "$PATCH_DIR/PCBWorld-LCEDA-complex.patch"
git -C "$CONNECT_CHECKOUT" apply "$PATCH_DIR/lceda-connect-complex.patch"
git -C "$WORLD_CHECKOUT" apply "$PATCH_DIR/PCBWorld-LCEDA-complex.patch"
```

控制器请求、配置、适配器结果、映射、几何和离线报告通过两个有序字段绑定三孔路径。例如 `manualLayers=[15,18]` 和 `viaChain=["TopInner1","Inner1Inner4","TopInner4"]`。原始自动布线规则保持可追溯，显式授权仅覆盖这两个内层和顶底扇出。两个字段必须同时出现，且与原单层配置互斥。

诊断重载限于已自动落盘、经过原始写入回读与序列化核对、全部飞线只出现在新增具名孔处的允许场景。刷新与最终重开分别使用新的会话和渲染器，原始 `after.json` 与两个后续快照均纳入回放证据。

多网模式新增 `netRoutes`，含 2 至 32 个目标，数组次序与 `nets` 一致。每项使用原自动布线层、`manualLayer` 或成对的 `manualLayers` 和 `viaChain`。逐网工作板检查保护既有铜及前序网络，最后一次统一复核所有目标增量。诊断刷新只有全板只剩新具名孔的零长飞线时才允许。

双层多网也复用逐图元的严格坐标序列化证明，确保写入 getter 的五位坐标与四位磁盘坐标均可由冻结计划推导。写后、独立重开及回放使用已证明的磁盘几何，原始快照仍作为证据保存。详情见[多网实测记录](../../../docs/lceda-multinet-acceptance.md)。
