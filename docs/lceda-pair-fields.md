# RFSoC 差分绕行的局部三维电容

[RF16 副本](lceda-reference-repair.md)上的五处参考铜缺口各取一个窗口，比较 RF19 改线前后的实际铜。五个窗口的差模电容都升高了 0.16 至 0.38 fF。绝对值对网格和边界敏感，见下表后的数值复核。每窗独立求解，两端绝缘，不能将五组电容相加作为全通道结果。

`/fpga___DACs/SSMP_DAC_CONN_P` 从 J14.1 接至 U9.N5，配对的 `_N` 从 J15.1 接至 U9.N4。矩阵按 P、N 排列。下表按原板坐标列出各缺口最窄处，所有电容都是细网格的整个窗口值，单位 fF。

| Y，mil | 窗口沿 Y 长度，mm | 地孔数 | Cdd，RF16 → RF19 | Ccc，RF16 → RF19 | Cdc，RF16 → RF19 |
|---:|---:|---:|---:|---:|---:|
| −379.469 | 1.3462 | 2 | 54.211 → 54.590 | 216.531 → 218.045 | 0.984 → 0.894 |
| −300.262 | 0.8128 | 3 | 36.907 → 37.070 | 147.576 → 148.230 | 9.958 → 9.631 |
| −222.501 | 0.8128 | 3 | 32.328 → 32.500 | 129.301 → 129.987 | 0.884 → 0.541 |
| −142.430 | 0.8128 | 3 | 32.497 → 32.666 | 129.979 → 130.655 | 1.179 → 0.841 |
| −64.277 | 0.8128 | 2 | 32.339 → 32.565 | 129.345 → 130.248 | 0.873 → 0.422 |

第一窗包含 P 线调长段和 N 线进入绕行的 45° 转折，最后一窗包含 N 线回到原轴线的转折。最后一窗的 N 线边缘从超出参考铜 7.29 µm 变为留出 11.76 µm。第二窗 P 线本来就有折弯，窗内 P、N 线长分别为 1.0653、0.8128 mm，Cdc 包含这段长度不对称的影响。

RF20 在五窗之外增加一个 GND 通孔 `7673ac33324cad40`，重铺 89 个铜区。重新从 RF20 保存件和重开快照提取铜后，五窗四组设置下的电容矩阵与 RF19 一致。对应的细网格、介质分布、导体掩码和节点电位文件逐字节相同。这个结果只适用于所选 DAC 窗口。

## 核验与模型

- `scripts/lceda_pair_field_native.py` 用请求中的摘要绑定原板及重开快照。逐版检查保存回执、重开会话与渲染进程，核对 PCB、叠层、网络、实铺铜、端点、飞线及 DRC。RF19 只允许替换请求中的两条原线。RF20 另核对 RF19 来源、重铺回执和地孔提案，只允许新增回执中的 GND 通孔及更新 `POURED`。其余记录及封装须一致。每根线限于 L1，等宽、无分支、无过孔，两个端点都要落在对应的表贴焊盘内。
- L1 线宽 78.74 µm、铜厚 42.672 µm。L1 到 L2 的介质厚 96.52 µm，Dk 3.75。L2 铜厚 17.272 µm。L2 避空区和下方按下一层介质 Dk 3.7 填充。阻焊标称厚 10 µm，Dk 未给，试算取 3.5，线顶和侧面按等厚包覆处理。板厂成品公差未知。
- L2（ID 15）只取接至 J11.2 的实际 GND 铜岛，保留避空边缘、孔洞和热焊连接。铺铜圆弧弦高上限 0.02 mil。逐孔检查 L2 焊环与地岛相交。窗内地孔两层焊盘外径 18 mil，标称钻孔直径 8.1 mil，孔内按空气、孔壁按零厚度等电位导体处理，实际镀层和填孔工艺未知。
- `scripts/lceda_pair_field.py` 把两版走线外缘、阻焊边缘、地铜及孔洞投影到约束三角网格，再沿 Z 挤出三棱柱。以三角形线性基和层间线性基的乘积离散三维方程 `∇·(ε∇φ) = 0`。分层可分离的介电常数对应刚度矩阵 `Mz ⊗ Kxy + Kz ⊗ Mxy`，分区材料的贡献相加。X、Y、Z 三个方向都参与同一次求解。
- 箱体外壁零法向电通量，参考铜和地孔固定 0 V。分别固定 (P,N) 为 (1,0) V 和 (0,1) V，以导体节点电荷提取 Maxwell 电容矩阵 C。令 `Vp = Vc + Vd/2`、`Vn = Vc − Vd/2`，则 `T = [[0.5,1],[-0.5,1]]`，`TᵀCT` 的对角项为 Cdd、Ccc，非对角项 Cdc 表示静电不平衡。表中各量都是整个窗口的电容，单位 fF。

## 数值复核与限制

以下取五窗、两版中的最大绝对差。Δ 表示同窗的 RF19 减 RF16。加密网格时，走线轮廓最长边从 0.85 降到 0.35 mil，Z 间隔逐一对半分。窄窗保持 Y 不变，两侧 X 边界各收进 15 mil，Z 方向的上下边界由 10 倍介厚收至 6 倍。四面体使用同一粗网格节点，由 scikit-fem 独立装配，每个三棱柱分成三个线性四面体。两种方法共用几何提取、边界和线性方程求解流程。

| 对照，fF | Cdd | Ccc | Cdc | ΔCdd | ΔCcc | ΔCdc |
|---|---:|---:|---:|---:|---:|---:|
| 粗网格与细网格 | 0.5914 | 2.3608 | 0.2102 | 0.0118 | 0.0471 | 0.0235 |
| 细网格窄窗与原窗 | 0.2216 | 0.6854 | 0.0742 | 0.0168 | 0.0671 | 0.0336 |
| 粗网格四面体与三棱柱 | 1.8728 | 7.4814 | 0.3822 | 0.0252 | 0.1008 | 0.0376 |

同窗改线前后网格摘要相同，四组设置下的 ΔCdd 均为正。绝对电容的离散偏差比这次改线增量大，表中差值也不代表误差上界。第一窗 RF19 的互容幅值随裁窗从 0.0790 降至 0.0283 fF，不能据此认定互容改善。用保存的电位独立积分各方向 `εE²`，Cdd、Ccc 与电荷法最大相对差低于 2.2 × 10⁻¹¹。第一窗差模下 Y 方向贡献从 0.1502 增至 0.1829 fF，包含沿线方向的电场。

模型未计入其他网络的走线和过孔。例如第二窗内有 `fp_in2_fpga`，最后一窗内有 `DAC_AVCC_AUX` 的孔。其他网络的端接与激励未知，不能推断跨网串扰。模型也未包含深层铜、导体损耗、介质色散、连接器和芯片。激励为静电边界，缺少波端口、实测与项目预算。Cdc 不能直接换算为 SCD21，窗口电容不能判定全通道差分阻抗、偏斜或插损，产品验收保留 `null`。

## 复算

在仓库根目录使用本地副本和未占用的输出名。基准环境含 NumPy 2.5.5、SciPy 1.18.1、Shapely 2.2.0、Triangle 20250106、scikit-fem 13.0.0。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
H=runs/lceda/benchmarks/env/bin/python
P=runs/lceda/native/pair
T=$(mktemp -d)
"$H" -m unittest route_agent.tests.test_lceda_pair_field
for copy in rf19 rf20; do
  extra=()
  if [ "$copy" = rf20 ]; then extra=(--repour "$P/rf19" "$P/rf19-via.json"); fi
  F="$T/rf16-$copy"
  "$H" -m scripts.lceda_pair_field_native --before runs/lceda/native/return/rf16 \
    --after "$P/$copy" --request "$P/request.json" "${extra[@]}" \
    --bounds-mil 40 -406 196 -353 --out "$F.json" \
    --bounds-mil -4 -316 196 -284 --out "$F-300.json" \
    --bounds-mil -34 -238 196 -206 --out "$F-222.json" \
    --bounds-mil -34 -158 196 -126 --out "$F-142.json" \
    --bounds-mil -34 -80 196 -48 --out "$F-064.json"
done
```

每份 JSON 附带两份细网格 NPZ 及其摘要。`xyMil`、`zMil` 为节点坐标，`triangles` 为从 0 开始的顶点索引，`dielectricDk` 按 Z 间隔、三角形排列。`terminals` 按 P、N、GND 记录等电位节点。`unitPotentialV` 的索引依次为激励、Z 层、平面节点。差模电位为两组电位之差的一半，共模为两者之和。测试包括分层平行板的串联电容、三个方向的线性电位、极性交换、四面体对照及短路、地孔未接、保存失配、会话复用、保护铜变化、重铺回执失配等拒绝用例。

```bash
"$H" - "$T" <<'PY'
import hashlib, json, sys
from pathlib import Path
import numpy as np
from scripts.lceda_pair_field import directional
for path in sorted(Path(sys.argv[1]).glob("rf16-*.json")):
    report = json.loads(path.read_bytes())
    for side, saved in report["fields"].items():
        source = path.with_name(saved["file"])
        assert hashlib.sha256(source.read_bytes()).hexdigest() == saved["sha256"]
        with np.load(source) as data:
            for mode, xyz in directional(data).items():
                rel = sum(xyz) / report["cases"]["fine"][side][mode] - 1
                print(path.name, side, mode, xyz, rel)
PY
```

## RF21 配对回流孔复核

RF21 从 RF19 另复制一份工程，新增供 SATA_TX 两根信号孔共用的 GND 通孔 `b9572b91ab7ea6c5`，重铺 89 个铜区。该孔在 DAC 五窗之外。按 RF21 独立重开后的实际铜复算，五窗四组设置的电容结果都与 RF20 一致，十份对应 NPZ 逐字节相同。场能法与电荷法最大相对差为 2.15 × 10⁻¹¹。这项对照只能说明本模型中五处 DAC 局部电场未变，SATA 回流与串扰需另行评估。

复算时沿用上面的 RF16 基线和五组窗口，取 `copy=rf21`、`extra=(--repour "$P/rf19" "$P/rf21-via.json")`。本地 `$P/fields/rf21-comparison.json` 记录逐窗核验结果，运行 `(cd "$P/fields" && sha256sum -c SHA256SUMS21)` 可检查 16 份 RF21 工件。
