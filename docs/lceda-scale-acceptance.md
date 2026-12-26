# 嘉立创复杂真实工程 32 网规模化联调

本轮从 `lceda@1a4a45e` 继续开发。目标是逐级增加真实工程副本的目标网络数，覆盖 4、8、16、24、32 网，以及不超过十二层的指定内层、盲埋孔、原铜保护、实际写入、自动落盘、独立重开、全板连通性和宿主 DRC。此前六种偶数铜层的三网正式验收见[多网验收记录](lceda-multinet-acceptance.md)。

## 相邻仓集成

| 仓库 | 勘察基线 | 独立本地集成分支及提交 |
|---|---|---|
| lceda-connect | `0dd77d9` | `integration/pcbrouteagent-multinet`，双内层 `74f47bd`，多网 `4a2f0c1` |
| PCBWorld-LCEDA | `b0064b8` | `integration/pcbrouteagent-multinet`，双内层 `ca4bade`，多网 `3632483` |
| PCBWorld-Engine-LCEDA | `4c479af` | 继续复用原 IPC 1.9、cache19、C++ 摘要 `a07aa897` |

开始时两个主开发分支的双内层与多网补丁均未合入。使用 `git worktree add -b` 建立独立工作树，分别审查并提交基础补丁及其增量。原 lceda-connect 工作树有正在开发的 CAM 相关改动，保持其原有分支及修改。转换器多网提交同时补齐了底层 32 网界限，修订旧单网测试并验证两个合法目标和 33 网拒绝。对应[多网转换补丁](../doc/lceda/patches/PCBWorld-LCEDA-multinet.patch)已同步。所有提交暂留本地。

集成分支相关测试中，转换器通过 252 项、跳过 23 项，控制器 Python 通过 68 项、跳过 3 项，TS 项目路由 19 项通过。本仓容量优化后 `core` 运行 235 项、`full` 运行 377 项（各跳过 4 项），配对引擎 `live` 及冻结协议 `exchange` 均通过。

## 十二层离线容量验证

普通目标网每次候选的独立保存重开仍执行完整 `_review_stage`，去除已有同等最终观测的外层重复打开。直接入口也拒绝超过 32 网的请求。同一人工分离式 32 网探针在配对引擎上，原版耗时 88.98 秒，优化版 34.89 秒；独立复算新增铜几何多重集合、目标和其他网络连接性、DRC、角度以及引擎身份均相等。时耗对照限于本次测试环境。

可复现实验使用[容量脚本](../scripts/lceda_capacity_probe.py)。它以历史真实宿主已验收工作板的层叠、具名孔及规则为种子，重新生成人工几何，只用于离线容量试验。

```bash
python scripts/lceda_capacity_probe.py \
  --baseline runs/lceda/project-bfbf2a4f367141e590a59826ae19f112/agent/conversion/baseline \
  --nets 32 --output runs/lceda/probe-32
```

| 网数 | 原有铜线保留 | 新增线/通孔/盲孔/埋孔 | 飞线 | 焊盘组 | 引擎 DRC |
|---:|---:|---|---|---|---|
| 4 | 1 | 9/2/2/1 | 4 → 0 | 8 → 4 | 4 → 0 |
| 32 | 1 | 37/2/2/1 | 32 → 0 | 64 → 32 | 32 → 0 |

两次复算均核实首网使用 I1/I10 及三条具名规则、次网使用 I2，并保护非目标网。离线结果分别标记 `offline-verified`，真实工程宿主验收仍需单独完成。

## 真实复杂工程库存与准入

从本地公开工程归档扫描 391 份不同 EPRO2、495 块有效 PCB。175 块具有至少 32 个候选目标网。对去除明显复杂铜和多铜区后的候选逐板运行严格源准入，当前版本无直接可签核实例。主要拦截为规则模板、选择器、复杂铜区、非铜图元和机械焊盘语义。

| 真实工程 | 原始活动可布网 | 铜线/过孔 | 当前源转换缺口 |
|---|---:|---:|---|
| leskl908/Smart-Home-Monitoring-System | 40 | 410/24 | 文档活动记录、非铜丝印、独立 NPTH、孔偏移、板框 |
| sanhua1/makey75 | 102 | 1089/111 | 多层实体填充、重复机械孔身份、辅助图形 |
| ahoang205/surface-rescue-usv | 52 | 289/9 | 自定义规则、泪滴及多层铜图形 |

Smart Home 候选来源为 lceda-connect 本地归档 `out/m13/search/c2c24b1c599d60fb.epro2`，原始 SHA-256 `c2c24b1c599d60fbfdb4e9963dc4ee3a54a4bfad9598284b8b161a5dc8dca6b9`，PCB UUID `90e0b11dcd6c8fbd`。

使用安装版专业客户端 4.1.128 的官方 `SYS_FileManager.importProjectByProjectFile`，指定 Offline Client Local Path 和 EPRJ3，原生导入全部工程文档。确认原归档摘要不变，独立采集真实主 PCB 的 getter 状态，包括 25 个器件、147 个焊盘（4 个独立圆形 NPTH）、409 段线、24 个孔和一个板框，宿主原始飞线数为 0，DRC 只有 1 项预先存在的 Import Changes。盘里还有一段 0.01 mil 的 +5V 原线未被宿主 getter 观测，严格控制器必须拒绝该源/宿主几何差异。原生导入和原始宿主采集以忽略的本机 `runs/lceda/scale-plan/smart-home-native` 和 `smart-home-host-baseline` 归档。

真实源的单次桥接线删减试验在临时转换工作板上进行。移除上述已证明宿主未观测的 +5V 极短线后，引擎原始飞线从 1 变为 0。对 40 个目标网各找到一个经多重集合精确定位的 LINE，逐一删除使该网焊盘组 1 → 2、飞线 0 → 1，所有其他网络不变；每次测试恢复检查点并核对铜库存。这份清单用于构造独立真实工程副本的逐级测试目标，最终必须在完成严格源与宿主对账后重新复核。
