# 本地开发与验证

本仓使用 Python 3.12+、unittest 和 Ruff。Node 与 pnpm 只用于开发提交规范。以下命令在仓库根目录执行。

## 初始化

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
pnpm install --frozen-lockfile --ignore-scripts
git config --get core.hooksPath
```

也可用 `uv venv --python 3.12` 和 `uv pip install -e '.[test]'` 创建环境。若没有自定义钩子，运行 `pnpm run hooks:install` 把当前仓库的 core.hooksPath 设为 .githooks。已有钩子时先检查并合并调用。该 Git 配置影响本地所有分支，切到没有 .githooks 的分支时该目录不会提供钩子。需要撤销时恢复原值，原来未设置则用 `git config --local --unset core.hooksPath`。

[commitlint 配置](../commitlint.config.mjs) 从 lceda-connect 导入，采用 Conventional Commits。简述至少含一个汉字，最多 50 字，末尾不用句号、分号。可先执行 `echo 'feat(lceda): 增加离线校验' | pnpm exec commitlint`。

## 共用验证入口

| 命令 | 依赖与证据 |
|---|---|
| `python scripts/verify.py core` | Ruff、模拟引擎、Allegro 替身、打包与 LCEDA 契约测试。可在没有 PCBWorld 的环境运行 |
| `python scripts/verify.py full` | 要求 PCBWorld Python 源码和 KiCad 测试替身可导入。运行 Ruff 和 unittest 全量发现。CI 单独检出固定上游版本，本机可分别指定上游和 LCEDA 两种源码 |
| `python scripts/verify.py live` | 真实本地 IPC，在临时副本上运行 PCBWorld 的 simple_routing_board 样板 NET1，校验握手、重开和新增铜，结束后清理。仅连接本机路由引擎，不启动嘉立创 |

退出码 0 表示所选检查完成，跳过项由 unittest 单列。CI 运行 core 和 full。新增不依赖 PCBWorld 的 `test_lceda*.py` 会自动加入 core，其他核心测试模块在脚本 CORE 清单登记。针对单个失败用例可以直接使用 `python -m unittest -v route_agent.tests.test_lceda_runner`。

## 选择外置引擎

```bash
export PCBWORLD_ROOT="$(realpath ../PCBWorld-LCEDA)"
export PCBWORLD_ENGINE_HOME="$(realpath ../PCBWorld-Engine-LCEDA)"
export PCBWORLD_KICAD_RL_BUILD_DIR="$PCBWORLD_ROOT/build_rl/cache19"
unset PCBWORLD_KICAD_RL_MODULE_DIR PCBWORLD_ENGINE_ALLOW_MISMATCH
python scripts/verify.py full
python scripts/verify.py live
```

cache19 是本次联调的已有构建示例。实际填写包含 pcbnew/python/rl 的构建根目录。按 PCBWorld-LCEDA 的 docs/LCEDA_ENGINE_INTEGRATION.md 准备配对构建。无 gitlink 的分支需自行指定 PCBWORLD_ROOT，避免加载其他环境的同名包。出现模块来源或摘要错误时检查路径、构建和服务端版本。若构建链接 Conda 的 libssl 而系统 libcrypto 版本较旧，可在激活对应构建环境后单次使用 `LD_LIBRARY_PATH="$CONDA_PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" python scripts/verify.py live`。IPC 需要可用的本机 Unix 套接字。

## 两个独立的离线入口

```bash
routeagent-lceda check-request runs/job/request.json
routeagent-lceda workboard runs/input/board.kicad_pcb \
  --pro runs/input/board.kicad_pro --net SDA --out runs/attempt-1
```

- **checked** 只表示 v1 请求和输入文件通过校验。字段见[交接文档](../doc/lceda/PCBRouteAgent.md)。sourceDigest 使用 .epcb2 原始字节的小写 SHA-256 十六进制值，路径相对请求文件目录。快照须为 UTF-8 JSON 对象。拒绝数字网名、多网、链接、目录逃逸和摘要变化。该入口没有解析板内 UUID 或校验宿主几何。
- **offline** 表示已对单独提供的双层 KiCad 工作板执行无模型单网布线。输出目录必须尚不存在。输入副本、bench.log、bench_report.json、routed.kicad_pcb、routed.kicad_pro 和 offline.json 均为本机私有工件。只接受既有线孔几何保留、仅目标网新增铜、目标网布通、非目标网络飞线数量和焊盘组数不变、评分无规则及角度错误的结果。这一阶段采用严格几何比较，等价拆段也可能被拒绝。
- **rejected** 表示运行失败。检查退出码和原因，保留失败目录排查，下次使用新目录。中途产生的工作板不表示成功。

两个入口没有自动串联。后续须由 PCBWorld-LCEDA 提供精确选板、严格转换及增量复核，再由 lceda-connect 在副本中完成宿主验收。当前命令均不生成可写入的 plan。
