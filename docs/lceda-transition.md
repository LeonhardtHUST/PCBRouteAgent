# RF24 换层差分对的联合规划与复算

这是 20 层 RFSoC 衍生副本的历史实验。Agent 的换层及末端补偿代码见 `2d56cb0`，控制器与 World 的校验代码在 Connect 的 [bf22444](https://github.com/LeonhardtHUST/lceda-connect/commit/bf22444748b6c248b5dc07812b86c714fdd988f1)。复验时先检查配对工作树是否含这些入口。普通多网追加路径见[三仓联调](lceda-candidate.md)，不能用追加请求代替此处的局部换线授权。

## 三次副本变更

| 副本 | 实际变更 | 独立重开 |
|---|---|---|
| RF25 | 从 RF24 的 P10 到 C77、C78，替换 SATA RX 差分对的两段顶层线，保留两根换层信号孔。两腿分别写入 5、11 段。 | 飞线 0，DRC 0 |
| RF26 | 在 RF25 重开板上重验位置 C，新增一枚外径 18 mil、钻径 8 mil 的共用地孔，重铺 89 个区域。 | 飞线 0，DRC 0 |
| RF27 | 从电容另一端到 U9 的同一通道，在物理 L14 的负端扇出用 8 段替换原有 2 段。 | 飞线 0，DRC 0 |

三份回执均记录显式保存成功，重开时会话与渲染进程均已更换。顶层两腿只有 0.32258 mm 的共同投影保持 11.68 mil 边间距。末端补偿后保留约 67.018 mm 的耦合段，较之前缩短 0.3302 mm。计入信号孔轴向长度，两腿路径约 81.217369 和 81.217367 mm。两者之差仅反映 CAD 几何，局部最大长度差仍约 0.351 mm。

## 为什么需要重新选孔

早期模型对不同孔位分别划分网格。后续在 RF25 相同的参考面和锚点上比较，按同一窗口、网距和频率计算新增孔相对于不加孔的变化。下表是 500 MHz、0.25 mm 网距的局部模式转换幅值 `|Scd21|`。孔位 A、B 仅做模拟，C 的坐标与 RF26 实际孔位一致。

| 窗口边距 | 不加孔 | A | B | C |
|---|---:|---:|---:|---:|
| 1.6 mm | 0.00093328 | 0.00072842 | 0.00277142 | 0.00121968 |
| 1.4 mm | 0.00101416 | 0.00075042 | 0.00281667 | 0.00124730 |

两个窗口下 A 都降低模式转换，C 都升高。对要求模式转换不增加的任务，不能复用旧排序。代码在两套窗口的最细两级网格上取各频点最差增量，并检查参考铜、锚点与新增孔一致。RF26 的局部电源铜直流电阻增量最大约 675.96 µΩ。此值限于指定区域和电极，不能推断整板供电裕量。RF27 负载复算采用 CC0603KRX7R8BB104 的 401 点数据，未覆盖完整连接器、封装和收发器模型。没有同版实测，产品级验收仍为空。

## 复核入口

1. [线型及孔位搜索](../scripts/lceda_transition_feedback.py)的 `plan` 读取已有副本与配置，冻结线型、孔位、计算条件和排序。候选阶段不写板。
2. Connect 在独立授权下完成换线和保存。Agent 用 `rebind` 对首次重开的板复核已选孔位。若需写孔，由 Connect 对另一副本单独授权并重铺。再用 `verify` 核对三份副本与重算结果。保留旧版决策的网格方法，禁止混用两种模型。
3. [末端补偿](../scripts/lceda_terminal_feedback.py)读取上一步已核验的摘要及器件归档。先用 `plan` 生成候选，写入重开后再用 `verify` 比较完整通道。输入板、器件归档、会话和原始数值工件留在本机。

在配好[开发环境](development.md)和仿真依赖后，用以下命令核对各步骤所需的数据与摘要。

```bash
python -m scripts.lceda_transition_feedback plan --help
python -m scripts.lceda_transition_feedback rebind --help
python -m scripts.lceda_transition_feedback verify --help
python -m scripts.lceda_terminal_feedback plan --help
python -m scripts.lceda_terminal_feedback verify --help
```
