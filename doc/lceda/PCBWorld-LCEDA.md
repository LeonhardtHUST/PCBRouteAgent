# PCBWorld-LCEDA 开发需求 · 可信转换与增量布线计划

## 二十层联合验证

集成分支 `integration/pcbrouteagent-multinet` 已提交至 `462a613`。转换器保存物理铜序、铜厚和介质参数，绑定电气与 HDI 选项，逐项重开复核新增孔径与孔跨。旧版无孔贴片焊盘只有在源与快照均无孔、孔偏移为零时才接受空孔角度。原 `lceda-fix` 工作树独立保留。详见[验收数据与复算步骤](../../docs/lceda-20l.md)。下文保留各阶段记录。

## 复杂工程本地集成

本地 `integration/pcbrouteagent-multinet` 分支已合入双内层、多网及复杂工程转换修订。已针对真实 Smart Home 工程支持有效 ticket 日志、独立 NPTH、原圆孔偏移、精确纳米网格和原始轨迹间距复算。本地集成提交 `3f48b91` 已支持双层及十二层 32 网真实工作板的离线求解和最终宿主回执复算，具名孔跨层及指定内层复核通过。新增[复杂工程补丁](patches/PCBWorld-LCEDA-complex.patch)，以多网补丁为基线，联调证据见[规模化记录](../../docs/lceda-scale-acceptance.md)。

## 多网增量交接

在上一篇双内层补丁基础上，请审核[多网转换器补丁](patches/PCBWorld-LCEDA-multinet.patch)。新增 `netRoutes` 有序逐网授权，逐网选择合法焊盘、层与孔规则，保留其他网络连通性状态及全部基线铜。最终 `extract_delta` 对各网分别核实许可、线孔和连通性，并复核累计增量。2、4、6、8、10、12 层真实三网副本均通过独立增量复算与宿主验收。测试记录及邻仓补丁状态见[多网验收记录](../../docs/lceda-multinet-acceptance.md)。

## 双内层冻结协议补丁

本轮提供[转换器补丁](patches/PCBWorld-LCEDA.patch)，在源规则与宿主快照严格一致时授权有序两个内层及三条具名孔规则，保留自动布线层证据。四层至十二层偶数层 Agent 真实工程副本的写入、诊断重载、独立重开及工作板复算已经通过。请按仓库职责审核合入，详细实测见[新一轮多层报告](../../docs/lceda-via-chain-acceptance.md)。

## 四层和六层实测后的待办

本地 `b0064b8` 已支持 `prepare_board`、`extract_delta` 和三孔链。用模拟双内层许可及真实 IPC 重算四层、六层，均得到 6 段线与 3 个具名孔。实机开板会重置自动层设置。请与 lceda-connect 协调显式授权两个内层的请求字段，在不改动 `AUTO_ROUTER` 的前提下冻结原始与实际许可，按物理层序核对两条内层走线、盲孔和埋孔端点、规则及连通性。单内层 `manualLayer` 的现有语义应保留。拒绝层重复、平面、锁层、规则不连续及请求和重放不一致。见[多层联调记录](../../docs/lceda-multilayer-acceptance.md)。以下保留初始调研。

## 初始调研

**目标**　为 PCBRouteAgent 提供两个可独立测试的 Python 接口。一个把指定嘉立创 PCB 转换成保留已有铜的 KiCad 工作板，另一个从布线前后工作板提取经验证的新增铜。由 lceda-connect 执行宿主写入。

调研基线为 PCBRouteAgent `origin/multi-engine@e632d8a`、lceda-connect `925f319`、PCBWorld-LCEDA `66a79f2`、PCBWorld-Engine-LCEDA `93c65b3`。调研包含本地未提交内容，提交号仅作定位。以下为开发建议，尚未完成四仓联调。文中源码路径相对于本仓库。

## P0 开发任务

### 1. 精确绑定目标板

`pcb_world/lceda/eprj3.py` 的 `_find_epcb2` 默认选首个候选文件，`load_project` 遇到多个 PCB 文档会取最后一个。建议新增严格入口 `prepare_board(request, output_dir)`，核对指定文件摘要、内部 PCB UUID 和宿主基线。找不到或匹配多份时拒绝，保留原通用入口的兼容性。

### 2. 提供可信的工作板

- 复用 `pcb_world/lceda/to_kicad.py:convert(..., strip_copper=False)` 生成 .kicad_pcb、.kicad_pro、.geometry.json，附源身份、映射、警告及规则回退报告。
- `_coverage` 目前会无条件把铺铜和 REGION 禁布区列为未验证。结合源记录和宿主快照证明缺失后才可消除该项。实际存在且未建模的障碍须拒绝，禁止用 `reconcile.py` 的 `allow_partial` 放行写回。
- 对账板框、焊盘身份和几何、网络、既有线孔、物理层序、线宽、间距及过孔规则。对影响布线的规则回退、未知跨度、铜弧和盲埋孔在有损转换前拒绝，尤其防止特殊孔被当作通孔。
- 对生成的工作板做引擎回读，核对宿主基线。保存未布线工作板作为独立的差异计算基准。

### 3. 生成并独立复核增量

建议新增 `extract_delta(baseline, routed, mapping, nets)`，供首次求解和离线证据复核复用。返回计划、保护铜检查、连通性及差异报告。复核应能从冻结文件重建结果，无需重新调用 Agent 求解。

1. 参考 `tools/lceda/route_p0.py:payload_from_engine` 查询铜弧、走线和孔。该函数导出全量铜，直接追加会重复已有图元。
2. 规范线段方向、单位、精度和层号。按网络、层、线宽、端点及孔位、孔径、盘径、跨层比较，保留重复计数。首轮对无法证明等价的拆分、合并或移动拒绝放行。
3. 拒绝删除或改变已有铜、非目标网络变化、重复和重叠新增铜、未布通及新增违规。按 `pcb_world/lceda/writeback.py` 的坐标约定从 mm 转 mil，反转 Y，按物理层映射转换层 ID。保存舍入容差和往返误差。
4. 仅交付新增直线和普通通孔。不得直接改写原工程。为 lceda-connect 提供离线复核入口、依赖版本和测试样本。

## 验收与后续

- 正例覆盖双层单网、既有保护铜、跨层通孔、负坐标和反向端点。冻结样板经转换、保存重开、提取和离线复算得到一致计划。空差异可用于转换自测，不可作为目标网布通的证据。
- 反例覆盖多文件错选、同容器多文档歧义、遗漏铺铜或禁布区、规则回退、Y 轴或层号错误、重复铜、已有铜移动、孔跨度不明及非目标改动。
- 依据 `docs/LCEDA_ENGINE_INTEGRATION.md` 和 `tools/setup/verify_engine_pair.sh` 验证外置引擎。双层通过后再扩展 4/6 层。已有六层 FastRoute 验收不能替代本链路测试。

## 跨仓接口提案 v1

首轮使用双层板、单个有飞线的网络、直线和普通通孔。由 lceda-connect 在私有任务目录冻结输入，调用独立的 PCBRouteAgent 进程。Agent 在自己的 Python 环境中调用 PCBWorld-LCEDA 完成转换和增量提取，通过 PCBWorld 调用独立 PNS 引擎。只有 lceda-connect 操作嘉立创工程副本。

| 交接 | 约定 |
|---|---|
| 控制器 → Agent | `request.json` 包含 `schemaVersion=1`、`runId`、`boardUuid`、`nets`、`sourceDigest`、`sourcePath`、`snapshotPath`。后两者指向任务目录内的目标 .epcb2 和宿主基线 JSON |
| Agent → PCBWorld-LCEDA | 传入上述身份、目标网络、输入文件与独立输出目录。转换时保留已有铜，输出工作板、规则文件、几何映射和对账报告 |
| Agent → 控制器 | `result.json` 回显版本、任务、板、网络和基线摘要。成功返回 `status=planned`、`plan` 和证据清单，失败返回 `status=rejected` 和原因，禁止附带可执行计划 |
| 控制器 → 嘉立创 | 重验身份、基线和计划后仅写副本。仅宿主完成保存、独立重开及验收后可报告 `verified` |

建议 `sourceDigest` 使用冻结的 .epcb2 原始字节的 SHA-256，宿主快照摘要、规则文件摘要、求解配置、构建身份和输出摘要另存证据清单。写前另查工程和编辑器状态漂移。任务路径相对任务目录解析，跨平台调用需先约定目录映射。

沿用现有双层板计划格式。以下仅示意字段，坐标与尺寸单位为 mil，图层使用嘉立创物理层 ID。证据字段放在 `plan` 外。

```json
{
  "unit": "mil",
  "lines": [
    {"net": "SDA", "layer": 1, "x1": 100, "y1": 100, "x2": 200, "y2": 100, "width": 6}
  ],
  "vias": [
    {"net": "SDA", "x": 200, "y": 100, "diameter": 24, "drill": 12, "layers": [1, 2]}
  ]
}
```

线和孔各最多 1024 个，图元网络集合须恰好等于请求集合。示例不代表已布通的板。建议三仓共用一份成功样本和一组拒绝样本，联调前锁定协议版本。
