# PCBRouteBench v1 重基与首轮 PNS–gpuroute 实机配对

日期：2027-01-02。本报告只对应下文固定的提交、工具链、夹具哈希与本机运行记录。基准代码位于 [`scripts/pcbroutebench/`](../scripts/pcbroutebench/README.md)，原包 ZIP SHA-256 为 `1bea10abd5dc3770a36b928b425602600543cbf32f0676f378bdcfe8cea52dc4`（原基准基于 Agent `49a93ae6258aa9b42fe2bff5012fc4f4f405e363`）。本轮没有重造基准框架，也没有把 v1 里 18 个 `UNAVAILABLE` 或 9 个 `NOT_APPLICABLE` 旧格子改标成通过；配对数字全部来自本机新进程实跑。

## 结论摘要

- **首次得到真实非零的同条件 PNS–gpuroute 配对**：在 5 个 PNS 与 gpuroute 合同重叠的合成夹具上各跑 6 轮（逐轮旋转启动顺序、单 CPU 亲和、线宽/净距/过孔与板文件固定），`ordinary`、`ordinary-block`、`bga-edge`、`repair` 四个夹具均为 PNS 6/6 `BENCH_PASS`、gpuroute 6/6 `BENCH_PASS`，每个夹具 `paired_passes = 6`（合计 **24 组双通过配对**，此前可查证的真实配对为 0）。
- **中心球 BGA 不配对、不计胜负**：`bga-inner` 在 6 轮里稳定为 PNS 6 次 `NO_CANDIDATE`（固定单层 `F.Cu` walkaround 无新增铜）和 gpuroute 6 次 `ENGINE_ERROR`（stderr 均为 `gpuroute: incomplete or unsupported gpuroute solution`，即求解返回含未布线/冲突或不完整几何，被提案契约拒绝），`paired_passes = 0`，`by_engine` 中位数为 null 而非补零。
- **gpuroute CUDA 后端确在 GPU 上分配显存，但小样片上未体现时延优势**：独立 CUDA 活动中 4 个夹具各 6/6 `BENCH_PASS`、`bga-inner` 6/6 `ENGINE_ERROR`。24 次双通过 CUDA 运行的进程前设备空闲显存均为 128 MiB，运行中设备峰值 `memory.used` 为 211–223 MiB，**每次均增加 83–95 MiB**；`route.py` 走 `gpuroute.gpu.GpuCore`（非 `CpuCore`）。不过这些小单网双端样片的端到端墙钟中位数（含启动、导出、上下文初始化和返回）为 CUDA 0.985–1.068 s，高于同条件 gpuroute CPU 的 0.708–0.744 s。**本轮不建立 CUDA/GPU 优势或适用阈值**，只证明该批次在指定工具链下确实调用了 CUDA 核心。

## 固定环境

| 项目 | 实际值 |
|---|---|
| Agent 基线提交 | `f8e78c8ed46d19d01b246bd546307b526a35594d`（`lceda` 分支，已含假布通修复 PR #4） |
| World 源码路径 | `lceda-connect/modules/pcbworld`（Connect `983a3dea` 检出的子模块） |
| PNS 引擎构建 | `PCBWorld-LCEDA/build_rl/cache19` 下 `kicad_rl_router.so`，`ENGINE_CPP_HASH` 为 `a07aa897`，与 `modules/pcbworld-engine` 源内容哈希逐字相同；未设置 `PCBWORLD_ENGINE_ALLOW_MISMATCH` |
| gpuroute | `0.4.8`（上游版本号，使用本机已验证的 `.r12-deepseek/gpu-site-patched` 安装目录）；`solver_ready=true` |
| KiCad DRC CLI | Windows KiCad `10.0.7`（经 WSL 包装脚本转换 `/` 路径后调用 `kicad-cli.exe`），整个活动锁定 `BENCH_KICAD_CLI_VERSION=10.0.7` |
| 重开几何/连通 | 原生 C++ `kicad_rl_router` 新进程加载候选板（替代本机缺失的 SWIG `_pcbnew` 模块） |
| CPU / 内存 | AMD Ryzen 7 7840H with Radeon 780M Graphics；采样可用内存约 11.68 GiB（`psutil.virtual_memory().total` 12,542,935,040 B） |
| Python / psutil | Python `3.12.15`（conda `pcbworld` 环境） / `psutil 7.2.2` |
| 显卡 | NVIDIA GeForce RTX 4050 Laptop GPU（6141 MiB） |

环境锁定摘要 `environment_id`（CPU 活动）：`83bc2a4654684adff6d9a2506f8e93b6e3f53ca2e7f4ca75342a11920c27802f`。5 个夹具各自的 `input_id` 与完整基线 DRC 计数见 `results.jsonl`；本机紧凑工件保存在忽略目录 `runs/pcbroutebench-v1-rebased-20270102-144312/`。

- `cpu-r6/results.jsonl` SHA-256：`b6e2c0dddbc2669126f0b813c71dfd14e6b0e5d5b67ff879ef8e6e7fc6ba6e76`
- `cpu-pairs.json` SHA-256：`ea4e633bcd17b64c573b7bdb11c70b6d6c74a5ab10d2608b5a22c929ae7ef281`
- `cuda-r6/results.jsonl` SHA-256：`434c4a69e1e6ca63c2e5683ce9ea5d272ced0a1453bca18a2f1e6014f2c60ca7`

自检证据：PNS 正式活动前 `selfcheck.py` 在 `ordinary` 副本上新增 1 条线并原生重开确认 `joined=["N0000"]`，自检文件绑定 `agent_git_head=f8e78c8e...` 与 `engine_cpp_hash=a07aa897`。`test_bench.py` 6/6 通过（含固定夹具与 `lock.json` 逐字节再生成一致、跨层/错误网几何拒绝、gpuroute 绑定篡改拒绝、进程超时与内存限额、真实原生重开加 `kicad-cli` DRC 评价通过、配对状态分母统计）。

## CPU 配对结果（每格 6 轮）

基线状态（路由前）：5 个夹具的目标网连通均为 `joined=0`（每夹具 1 个目标网）；基线 `kicad-cli` DRC 违规计数为 `ordinary`/`ordinary-block`/`bga-edge`/`bga-inner` 各 0 错误 0 警告（未连接标记 `unconnected_items=1`），`repair` 为 0 错误 2 警告（原锁定残线带来的既有提示）。

下表中“双通过数”来自未改动的 `compare.py`；耗时、RSS、线长均为各自**双通过样本的中位数**（本组恰好等于全部 6 次通过的中位数，非补零）：

| 夹具 | 双通过数 | PNS 状态 | gpuroute 状态 | PNS 耗时 s / RSS MiB / 线长 mm | gpuroute 耗时 s / RSS MiB / 线长 mm | 过孔数（两者） |
|---|---:|---|---|---|---|---|
| `ordinary` | 6 | 6 `BENCH_PASS` | 6 `BENCH_PASS` | 1.072 s / 113.9 MiB / 16.0000 | 0.719 s / 64.4 MiB / 15.5000 | 0 / 0 |
| `ordinary-block` | 6 | 6 `BENCH_PASS` | 6 `BENCH_PASS` | 1.018 s / 113.5 MiB / 16.5136 | 0.708 s / 65.3 MiB / 15.9556 | 0 / 0 |
| `bga-edge` | 6 | 6 `BENCH_PASS` | 6 `BENCH_PASS` | 1.246 s / 114.1 MiB / 9.2000 | 0.726 s / 64.6 MiB / 8.7000 | 0 / 0 |
| `bga-inner` | 0 | 6 `NO_CANDIDATE` | 6 `ENGINE_ERROR` | 不适用（无候选） | 不适用（求解解不完整） | — |
| `repair` | 6 | 6 `BENCH_PASS` | 6 `BENCH_PASS` | 0.955 s / 114.4 MiB / 8.5136 | 0.744 s / 64.8 MiB / 8.3385 | 0 / 0 |

所有 `BENCH_PASS` 样本的共同判据与原 v1 完全一致：目标网全部连通、未连接标记 0、全板 DRC 违规（错误+警告合计）为 0、原生重开的轨迹/过孔与候选完全一致、焊盘坐标集合不变；保护/既有铜未被改动（`repair` 的 `fixed` 残线在重开结果中精确存在），`new_errors` 与 `new_findings` 均为 0。四个双通过夹具的 `board_sha256` 在同一引擎 6 轮内完全稳定，PNS 与 gpuroute 之间 `board_sha256` 不同（轨迹几何不同，线长列可见差异），未把同文件或同几何冒充独立收敛。

## gpuroute CUDA 独立活动（不混入 CPU 配对）

| 夹具 | `BENCH_PASS` / 总数 | 状态分布 | 通过样本线长中位数 mm | 端到端耗时中位数 s | 显存增量 MiB |
|---|---:|---|---:|---:|---:|
| `ordinary` | 6/6 | 6 `BENCH_PASS` | 15.5000 | 1.061 | 83–95 |
| `ordinary-block` | 6/6 | 6 `BENCH_PASS` | 15.9556 | 0.985 | 85–95 |
| `bga-edge` | 6/6 | 6 `BENCH_PASS` | 8.7000 | 1.054 | 87–95 |
| `bga-inner` | 0/6 | 6 `ENGINE_ERROR` | — | — | — |
| `repair` | 6/6 | 6 `BENCH_PASS` | 8.3385 | 1.068 | 87–95 |

## 限制与不可外推项

1. **比较的是特定策略，不是引擎能力上限**。PNS 列是固定策略“每网一次顶层 `F.Cu` walkaround、不主动加孔”；gpuroute 列是单网名、单层 `F.Cu`、无过孔、固定直线边界提案（无 PNS 回退）。两边只在单层两端网直线/绕行子集重叠，`repair` 能跑通是这两个样例下导出器与提案均满足范围约束的结果，不能推广为 gpuroute 一般支持既有残线修复。
2. **耗时口径含进程启动与导出**。表中的 `wall_s` 是 `execute` 对引擎子进程的墙钟计时（含启动、读取/导出与返回），不含公共 `evaluate` 重开与 DRC；gpuroute CPU/CUDA 均在子进程里重新启动 Python 解释器，CUDA 还含 `GpuCore` 初始化，因此小单网样片上 CUDA 初始化开销大于求解收益。样本量为每格 6 次，且 PNS 后端进程在会话内有复用（`KICAD_ENGINE_REUSE` 默认开启），结果不可直接外推到大批次或长时驻留服务。
3. **显存为设备级采样**。`gpu_mem_*` 来自 `nvidia-smi` 的 `memory.used`（50 ms 轮询），不是按进程隔离的显存计数器；本轮采样时设备空闲基线为 128 MiB、每次峰值 211–223 MiB，未观察到其他 GPU 作业同时争用。若用于跨进程精确记账仍需厂商按进程 profiler。
4. **N/A、超时与缺环境不当胜负**。本轮 5 个目标夹具没有 `TIMEOUT` 或 `UNAVAILABLE`；其余非重叠夹具（背板 `bus*`）未混入本轮 PNS–gpuroute 比较，也未补跑 OrthoRoute 来凑成绩。OrthoRoute 仍只在其专用空白规则背板子集以 `EVALUATION_ONLY` 评估（此前 16 组 CPU 样本的严格重开 9/9 有新增 DRC 记录保持原结论，不因本轮单层配对改变）。
5. **不是嘉立创宿主或制造签核**。所有评价发生在 KiCad 合成板上，不涉及 LCEDA 客户端、保护铜授权写入、保存/异会话重开、SI/PI 或制造规则工单。

## 后续建议

- 把重基后的 `scripts/pcbroutebench/` 作为后续同板对比入口；若要有区分度的性能比较，增加双方合同仍重叠、但几何更复杂且非平凡绕行的多组样例（事先冻结 `lock`），保持每格多次重复与完整失败分母。
- 若要把 PNS 多层或带孔能力纳入比较，应另立“允许过孔且两端规则一致”的独立合同与评价规则，而不是放宽本轮 `check()` 里的几何范围或取消无孔约束去凑配对。
