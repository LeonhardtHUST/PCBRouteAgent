# 用时延筛选盲孔参考铜修复范围

**验收范围**　本页记录 20 层 HDI 工程副本的离线选优和原厂检查。试片由 blink 工程衍生，PCB 标识为 `2014c469efa64a1b`。它与原生 20 层 RFSoC 板分开验收。两者均缺同版实物标定。

## 规划规则

[范围搜索](../route_agent/integrations/lceda/patch_search.py)从[参考铜修复](lceda-hdi-robust.md)的合法窗口生成组合。窗口按参考层、盲孔位置和方向分组，只取完整窗口。同层的不同孔可分别选择。默认最多比较 16 个组合，超出预算直接报告，避免截断搜索后误称找到了最优解。

1. 对每个子集重建几何，复算信号投影缺口和新增接地铜并集。缺口按平端铜带计算，新增面积用圆端多边形近似，扣除与原铜或相邻线重叠的面积。
2. 比较相同计划、报告、端口、激励、频率和网格的全波结果。逐网格、逐频点计算 `−unwrap(arg S21)/(2πf)`，取最大相位时延。频带需从已知无整周歧义的低频开始。这项指标不代表群时延、眼图或传播时延实测。
3. 按原始网络的 `maxDelayPs` 剔除超预算方案，再依次最小化未覆盖面积、未覆盖轴长、新增面积和新增线长。加密网格可以淘汰候选，不能消除较粗网格已观察到的超限。缺数据、比较条件不一致、并列或全部超限时不给唯一推荐。
4. 结果只用于决定下一次实验。未达到能量停止条件、采样无源性未证实或网格未收敛的原因逐项列入结果。即使有推荐，`status` 仍为 `HOLD`，不产生写板增量或生产许可。

## 复算

沿用[重开回执和求解参数](lceda-hdi-robust.md#复算入口)中的 Bash 数组 `base`、`patch`、`wave`。每个输出目录都必须是新目录。摘要从单独核对的原始记录取得。以下用 `top` 举例，另对 `bottom`、`all` 执行同样的提案和双网格求解。未补铜组直接使用原始工作板。窗口名称和可用方案取决于孔位，首次只传未补铜摘要也能查看其余待算项。

```bash
python -m scripts.lceda_hdi_repair "${base[@]}" "${patch[@]}" --extent top --out "$TOP"
model=(--geometry "$TOP/geometry.json" --repair "$TOP/repair.json" --repair-sha256 "$TOP_SHA")
"$OPENEMS_PYTHON" -m scripts.lceda_hdi_openems "${wave[@]}" "${model[@]}" --out "$TOP_DUAL"
"$OPENEMS_PYTHON" -m scripts.lceda_hdi_openems "${wave[@]}" "${model[@]}" --laser \
  --reuse-sweeps "$TOP_DUAL/summary.json" "$TOP_DUAL_SHA" --out "$TOP_LASER"
```

比较命令需要同时能导入 PCBWorld、Shapely、openEMS 和 CSXCAD，并可访问原生引擎。复核时从原始数据重新生成求解器 XML，核对激励和探针，复算两个激励方向的 S 参数，与原生 CalcPort 交叉检查。局部加密必须沿用同一份双网格原始记录。若换用新工程副本的回执，必须核对独立重开样本、计划摘要和模型字节。不能把不同运行的日志拼成一次网格试验。

```bash
python -m scripts.lceda_hdi_repair "${base[@]}" "${patch[@]}" \
  --sweep none "$BEFORE/summary.json" "$BEFORE_SHA" \
  --sweep top "$TOP_DUAL/summary.json" "$TOP_DUAL_SHA" \
  --sweep bottom "$BOTTOM_DUAL/summary.json" "$BOTTOM_DUAL_SHA" \
  --sweep all "$AFTER/summary.json" "$AFTER_SHA" \
  --refinement top "$TOP_LASER/summary.json" "$TOP_LASER_SHA" \
  --refinement bottom "$BOTTOM_LASER/summary.json" "$BOTTOM_LASER_SHA" --out "$RANK"

python -m scripts.lceda_hdi_repair "${base[@]}" "${patch[@]}" --extent top --out "$CHECKED" \
  --readback "$READBACK" --readback-sha256 "$READBACK_SHA256"
```

`--sweep` 只输出 `ranking.json`，比较不完整时退出码为 2。最后一条命令只用于已由 Connect 在另一份副本上验证过的实际增量，不能把推荐当作回读。保留修复前后回执、控制器文件清单、两次独立会话和[实测包](lceda-hdi-measure.md)的独立来源。

## 落盘和电气复核

在同一 20 层工程的独立副本上重跑两网规划。LED_X 用两盲一埋连接 1 → 15 → 32 → 2，V_LED 采用 30 mil，不加供电孔。这里的数字是嘉立创层 ID。参考层 16、31 分别是物理 L3、L18。

- Linux 嘉立创专业版 4.1.128.eafc08c8 保留 102 条线和 1 个孔，新增 16 条线和 3 个孔。首次写入采样还报 4 条飞线、7 项连接错误。控制器重载诊断后两者归零，独立重开也为零。这一步是编辑器自动落盘。
- 在已关闭的成果副本上另加 3 条 74 mil 长、26 mil 宽的 GND 线，全部位于 ID 16，保留埋孔避空。打开、显式保存后和另一个渲染进程重开时，均为 121 条线、4 孔、4 元件，0 飞线、0 DRC。118 条原线与 4 个孔逐项一致。落盘的 8 个焊盘和 4 个网络逐脚匹配。参考铜由线段构成，没有多边形重铺步骤。
- 补铜后的 LED_X 未覆盖轴长从 5.7744 降至 4.3046 mm。V_LED 在复核窗口以外仍无缺口。几何验证只证明指定范围内的增量与原板保护。

在上面的最后一条复核命令中追加 `--rescore "$REPORT" "$REPORT_SHA256" "$DEVICE_ARCHIVE"`，会在输出目录的 `post` 下生成独立求解结果。报告须来自当前程序，胜出计划必须匹配已重开的计划。程序重新读取器件资料，核对偏置、求解脚本摘要和修复后的投影，再对修复副本运行原来的线路、电源和热模型。该步骤不会把落盘增量并入 route v1。

本次用 `--robust 0.5 20 0.02 0.5` 做压力测试。时延半径从旧例的 5 ps 提至 20 ps，以覆盖补铜前简化模型与全波样本之间约 18 ps 的差值。这是实验假设。实际目标和测量误差仍待确认。0 号候选超出 PDN 和温升限值，1 号胜出且与独立重开计划相符。补铜前后简化模型的名义时延均为 124.518 ps，偏置 PDN 峰值均为 0.42877 Ω。SI、PDN、热三个指标的最坏利用率分别为 96.38%、91.58%、25.35%。该模型未将过渡窗口内的局部补铜变化传给线路参数，不能据此判定补铜的实际电气影响。
