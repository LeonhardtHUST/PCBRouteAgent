# 多层布线跨仓联调补丁

本目录保存待转达的相邻仓库改动。补丁用于独立开发副本，需由对应仓库维护者审核合入。PCBRouteAgent 在本仓维护请求协议、离线工作板复验及宿主证据复核。

| 补丁 | 对应基线 | 内容 |
|---|---|---|
| `lceda-connect.patch` | `91d84b7` | 双内层及三孔规则经预览授权、冻结、交接、写入、保存与恢复复核。修复已自动落盘的具名孔零长飞线诊断重载及发行入口 |
| `PCBWorld-LCEDA.patch` | `b0064b8` | 显式双内层许可、冻结几何及映射、具名三孔求解和独立工作板复验 |

在与基线相符的独立 checkout 中运行以下命令，分别核对并应用补丁。变量指向本仓补丁和对应仓库的独立 checkout。

```bash
git -C "$CONNECT_CHECKOUT" apply --check "$PATCH_DIR/lceda-connect.patch"
git -C "$WORLD_CHECKOUT" apply --check "$PATCH_DIR/PCBWorld-LCEDA.patch"
git -C "$CONNECT_CHECKOUT" apply "$PATCH_DIR/lceda-connect.patch"
git -C "$WORLD_CHECKOUT" apply "$PATCH_DIR/PCBWorld-LCEDA.patch"
```

控制器请求、配置、适配器结果、映射、几何和离线报告通过两个有序字段绑定三孔路径。例如 `manualLayers=[15,18]` 和 `viaChain=["TopInner1","Inner1Inner4","TopInner4"]`。原始自动布线规则保持可追溯，显式授权仅覆盖这两个内层和顶底扇出。两个字段必须同时出现，且与原单层配置互斥。

诊断重载限于已自动落盘、经过原始写入回读与序列化核对、全部飞线只出现在新增具名孔处的允许场景。刷新与最终重开分别使用新的会话和渲染器，原始 `after.json` 与两个后续快照均纳入回放证据。
