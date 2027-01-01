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
| `python scripts/verify.py exchange` | 使用 Connect 的 World 样本和隔离入口验证单网计划、多网回溯、独立复算、控制器恢复及篡改拒绝。需要配套的原生构建 |

退出码 0 表示所选检查完成，跳过项由 unittest 单列。CI 运行 core 和 full。新增不依赖 PCBWorld 的 `test_lceda*.py` 会自动加入 core，其他核心测试模块在脚本 CORE 清单登记。针对单个失败用例可以直接使用 `python -m unittest -v route_agent.tests.test_lceda_runner`。

## 配对 World 和 Engine

Agent 的基础 wheel 能列出接口和运行离线物理评估。启动原生驱动时，World 还要导入 Gymnasium。开发环境的 `.[test]` 已包含它。精简环境可从源码安装 `python -m pip install -e '.[kicad]'`，也可安装配对 wheel，例如 `python -m pip install './pcbrouteagent-0.2.0-py3-none-any.whl[kicad]'`。仍需下列 World 源码、独立 Engine、匹配构建及其运行库。用 `live` 核对进程握手和路由，使用 Connect 时再运行 `exchange`。

```bash
export LCEDA_CONNECT_ROOT="$(realpath ../lceda-connect)"
export PCBWORLD_ROOT="$LCEDA_CONNECT_ROOT/modules/pcbworld"
export PCBWORLD_ENGINE_HOME="$LCEDA_CONNECT_ROOT/modules/pcbworld-engine"
export PCBWORLD_KICAD_RL_BUILD_DIR="$PCBWORLD_ROOT/build_rl"
export KICAD_ENGINE_IPC=1
unset PCBWORLD_KICAD_RL_MODULE_DIR PCBWORLD_ENGINE_ALLOW_MISMATCH
python scripts/verify.py full
python scripts/verify.py live
```

默认使用相邻 lceda-connect 的两个模块。选择其他工作树时设置 `LCEDA_CONNECT_ROOT`，显式设置的 `PCBWORLD_ROOT` 和 `PCBWORLD_ENGINE_HOME` 优先。构建目录须含 `pcbnew/python/rl`。已有配对构建可独立指定位置，仍需校验来源和 IPC 模块身份。Connect 端可用同一解释器运行 `python "$LCEDA_CONNECT_ROOT/scripts/verify-pcbworld.py" --agent "$PWD"`。

保留旧的分仓部署时，显式指定两份配套工作树和已核实的构建。下面的 `cache19` 是 RF24 联调使用的构建示例。控制器另用 `LCEDA_CONNECT_ROOT` 指向含配套入口的版本。

```bash
export PCBWORLD_ROOT="$(realpath ../PCBWorld-LCEDA)"
export PCBWORLD_ENGINE_HOME="$(realpath ../PCBWorld-Engine-LCEDA)"
export PCBWORLD_KICAD_RL_BUILD_DIR="$PCBWORLD_ROOT/build_rl/cache19"
python scripts/verify.py full
python scripts/verify.py live
python scripts/verify.py exchange
```

出现模块来源或摘要错误时检查路径、构建和服务端版本。若构建链接 Conda 的 libssl 而系统 libcrypto 版本较旧，可在激活对应构建环境后单次使用 `LD_LIBRARY_PATH="$CONDA_PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" python scripts/verify.py live`。IPC 需要可用的本机 Unix 套接字。

## 分步诊断

```bash
routeagent-lceda check-request runs/job/request.json
routeagent-lceda workboard runs/input/board.kicad_pcb \
  --pro runs/input/board.kicad_pro --net SDA --out runs/attempt-1
```

- **checked** 只表示 v1 请求和输入文件通过校验。字段见[交接文档](../doc/lceda/PCBRouteAgent.md)。sourceDigest 使用 .epcb2 原始字节的小写 SHA-256 十六进制值，路径相对请求文件目录。快照须为 UTF-8 JSON 对象。拒绝数字网名、无有效逐网授权的多网请求、链接、目录逃逸和摘要变化。该入口没有解析板内 UUID 或校验宿主几何。
- **offline** 表示已对单独提供的双层 KiCad 工作板执行无模型单网布线。输出目录必须尚不存在。输入副本、bench.log、bench_report.json、routed.kicad_pcb、routed.kicad_pro 和 offline.json 均为本机私有工件。只接受既有线孔几何保留、仅目标网新增铜、目标网布通、非目标网络飞线数量和焊盘组数不变、评分无规则及角度错误的结果。这一阶段采用严格几何比较，等价拆段也可能被拒绝。
- **rejected** 表示运行失败。检查退出码和原因，保留失败目录排查，下次使用新目录。中途产生的工作板不表示成功。

## 从冻结请求生成计划并复算

[多网回溯与电气反馈](lceda-candidate.md)说明如何比较完整候选、解释拥塞回退和复验 20 层试片。

在完成上面的引擎配对后运行以下命令。样本随 World 的 v1 接口提供。请在私有目录中保留输入和输出，生成计划时选择全新的输出目录。

```bash
sample="$PCBWORLD_ROOT/tests/lceda/fixtures/agent-v1"
routeagent-lceda plan "$sample/request.json" --out runs/sda-1
routeagent-lceda verify-plan "$sample/request.json" --run runs/sda-1
```

1. `plan` 调用 `pcb_world.lceda.prepare_board`，绑定原始请求、源摘要和归一化快照摘要。转换器核对板 UUID、叠层、焊盘、障碍及规则，生成 `conversion/baseline` 和 `conversion/work`。只能使用真实归一化快照，禁止用空集合代替未采集的障碍。
2. Agent 在 `routing/` 内执行 workboard，PCBWorld 的 `extract_delta` 在冻结规则下重开前后板。两份报告的目标网络、构建身份、文件摘要和新增铜数量须一致。成功才发布 `delta.json`，包含 plan 和 report，标准输出状态为 `planned`。
3. `verify-plan` 使用原始可信请求在临时目录重新转换，独立核对已存板和项目摘要，复算并比较增量及报告。它不运行求解器、不改原任务，成功返回 `recomputed`。报告绑定实际引擎路径和构建，请使用同一环境。若输入与结果都来自不可信来源，摘要本身无法证明来源。

最小 v1 回归样本覆盖双层单网直线和普通通孔。冻结 SDA 样本应新增一条 500 mil 长、6 mil 宽的顶层线，保留 GND 线孔各一个。目标飞线从 1 降至 0，焊盘组从 2 降至 1。引擎 DRC 从 3 项降至 2 项，剩余两项为既有 GND 警告。

## 与 lceda-connect 联调

```bash
export LCEDA_ROUTING_AGENT_PYTHON="$PWD/.venv/bin/python"
export LCEDA_ROUTING_AGENT_ENTRY="$LCEDA_CONNECT_ROOT/integrations/pcbworld-m1/agent_entry.py"
python scripts/verify.py exchange
```

`exchange` 先核对样本的期望计划和独立复算，再用双层三网交叉算例验证能否跳过无关网、改选阻塞通道的前网候选，最后运行控制器的 `test_agent_integration.Integration.test_offline`。该测试使用模拟编辑器采样和真实 IPC 求解，包含篡改工作板后拒绝恢复。它使用当前解释器并检查隔离模式加载的是本仓可编辑安装。控制器实际部署时保留虚拟环境解释器路径，避免将符号链接展开成系统 Python。

控制器使用随包的 `agent_entry.py`，以 `python -I` 导入本仓 `load_request` 和 `run_workboard`。控制器冻结 config，由适配器生成证据及 result.json 交接数据。独立 `plan` 命令只输出离线计划，无权代替控制器的预检与授权。对同结构的控制器 agent 目录可用 `verify-plan` 复算 delta，控制器回执和实际宿主恢复仍由 lceda-connect 核验。

`route_agent/integrations/lceda/world_api.py` 延迟加载 `pcb_world.lceda`。声明 `LCEDA_API_VERSION=1` 的部署必须提供九个公开函数，包括 `landing_options`。只对未声明版本的旧部署采用原有导入路径。版本未知、缺少接口或依赖加载失败会终止本次调用。

外部依赖按接口确认。World 需含 `prepare_board`、`extract_delta`、`KiCadEngine.ipc_module_identity()` 与 agent-v1 样本。Engine 需提供带模块身份和铜弧查询的协议 2 引擎。lceda-connect 需含 agent_entry、agent_evidence 和上述联调测试。仅完成离线检查时不能报告嘉立创宿主已验收。

## 三仓候选复验

[三仓布线联调](lceda-candidate.md)记录上游逻辑包、Connect 工程回执和 Agent 候选的复验方法，以及 11 网保护铜样本的版本差异。

## 多层 LCEDA 请求

对已授权目标层的 2 至 20 层偶数信号板，使用冻结请求和 World 的 `route_prepared` 接口。单独的 `workboard` 缺少 LCEDA 物理层号和规则，继续限于双层。单网路径处理两个焊盘之间尚无走线的网络，多网任务按下文的有序授权执行。

```bash
routeagent-lceda plan job/request.json --out job/attempt --via-layer 15
routeagent-lceda verify-plan job/request.json --run job/attempt --via-layer 15
```

`--via-layer` 使用 LCEDA 铜层 ID，要求计划确实含有该层走线。未指定时由求解器选择直连或异面过孔。默认采用通孔。若工程定义了顶层至 15 层的 TopInner1 盲孔，可在两条命令同时增加 `--blind-rule TopInner1`。验收会按原始规则核对孔名、孔跨度及新增铜，保留已有线孔和角度检查。两个参数只约束本次调用，复算指定意图时请传入相同选项。宿主写入和最终 DRC 仍由 lceda-connect 负责。

可选请求字段 `manualLayer` 只允许一个 15 至 46 的整数，用于明确指定人工布线内层。生成和复算时必须传入与该字段相同的 `--via-layer`，并由转换器检查该层确实存在且可用。单独传入 CLI 选项不会扩展自动布线范围。

### 两个内层之间换层

World 提供 `route_prepared(..., via_chain=...)` 时，可显式指定入口盲孔、中间埋孔、出口盲孔的规则名。下例要求六层板的两个目标内层 15、18 在采集前均已获自动布线许可。四层样板可将两处 `Inner4` 替换为 `Inner2`，实际名称以工程为准。该路径用于分开的三个孔位，不支持叠孔。

```bash
chain=(TopInner1 Inner1Inner4 TopInner4)
routeagent-lceda plan job/request.json --out job/chain --via-chain "${chain[@]}"
routeagent-lceda verify-plan job/request.json --run job/chain --via-chain "${chain[@]}"
```

这两条离线命令的 `--via-chain` 与 `manualLayer`、`--via-layer`、`--blind-rule` 互斥。复验从原始请求重建基线，检查三条规则、两个内层上线段端点到孔位的连通性、实际层序及 `offline.json` 中的规则顺序。交换计划记录孔的两个端点，控制器的 `plan.json` 列出孔穿过的全部铜层。

### 生成供本地控制器预览的三孔入口

若控制器和转换器已应用[跨仓联调补丁](../doc/lceda/patches/README.md)，优先使用 bundled Agent 及冻结双内层请求。控制器预览参数为 `--manual-layers 15 18 --via-chain TopInner1 Inner1Inner4 TopInner4`。请求同时携带 `manualLayers` 和 `viaChain`，绑定两条内层授权与三孔顺序。独立 `plan` 和 `verify-plan` 会使用请求里的规则，重复指定相同 `--via-chain` 也是有效的，混用单内层参数会被拒绝。复核宿主时可以直接读取这两项冻结意图。

用于验收的文件夹工程可从已经验证的历史 Blink 副本派生。生成器会再次调用控制器恢复历史回执，并对照原始铜线及其他布局规则。实际执行前设置可信的本地 lceda-connect checkout 和配套采集器。

```bash
python -I -B scripts/prepare_lceda_acceptance.py \
  --connect-root "$LCEDA_CONNECT_ROOT" --layers 12 --output runs/lceda/source-twelve
```

以下外部入口的调用方式保留给尚未支持双内层参数的控制器和确实已在自动布线规则中启用两条内层的工程。

`lceda-connect@91d84b7` 的标准入口支持一个指定内层和一个盲孔规则。三孔联调用其外部 Python 入口，只处理无冻结覆铜、无 `manualLayer` 的单网请求。使用可信的控制器目录、已安装本仓的解释器和显式指定的 IPC 构建。在控制器目录外生成新的入口。

```bash
mkdir -p runs/lceda
controller="$LCEDA_CONNECT_ROOT/integrations/pcbworld-m1/project_route.py"
python -I -B -m route_agent.integrations.lceda.chain_entry \
  --controller "$controller" --via-chain TopInner1 Inner1Inner4 TopInner4 \
  --out runs/lceda/six-entry.py
```

预览时给控制器传 `--engine pcbrouteagent --agent-python "$VIRTUAL_ENV/bin/python" --agent-entry "$PWD/runs/lceda/six-entry.py" --via-layer 15`。这里的 `--via-layer` 由控制器核对入口内层。入口将三条规则单独交给 PCBWorld，并在发布计划前调用控制器的 `workboards` 核对工作板。生成脚本绑定控制器 Python 源码、规则、引擎路径和摘要，预览再绑定脚本摘要。请在相同的可信安装环境执行。变更配置需重新生成并预览，禁止直接改写冻结任务或将任务目录作为模块搜索路径。

对已经由控制器验收的三孔任务，复核命令 `python -m route_agent.integrations.lceda.host` 还需传入相同的 `--via-chain`。控制器未通过或只取得诊断性重开时，本仓继续返回 `unverified`。

## 真实工程副本复核

[20 层与电气仿真记录](lceda-20l.md)给出了早期四仓基线、手动内层和 HDI 约束、测试板准备、SI/PDN 复算与输出解释。早期补丁供历史对照，联调应使用已包含配套改动的工作树。

[三仓工程边界](lceda-boundaries.md)列出单项变更的责任仓及交接次序。原生副本的离线修复、回流孔、器件模型及差量验证见[自动规划与实板结果](lceda-reference-repair.md)。

[差分对联合修复与回流孔写入](lceda-pair.md)给出双线补偿、共用回流孔、有限参考面三维求解与局部电源铜评估的复算命令。更新 PCBWorld 原生几何读取器时同步 `scripts/lceda_shared_geometry.py`，在设置和未设置 `PCBWORLD_ROOT` 的环境分别运行 `python -m unittest route_agent.tests.test_lceda_shared_geometry`。射频与电源求解使用基准环境，先核对当前程序和输入文件摘要。

[恒间距与电气反馈](lceda-optimization.md)记录 RF21 至 RF24 的多目标选优、实铺避空引起的重规划、失败电极和复算方法。RF24 之后的同一换层对、分次写入、实板对账及厂商模型复算见[换层差分对](lceda-transition.md)。

[阻抗标定与重铺复核](lceda-repour.md)说明如何启用实铺参考面和回流约束，如何用同一次独立重开的板复算逐网曲线、三维回流和器件负载。


复杂工程的可控目标切线与离线容量试验使用 `scripts/prepare_lceda_scale_copy.py` 、`scripts/prepare_lceda_stack_scale.py` 和 `scripts/lceda_capacity_probe.py`。切线脚本根据实际源文件摘要及逐项确认的目标铜记录创建独立工程副本，复核其它活动记录及文件完整性。叠层脚本检查 4–20 层信号栈、总物理厚度、授权切线及具名孔路径。容量脚本为规则及容量探针。若真实原厂独立开板对同网同层 T 形连接执行几何等价拆线，可使用 `scripts/normalize_lceda_t_node.py` 对两份真实冻结采样和新派生源进行严格覆盖证明，得到新源文件清单及新的预览授权。原生导入、精确源规则及真实规模化回执见[复杂工程联调记录](lceda-scale-acceptance.md)。

多网工作使用配对的 PCBWorld 和控制器集成分支，冻结请求的 `netRoutes` 与 `nets` 顺序一致。将多网请求交给原有 `plan`、`verify-plan` 命令，它们从内含的逐网设置读取布线意图。控制器 CLI 的 `--net-routes` 传递 JSON 数组，例子针对六层的三网样板。

```bash
routes='[{"net":"GND"},{"net":"LED_X","manualLayers":[15,18],"viaChain":["TopInner1","Inner1Inner4","TopInner4"]},{"net":"V_LED","manualLayer":16}]'
# 在 routing project 预览和确认时传相同参数
# --nets GND,LED_X,V_LED --net-routes "$routes"
python -I -B scripts/prepare_lceda_acceptance.py \
  --connect-root "$LCEDA_CONNECT_ROOT" --layers 6 --multinet --all-targets \
  --output runs/lceda/source-six-multinet
```

当前联合计划使用同一工作板按序求解各网络。每步只允许新增目标铜，独立保存重开保护其他网络与已有铜，最终需通过全目标增量复算。针对实测客户端忽略小于 0.1 mil 的极短新增线，候选板内只在能够证明原铜、目标连接、角度和 DRC 保持时移除这些新增线。异层铜锚点近重合时采用外置通孔与两面的实际扇出线，消除宿主连接歧义。候选无法通过则整个计划拒绝。参见[多网真机验收记录](lceda-multinet-acceptance.md)。

2、4、6、8、10、12 层的 Blink 派生样板均已完成三网写入、原铜保护、自动落盘、独立重开及全板零飞线、零 DRC 验收。四层以上覆盖指定内层与具名盲埋孔。具体回执见[多网验收记录](lceda-multinet-acceptance.md)，历史单网对照见[双层记录](lceda-host-acceptance.md)和[多层记录](lceda-multilayer-acceptance.md)。

`route_agent.integrations.lceda.host` 需要完整控制器归档和预检源文件。控制器返回 `disk-changed` 时，说明磁盘与初始文件不同且缺少完整验收。保留现场，禁止重发写入或保存。单凭工作板或独立重开后 DRC 清零无法补齐写后证据。
