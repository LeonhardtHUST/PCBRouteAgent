# 轻量模型接入：先声明传输能力，再按证据决策

以下设置只影响 OpenAI-compatible Global 请求和可选的 `LLMDetailed` 工具回执。模型名称、参数量和供应商并不决定这些设置；先用非私密样本核实端点能力。默认脚本执行器、候选排序、原生引擎和宿主验收流程均不变。

本分支不提供 Anthropic SDK、模型列表探测或 Claude 重规划入口。OpenAI 兼容链路也会在发送前拒绝可识别的 Claude 模型名或 Anthropic 官方端点；这不是对代理后端的身份认证。使用自定义网关前须确认实际模型以及所有回退目标。无法确认时保持默认的无模型执行；需要重放已有计划时使用 `file`。

**Global 输入输出**。环境变量 `ROUTEAGENT_GLOBAL_TRANSPORT` 或 `make_global_provider("openai", transport=...)` 指定协议，默认 `vision-json`。四种组合：

| 设置 | 输入 | 向接口发送 JSON object 模式 |
| --- | --- | --- |
| vision-json | 文字、已验证的图像 | 是 |
| vision-text | 文字、已验证的图像 | 否 |
| text-json | 仅文字 | 是 |
| text | 仅文字 | 否 |

不论远端是否接受 JSON 模式，回复都必须通过相同的本地解析与上层计划校验。带图任务交给 text 端点会在请求前失败；不得删图重试或将这类端点当成完整多模态 Global。纯文本端点可在支持函数调用且已获准处理该板数据时承担 Detailed。未返回的用量记为未知，不记为零。选择端点不会自动授权传输设计数据。

**Detailed 回执大小**。使用 `LLMDetailed(..., observation_profile="compact")`，也可在调用它的部署环境设置 `ROUTEAGENT_OBSERVATION_PROFILE`。compact 每条回执最多 1,536 字节，默认 balanced 为 4,000 字节，full 返回完整 JSON，适合接受较大上下文的端点。字节不是 token；这项限制不包括任务提示、工具定义或历史消息。三档提供相同的引擎工具与权限检查。仓库默认运行的是脚本 Detailed；单设环境变量并不会把它替换成 LLM。

可完整容纳的回执保存原字段。超限时 `observation: partial` 是不完整视图，不是工具层的成功或完整检查。比如 `counts.tracks=90` 而 `prefix.tracks` 只有三条，不能据此推断其余区域无铜。读区域过大可请求较小窗口；确需完整的全网清单时，用 full 或离线检查。不要因回执不完整而重试写操作。不可编码的值标记为 unavailable；不能将它视为零错误。完整网关结果继续用于状态检查和连通性判定。调用者若提供 state_ref，必须给出整数；拒绝小数、布尔、字符串和 null，旧版允许省略的调用不变。接口表现、模型成功率、费用和真实板效果需要另行实测。

离线复验：`python -m unittest -v route_agent.tests.test_observations`。使用模拟板和可预测的端点替身，不请求在线大模型。
