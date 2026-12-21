# TokenHub 单题验证

[实验矩阵](../experiment_matrix.json) 启用以下 6 个组合。[原 11 个组合](experiment_matrix.pilot.json)仅供核对历史记录。

| 模型 ID | 唯一允许的 Agent |
|---|---|
| `ac-ultra-5-5-standard` | Claude Code |
| `og-6-2-astra-standard` | Codex |
| `deepseek-v4-1-flash-1214-standard` | OpenCode |
| `qwen-3-8-flash-standard` | OpenCode |
| `minimax-m4-standard` | OpenCode |
| `kimi-k2-7-code-standard` | OpenCode |

新增的后三个模型尚未验证响应别名，`pending` 表示只接受原始请求 ID。出现其他返回名时先停下核实。

仅使用原始版本的安装包。调度机校验包和云端可执行文件的 SHA256，使用专用目录和本地转发地址。Claude Code 使用 Messages，Codex 和 OpenCode 使用 Responses。调度机只向 TokenHub 发送矩阵中选定的请求 ID。响应模型名需与请求 ID 或该 ID 实测对应的名称一致。HTTP 200 仍要检查结束事件。密钥仅从调度机的 /root/.env.tokenhub 读取。

## 单次启动

本机需要 /root/SWERPG-Bench-self-check 下的 daytona-codex、daytona-single、daytona-hub、docker-single 和 e2b-single。使用此前单题脚本的 Python 环境，安装 daytona、e2b、requests、python-dotenv。Daytona 从 Docker Hub 创建临时快照。Docker 和 E2B 使用此前从相同镜像导出的 repo.tgz、python.tgz，E2B 还需要 runtime.tgz 和 python-e2b。脚本不会在本机拉镜像。各平台系统环境不同，不能用单题耗时判断模型速度。

先核对费用、可用配额、上轮清理和 [结果索引](/root/SWERPG-Bench-self-check/results/attempts.tsv)。仅在授权运行时执行以下命令。三个参数依次是平台、CLI、模型。重复组合将被拦截。

```bash
PY=/path/to/python bash tokenhub/run.sh docker codex og-6-2-astra-standard
```

每个平台最多同时执行一个组合。任务切换时先核实上一对实例已释放。每次实验总限时 1800 秒，使用 4 vCPU、8 GiB、10 GiB 磁盘预算。当前用量核算仅覆盖本次 2026 年 12 月试跑，按历史每次至少预留 1 美元并另留 5 美元余量。扩大规模或跨月前重新对账。费用估算按实例创建至删除的时长，Docker 每小时 0.28 美元，E2B 每秒 0.000092 美元，Daytona 以用量接口复核。不包括模型和快照费用。

## 验证与排障

- 运行 `python tokenhub/report.py` 仅从本地归档生成 [汇总](/root/SWERPG-Bench-self-check/results/tokenhub.md)。每次尝试均保留独立目录。已完成评分但没有解出题目时不重试。
- 查看 api.jsonl 核对请求、返回模型、结束事件和服务端报告的用量。agent.command 为启动命令，agent.jsonl 为 CLI 轨迹。原始补丁和独立评分日志分别为 agent.patch 和 tests.log。缺少 GT 结果时先读 setup.log 和 solve.log。
- E2B 首轮复用 /tmp/question 时，文件接口报 permission denied。探测和解题现分别使用 /tmp/question-probe 与 /tmp/question-agent。此次修复仅涉及调度机。
- 中止后运行 `python experiment_results.py` 查看重试命令。仅在确认资源清理、重新核对预算且获得重试授权后使用。不要复用旧目录。

## 本次实测的兼容性差异

- [OpenCode + GLM 规则](adapters/opencode--glm-5-3-standard.json) 仅当请求的 reasoning.effort 为 none 时移除该可选项。原请求返回 HTTP 400 InvalidParameter，省略该字段的对照请求和云端正式调用均成功。其他模型和所有 CLI 二进制保持不变。
- TokenHub 可能在 HTTP 200 的流中返回错误。AC 的首批请求显示当前分组没有可用渠道，恢复后云端和独立探测均返回 claude-opus-5-5。矩阵记录的是响应名，不能据此独立证明后端身份。遇到未知名称时停止并重新核实。
- Docker 的管理凭证曾在一次较长的解题过程中返回 401。docker_auth.py 每 600 秒或遇到 401 时刷新调度机的管理凭证。使用只读实例列表请求验证刷新成功。没有重跑中止的 Codex + Qwen。
- Codex + DeepSeek 曾遇到上游 502。仅在网关返回 502、503 或 504 且没有收到模型事件时允许同一请求最多重发两次。不得因此自动重启实验。
- 30 分钟包含准备和评分。解题 CLI 命令另有 1500 秒上限，触发时单列为命令超时。Daytona 实例寿命不得超过本轮剩余时间。
- 运行 `python tokenhub/daytona_usage.py` 可查询已结束的 Daytona 实例并保存 [平台返回的费用](/root/SWERPG-Bench-self-check/results/tokenhub-daytona-usage.json)。[Docker 价格](https://www.docker.com/c/sbx-promo/) 和 [E2B 价格](https://e2b.dev/pricing) 用于估算另外两家的计算费用。
