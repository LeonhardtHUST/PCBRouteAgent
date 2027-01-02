# PCBRouteBench v1 重基（PNS 与 gpuroute 同条件配对）

本目录把找回的 PCBRouteBench v1 候选重基到当前 `lceda` 分支，保留原基准的夹具、锁文件、几何范围约束、评价公式、状态机与 CPU 配对脚本，不重造框架。

- 原包 ZIP SHA-256：`1bea10abd5dc3770a36b928b425602600543cbf32f0676f378bdcfe8cea52dc4`（找回包内基于 Agent `49a93ae6258aa9b42fe2bff5012fc4f4f405e363`）。
- 原包固定夹具与清单哈希：`fixtures-lock.json`（与原 `fixtures/lock.json` 完全一致）。
- 本机首次重基基线：`lceda` `f8e78c8ed46d19d01b246bd546307b526a35594d`（含 SimDriver 假布通修复 PR #4）。`run.py` 强制要求环境变量 `AGENT_GIT_HEAD` 为 40 位十六进制，写入 `environment.json` 并绑定 PNS 自检文件。
- 全部结果 `production_accepted=false`、`policy=BENCH_ONLY`。基准连通与 KiCad DRC 通过只限基准板合同，不是原厂宿主验收、SI/PI、制造或整板生产放行。

## 文件说明

| 文件 | 作用 |
|---|---|
| `fixtures.py` | 原样保留的 9 夹具与 `.kicad_pcb`/`.kicad_pro`/`.ORP` 生成器；直接运行 `python3 fixtures.py` 在当前目录生成 `fixtures/` 与 `lock.json` |
| `fixtures-lock.json` | 冻结的每夹具文件 SHA-256 表；运行前 `test_bench.py::test_frozen` 校验再生成结果逐字节相同 |
| `pns.py` | 固定 PNS 策略：副本上按网名顺序每网一次 `F.Cu` walkaround，只返回增量轨迹；记录失败网 |
| `controls.py` | 合成直线/绕行控制生成器，仅作合成对照，不计入引擎成绩 |
| `run.py` | 调度器：核对夹具锁、运行基线与候选、资源限额与旋转顺序、写 `environment.json` 与 `results.jsonl` |
| `evaluate.py` | 几何范围检查、原生重开核对、`kicad-cli` DRC 多重集差集与 `bench_pass` 判定 |
| `inspect_board.py` | 用原生 `kicad_rl_router`（经 `KiCadDriver`）在新进程重开候选板并导出轨迹、过孔、焊盘、焊盘组与连通网 |
| `selfcheck.py` | 原生 PNS 自检：实际在 `fixtures/ordinary` 副本布通并原生重开确认后写出绑定提交与构建哈希的 `selfcheck.json` |
| `compare.py` | 原样保留的 CPU 配对统计：只取同一次 CPU 活动内 `input_id`、`environment_id`、`repeat` 相同的双 `BENCH_PASS` 样本算中位数，并保留全部尝试状态分母 |
| `test_bench.py` | 冻结一致性、越界几何拒绝、gpuroute 输入/层/fence 绑定、超时与内存限额、真实原生重开加 DRC 评价、配对统计测试 |

## 相对原 v1 包的重基差异（全部为环境对齐，不放宽判据）

1. **重开器从 SWIG `pcbnew` 换成原生 `kicad_rl_router`**。本机没有 `_pcbnew` Python 扩展。`inspect_board.py` 改用原生 C++ 引擎在新进程重开候选板，除原 v1 的轨迹/过孔精确列表与目标连通外，还额外核对焊盘坐标集合不变（`pads changed`）。轨迹宽、端点与层、过孔跨度/孔径仍按整数 nm 与 `fixed + t` 精确比对，任何改线、删旧铜或挪孔都会触发 `native geometry drift` 失败。`repair` 的固定残线因此仍受严格保护。
2. **`kicad-cli` 版本改为按活动锁定，不伪造版本号**。原脚本写死 `10.0.8`；本机可用的 `kicad-cli` 为 Windows KiCad `10.0.7`（经 WSL 包装脚本把参数里所有 `/` 开头的路径用 `wslpath -w` 转成 Windows 路径后调用 `kicad-cli.exe`）。`run.py` 在每次活动开始时读取一次 `kicad-cli version` 并写入 `BENCH_KICAD_CLI_VERSION`，之后所有基线与候选 DRC 的 `kicad_version` 必须与该锁定值相等，否则抛错。基线与候选始终用同一版本同一命令做 DRC 差集。
3. **Windows KiCad 可访问的工作目录**。Windows `kicad-cli.exe` 无法打开 WSL `/tmp` 路径（已实测报“无法打开...进行读取”）。因此含夹具副本的工作目录放在 Windows 本地磁盘路径下（如 `/mnt/c/Users/.../AppData/Local/Temp/` 下的独立临时目录），评审后把紧凑结果拷回仓库忽略的 `runs/` 目录并删除临时目录。Linux 侧 `inspect_board.py` 与 PNS 直接读写同一位置，两边路径经 `wslpath` 指向同一文件。
4. **PNS 准入需真实自检通过**。仅设 `PNS_READY=1` 不够：`run.py` 还要求 `PNS_SELF_CHECK` 指向 `selfcheck.py` 刚写出的 JSON，且其中 `pass=true`、`agent_git_head` 等于当前 `AGENT_GIT_HEAD`、`engine_cpp_hash` 等于当前 `PCBWORLD_KICAD_RL_BUILD_DIR` 构建戳、`pcbworld_root` 等于当前 `PCBWORLD_ROOT`。原生构建来源校验保持严格开启（未设置 `PCBWORLD_ENGINE_ALLOW_MISMATCH`；使用与 `modules/pcbworld-engine` C++ 内容哈希 `a07aa897` 一致的构建目录）。
5. **gpuroute 入口与 CUDA 显存记录**。gpuroute 通过 PATH 上的 `routeagent-gpuroute-propose` 调用（`route_agent.engines.gpuroute.cli`），输出提案 `backend` 字段必须与请求 `b` 完全一致并通过 `frozen_input_sha256`/`stack`/`fence_nm` 绑定（`normalize` 强制核对）。对 `cuda`/`gpu` 请求，`run.py` 在启动前和运行中（`nvidia-smi -lms 50`）采样设备 `memory.used`，记录 `gpu_mem_idle_before_mib`、`gpu_mem_peak_mib` 和 `vram_bytes`，并在 `vram_scope` 明确这是设备级峰值、非进程独占显存。CPU 与 CUDA 分两次独立活动运行，`compare.py` 只聚合 `backend_requested='cpu'` 的活动，绝不把 GPU 记录混入 CPU 配对。
6. **OrthoRoute 不在本 runner 内混跑**。`command()` 对 `orthoroute` 直接抛错，避免把专用整板空白背板子集与单层/单网合同混在一起；OrthoRoute 仍按其独立文档做 `EVALUATION_ONLY` 子集评估。只含 PNS/gpuroute 重叠合同的夹具（`ordinary`、`ordinary-block`、`bga-edge`、`bga-inner`、`repair`）进入配对；其他夹具或后端按原规则标 `NOT_APPLICABLE` 或 `UNAVAILABLE`，不作胜负。

## 运行方法（与首次本机重基相同的步骤）

前置依赖：Python 3.12 环境（含 `psutil==7.2.2`，并能导入 `route_agent` 与 `pcb_world`）、原生构建目录（含 `pcbnew/python/rl/kicad_rl_router.so`）、与构建 `ENGINE_CPP_HASH` 匹配的 `PCBWORLD_ENGINE_HOME`、PATH 上的 `routeagent-gpuroute-propose` 和 `kicad-cli`（及其正确路径转换）。gpuroute 测试版本为 `0.4.8`。

```bash
# 在临时工作目录准备扁平 bench 目录并再生成夹具
BENCH=/path/to/bench-work/bench
mkdir -p "$BENCH/fixtures" /path/to/bench-work/bin
cp scripts/pcbroutebench/{run.py,evaluate.py,pns.py,controls.py,fixtures.py,compare.py,smoke.py,inspect_board.py,selfcheck.py,test_bench.py} "$BENCH/"
cp scripts/pcbroutebench/fixtures-lock.json "$BENCH/fixtures-lock.json"
python3 - "$BENCH" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import fixtures
fixtures.build(Path(sys.argv[1]) / "fixtures")
PY

export AGENT_GIT_HEAD="$(git -C /path/to/PCBRouteAgent rev-parse HEAD)"
export PCBWORLD_ROOT=/path/to/lceda-connect/modules/pcbworld
export PCBWORLD_ENGINE_HOME=/path/to/lceda-connect/modules/pcbworld-engine
export PCBWORLD_KICAD_RL_BUILD_DIR=/path/to/matching/build_rl
export PYTHONPATH="/path/to/PCBRouteAgent:$PCBWORLD_ROOT:/path/to/gpuroute/site:$PCBWORLD_KICAD_RL_BUILD_DIR/pcbnew/python/rl"
export PATH="/path/to/bench-work/bin:$PATH"

cd "$BENCH"
python -B -m unittest -v test_bench
python -B selfcheck.py /path/to/bench-work/selfcheck.json
export PNS_READY=1 PNS_SELF_CHECK=/path/to/bench-work/selfcheck.json

# 同条件 CPU 配对：5 个重叠夹具，每引擎每夹具 6 轮，逐轮旋转启动顺序
python -B run.py /path/to/bench-work/cpu-r6 --backend cpu --engines pns gpuroute \
  --cases ordinary ordinary-block bga-edge bga-inner repair --repeat 6
python -B compare.py /path/to/bench-work/cpu-r6/results.jsonl > /path/to/bench-work/cpu-pairs.json

# 独立的 gpuroute CUDA 活动（单独评估后端与显存，不混入 CPU 配对）
CUDA_VISIBLE_DEVICES=0 python -B run.py /path/to/bench-work/cuda-r6 --backend cuda --engines gpuroute \
  --cases ordinary ordinary-block bga-edge bga-inner repair --repeat 6
```

## 读数纪律

- 先读 `by_engine` 里的完整状态分布（`BENCH_PASS`、`REJECTED`、`NO_CANDIDATE`、`ENGINE_ERROR`、`TIMEOUT`、`UNAVAILABLE`、`NOT_APPLICABLE`），再看 `paired_median_*`。双通过中位数只统计双方都通过的轮次，有幸存者偏差。
- PNS 列为特定固定策略（每网一次 `F.Cu` walkaround、无过孔主动策略）的表现，不代表 PNS 多层能力上限。gpuroute 是单网名、首个允许层、无过孔、固定范围直线提案，无 PNS 回退。任何引擎不可用或未运行均记 `UNAVAILABLE` 或 `NOT_RUN`，不补零也不当对手胜利。
- 首轮实测数值、回执与局限见[重基与配对报告](../../docs/pcbroutebench-v1-rebase-2027-01-02.md)（首次提交时的固定报告）。
