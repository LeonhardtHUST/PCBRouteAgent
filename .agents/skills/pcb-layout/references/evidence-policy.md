# 证据要求

从[知识版本](../../../../route_agent/knowledge/manifest.json)核对适用的卡片和任务版本。按域与任务检索，先读 `scope.conditions`、`scope.exclusions` 和 `expectedEvidence`，再决定该建议是否适用于当前板。对照项目已确认的工艺、器件资料和约束检查单位与边界。缺条件时向项目方索取数据，不补默认阈值。

在 Agent 根目录使用[检索接口](../../../../route_agent/integrations/lceda/knowledge.py)。以下示例只查询电源和供电完整性，返回至多 3 张卡。

```python
from route_agent.integrations.lceda.knowledge import knowledge_digest, recall

result = recall(
    domains=["power", "pi"], tags=["task:power_ripple", "operation:decouple"],
    release=knowledge_digest(), limit=3,
)
```

保留 `release`、`recalled`、`dropped` 和 `missing`。后续评估沿用任务开始时冻结的版本，摘要变化时重新评估。被隔离、冲突或超预算的卡不得事后补作支持证据。

分别报告几何检查、模型估计、同模型复算、实物测量与人工结论。对照候选时固定观察端、激励、频率和模型。差异低于已观察到的网格变化时，保留优劣未定。两档网格的差异不构成误差上界。见 [NUM.COMPARISON.001](../../../../route_agent/knowledge/cards/NUM.COMPARISON.001.json)。

文献提取层中的单位冲突需要隔离数值，核对页图、变量定义与相邻页。查阅 [INGEST.OCR.001](../../../../route_agent/knowledge/cards/INGEST.OCR.001.json) 和[知识库维护说明](../../../../docs/knowledge-ingestion.md)。
