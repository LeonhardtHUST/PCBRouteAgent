# 降压变换器纹波

先确定电压测点、参考端、开关频率、测量带宽与时间窗。给稳态纹波和负载阶跃分别留出观测窗。记录每个窗口的负载条件、探头接法和峰峰值。比较两种去耦方案时固定端口和激励，另查[安装回路与组合阻抗](pdn.md)。

## 估算理想电容分量

只用于连续导通、稳态工作且电感电流纹波近似三角波的降压变换器。输出电容在开关频率处的阻抗要远小于负载，电感电流的交流分量才能近似全部流入电容。使用工作偏置与温度下的有效电容。

输入电感电流峰峰值 ΔIpp（A）、周期 Ts（s）、有效电容 Ceff（F）。正半波三角形的底为 Ts/2，高为 ΔIpp/2。电荷增量为 ΔIpp × Ts / 8，电压峰峰值为该电荷量除以 Ceff。若原数据给出单边幅值，先确认定义再换算。

在技能目录执行以下示例，结果约为 12.5 mV。只给平均电感电流时无法做这项估算。

```sh
python - <<'PY'
from scripts.estimates import ccm_buck_capacitive_vpp
print(ccm_buck_capacitive_vpp(ripple_pp_a=1, period_s=1e-6, effective_f=10e-6))
PY
```

该估算没有计入 ESR、ESL、控制环或负载阶跃，不能作为总纹波上界。核对实际波形要保留器件模型、寄生参数、稳态判据和测量窗口。

见 [POWER.RIPPLE.BUCK.001](../../../../route_agent/knowledge/cards/POWER.RIPPLE.BUCK.001.json) 及 [PI.PDN.BAND.001](../../../../route_agent/knowledge/cards/PI.PDN.BAND.001.json)。
