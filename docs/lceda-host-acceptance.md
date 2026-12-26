# 嘉立创专业版工程副本验收

本文记录双层结果。四层、六层实机对照和至 12 层的离线测试见[多层联调记录](lceda-multilayer-acceptance.md)。

2026-12-21 在 Linux x64 专业版 4.1.128.eafc08c8 上运行。使用 lceda-connect 的 `scripts/prepare-agent-acceptance.py` 从 MIT Blink 样板派生新工程。选择 PCB `5d15c469efa6e1b1` 的 `LED_A` 网络。运行编号为 `project-b70a9b4ab9594c06b52e50dc9d632397`。

## 结果

| 检查项 | 写前 | 写后回读 | 独立重开 |
|---|---:|---:|---:|
| LED_A 飞线 | 1 | 0 | 0 |
| GND 飞线 | 2 | 2 | 2 |
| V_LED 飞线 | 2 | 2 | 2 |
| 原有 GND 走线 | 3 | 3 | 3 |
| 走线总数 | 3 | 4 | 4 |
| 过孔总数 | 0 | 0 | 0 |
| 宿主 DRC 连接错误 | 9 | 7 | 7 |
| 宿主 DRC 网表错误 | 1 | 1 | 1 |
| 渲染进程标识 | 3 | 3 | 4 |

控制器向新副本派发一次写入。新增一条顶层 10 mil 直线，从 (750, 400) 到 (750, 200) mil。写入返回的图元 ID 与回读一致。专业版已自动落盘，控制器核对磁盘几何后关闭会话，没有补发保存命令。显式保存分支此次未触发。

重开时会话 ID 和渲染进程标识均变化，工程和 PCB 绑定保持一致。写后、重开及关闭后的磁盘清单一致。客户端退出后，控制器只读恢复得到 `verified`、`reopened=true`、`retry=false`。五个源文件均与预检摘要相符。归档后使用更新的控制器再次复核通过。

本次通过范围为双层板指定单网和副本完整性。宿主仍有 7 条连接错误及 1 条已有的 Import Changes。KiCad 引擎自身 DRC 从 7 项降到 6 项，两套 DRC 单独计数。未对多层、盲埋孔或整板可制造性作结论。

## 运行环境

- 本仓业务代码与 `2c6926b` 一致。客户端在临时 HOME、普通用户和独立 Xvfb 显示器下运行。就绪判定允许无工程路径的初始窗口。两次启动检查均停在实际写入之前，最终以新预检摘要运行一次。
- 控制器使用 Python 3.13 与固定采集器 `b614404`，Agent 使用独立 Python 3.12 环境。控制器和 PCBWorld-LCEDA 采用当时的本地工作树快照，其中包含未提交改动。保留以下摘要便于识别实际运行版本。
- PCBWorld-Engine-LCEDA 检出 `4c479af`，IPC 引擎 1.9，构建标记 `a07aa897`。关闭进程复用。关闭模型、拆线、推挤重试、修角与最终清理。

| 文件 | SHA-256 |
|---|---|
| 控制器 project_route.py | `e064bf591ab1bea7f31ee236930c99bb06f4dfce7164622df3c58f5b1f3f40cf` |
| 随包 agent_entry.py | `d2d64dee0fde79d9e5de72cc4fb262b593bda4ce182fd184d7d1c684433909ca` |
| PCBWorld pcb_world/lceda/agent.py | `0281f53f16c591d883fea61042bb998bff68f9a358ad6d2c630f89555c51bafb` |
| kicad_rl_router.so | `8a1a4e41cd10408ac06ed13654af10aaf9699910e34b9f769bb509bdf2413e47` |
| 预检 PCB | `3ecc3b9f830434507507ed7086a0a614f36487867c804563fb1490be27c414c0` |
| 副本 PCB | `c4b77fbad406aa877854124a3e451bc60526cbe52fdf76953e0fc73e5dda3e64` |

## 离线复核

本机的 `runs/lceda/` 下保存运行目录及源文件对照副本，均由 Git 忽略。其他机器需提供等价的完整运行目录和预检时的源文件。使用可信 lceda-connect 控制器和配套采集器。复核只调用控制器的 `--recover`，无需打开编辑器或重新求解。

```bash
id=project-b70a9b4ab9594c06b52e50dc9d632397
runtime="$HOME/.local/share/lceda-connect/routing"
python -m route_agent.integrations.lceda.host \
  --run "runs/lceda/$id" \
  --source "runs/lceda/source-$id/blink.eprj3" \
  --controller ../lceda-connect/integrations/pcbworld-m1/project_route.py \
  --python "$runtime/venv/bin/python" --collector "$runtime/collector"
```

工具先要求控制器核对回执、图元、受保护铜、源绑定、保存方式和重开结果。再按传入的源工程目录核对文件摘要，检查落盘板、独立会话和三个阶段的飞线与 DRC 分类。输出 `verified` 且退出码为 0 表示通过。若返回 `unverified`，保留现场并排查回执与环境，禁止自动重发写入或保存。复核依赖可信归档与源文件，不提供数字签名。
