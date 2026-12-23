# 交接任务：在创建云端 Sandbox 前检查 TokenHub 模型

更新于 2026-12-22。工作目录为 `/root/cloud_sandbox_spedup_exps`，核对代码时的 Git 提交为 `9cd7f2e`。

**当前进度：已核对代码和历史报告，健康检查尚未实现。** 本次交接只新增本文档。下一步是改代码、补离线测试和使用说明。不要启动、恢复或补跑真实实验，也不要为验收调用付费模型。

## 1. 用户要解决的问题

例如，E2B 为 MiniMax 准备好环境后，TokenHub 返回 HTTP 503。该次尝试耗时 48.711 秒，没有进入解题和评分。后来 Docker 也遇到了同一模型的 503。现有转发程序在几秒内重发同一个请求，渠道持续不可用时，这只会延长实例占用时间。

用户希望调度机在申请实例前发出一次低成本模型请求。可用就继续，不可用就暂缓该模型并优先跑其他模型。三个平台的模型请求都由同一台调度机转发，因此共享检查结果。正式请求也要更新状态。只有模型服务故障影响模型调度，GT 失败仍按解题结果统计。

上次尝试使用指定的 OpenLux 工程执行器时收到 `401 Invalid token` 和 `429 Too Many Requests`，重试仍失败。执行器没有改动代码。这些报错来自工程执行器，不能据此认定 TokenHub 故障。用户希望直接由 Codex 实现。接手时先核对当前会话的执行权限和路由规则，不要借用实验密钥或修改全局配置来绕过限制。

## 2. 当前实验范围

以 [experiment_matrix.json](experiment_matrix.json) 为准。下表列出目前启用的组合。发送请求时使用完整的 TokenHub 模型 ID。响应只接受请求 ID 或配置中该模型对应的返回 ID。

| Agent 及版本 | 请求模型 | 允许的返回别名 | 接口 |
|---|---|---|---|
| Claude Code 2.1.316 | ac-ultra-5-5-standard | claude-opus-5-5 | /v1/messages |
| Codex 0.166.0 | og-6-2-astra-standard | gpt-6.2-astra | /v1/responses |
| OpenCode 2.2.5 | deepseek-v4-1-flash-1214-standard | deepseek-v4-1-flash-261214 | /v1/responses |
| OpenCode 2.2.5 | minimax-m4-standard | MiniMax-M4 | /v1/responses |

- `skip_models` 中的 Qwen Flash 和 Kimi 继续跳过，连探测也不要发。保留原矩阵及编号，历史批次仍按 6 组 × 3 平台解释。
- 目前只验证过 `sympy__sympy-26822`。本次不扩展到 163 题，不改变并发数、Agent 策略、CLI 版本、镜像或评分方式。
- TokenHub 基址为 `https://tokenhub.ctclouds.com`。调度机从 `/root/.env.tokenhub` 读取密钥。Messages 使用 `x-api-key` 和 `anthropic-version: 2023-06-01`，Responses 和 Chat Completions 使用 Bearer。禁止把凭证、鉴权头、原始请求或完整错误响应写入健康状态和调度日志。
- 根目录下已有未跟踪的 `agent_dist/`、`check_sandbox_access.py`、`credentials.env.example`。保留原样，避免用 `git add .` 混入提交。

## 3. 先看这些文件

| 文件 | 当前行为与需要改动的位置 |
|---|---|
| [AGENTS.md](AGENTS.md)、[README.md](README.md)、[tokenhub/README.md](tokenhub/README.md) | 先读预算、超时、隔离、留档、重试和启动规则。改动 Messages 转发前还要读 `/root/SWERPG-Bench-self-check/daytona-claude/README.md`。 |
| [tokenhub/serial.py](tokenhub/serial.py) | 按 Daytona → E2B → Docker 顺序遍历。用批次和位置识别已开始的任务。当前以独占创建方式打开每个位置的日志，子进程退出后要求恰好有一份尝试记录。暂缓时这两个假设都需要处理。 |
| [tokenhub/run.sh](tokenhub/run.sh) | 取得全局、组合和平台锁后执行 `job.py preflight`，然后创建工作目录、进入 `run_attempt.py`。单次启动和批次启动都经过这里。 |
| [tokenhub/job.py](tokenhub/job.py) | `preflight()` 检查历史尝试、清理、预算、平台占用和安装包。当前 `solve()` 在已有实例内调用 `stage(...,'probe',...)`。新检查必须早于分配尝试目录，保留原 CLI 探测以验证云端配置。 |
| [tokenhub/job.py](tokenhub/job.py) 的 `relay()` | 调度机读取沙箱请求、应用适配器、调用 TokenHub、核验模型和结束事件、写 `api.jsonl`、回传沙箱。当前 502/503/504 无事件时等待 3 秒、6 秒再发。这里要移除快速重发并回写健康状态。 |
| [tokenhub/adapters/](tokenhub/adapters/)、[tokenhub/inference.py](tokenhub/inference.py) | 复用现有接口和参数规则。MiniMax 仅去掉不支持的 `reasoning.effort=none`。沙箱内代理只负责传递请求和响应，不存 TokenHub 密钥。 |
| [run_attempt.py](run_attempt.py)、[experiment_results.py](experiment_results.py)、[tokenhub/report.py](tokenhub/report.py) | 负责计时、清理、归档、测试核验和汇总。检查新状态是否能正确区分未启动、基础设施中止和已评分失败。 |

## 4. 建议的实现顺序

以下文件名、字段和退出码是实现建议，尚未写入程序。沿用现有入口即可，无需额外常驻服务。

### A. 独立状态模块

新增 `tokenhub/model_health.py`。避免导入会在模块顶层读取凭证、环境变量和 CLI 包的 `job.py`。让调用方传入当前时间、请求函数、状态路径，方便离线测试。

建议在调度机的 `/root/SWERPG-Bench-self-check/results/model_health.json` 持久化状态。这个位置跨批次、跨平台共享，位于仓库外。如果放在仓库内，记得忽略运行时 JSON、锁和临时文件。使用独立的固定锁文件，锁内读改写，同目录临时文件加原子替换。不要锁住会被替换的 JSON 文件本身。

建议每条记录包含提供方、模型、状态、连续失败次数、最后检查时间、下次检查时间、来源、HTTP 状态和脱敏原因码。时间统一用 UTC。以下仅是示例。

```json
{
  "TokenHub/minimax-m4-standard": {
    "status": "cooldown",
    "failures": 1,
    "checked_at": "2026-12-22T02:00:00Z",
    "next_check_at": "2026-12-22T02:05:00Z",
    "source": "relay",
    "http_status": 503,
    "reason": "channel_unavailable"
  }
}
```

同一模型同时到期时，只允许一个进程发出探测。可用每模型独立锁，取锁后重新读状态。网络请求期间不要占住所有模型共用的状态文件锁。旧请求迟到时避免覆盖较新的故障记录。文件损坏或不可写时明确报错，不能默认为健康并创建实例。

### B. 定义健康状态和故障范围

| 观察到的结果 | 动作 |
|---|---|
| 无记录或健康记录已过 5 分钟 | 有待运行任务时探测一次。健康缓存有效时直接复用。 |
| 探测成功，或正式调用经校验正常完成 | 连续失败次数归零，健康有效期从成功时起延长 5 分钟。 |
| TokenHub 渠道不可用、超时、临时 5xx、断流 | 首次失败等 5 分钟，第二次等 10 分钟，第三次及以后等 15 分钟。每次实际失败只计一次。 |
| HTTP 429 | 取上述间隔与有效 `Retry-After` 中较长者，支持秒数或 HTTP 日期。 |
| TokenHub 鉴权失败 401/403 | 暂停受影响的凭证并提示人工检查。明确是单模型授权问题时只暂停该模型。写清修复后的解除方式，避免无限等待。 |
| 参数不兼容、返回错误模型、探测无有效文本 | 拒绝启动该组合，记录原因。将兼容性问题限定到模型、Agent 和接口，不能误停其他可用组合。禁止切换模型。 |
| Docker 401、沙箱创建失败、CLI 命令超时、空 patch、GT 失败 | 走原有处理流程，不降低 TokenHub 模型健康度。 |

冷却期间读取状态不能增加失败计数或延长冷却。到期后仍要重新探测才能放行。人工暂停与定时冷却要能区分。

### C. 发出轻量请求并校验响应

1. 提取正式转发与探测共用的端点选择、适配器、鉴权和响应解析逻辑。不要只检查 `/v1/models`，模型在列表中不代表能生成答案。
2. 使用该组合实际采用的协议和兼容参数，请求 `Reply with only OK. Do not use tools.`。限制输出量和请求时长，避免过小的输出上限耗尽推理预算。不要传题目、代码、GT 或历史对话。
3. 检查 HTTP 成功、返回模型、可见回答和协议完成标志。探测应能提取出 `OK`。不能把推理内容、工具参数、空文本或 HTTP 200 中的错误对象算作成功。
4. 流式 Messages 检查 `message_stop`，Responses 检查 `response.completed`，Chat Completions 检查有效的 `finish_reason` 和 `[DONE]`。也要支持正常的非流式 JSON。不要把流中的增量文本和最终完整文本重复拼接。
5. 正式 Agent 请求可能只返回工具调用。对有效工具调用按协议正常处理，不能要求每次都返回 `OK`。先验证响应，再回写健康状态。保留已有 `api.jsonl` 计量和模型核验。错误日志只保留安全字段。

### D. 接入启动入口和批次队列

- 在 `run.sh` 进入 `run_attempt.py` 之前统一检查，建议放进 `job.py preflight`。先排除禁用、重复和不允许重试的任务。不得跳过原有预算、清理或平台占用检查。等待冷却时释放启动锁，不在 `run.sh` 内睡几分钟。
- 给“仅健康检查暂缓”一个专用返回值，例如 75，并提供安全的原因和下次检查时间。调度器只有在确认未产生尝试且收到明确的暂缓标记时才能重新排队。其他异常和预算错误仍按原逻辑停止检查。
- `serial.py` 保留原始位置编号和平台优先顺序。逐轮扫描未启动任务，先处理可运行的组合。暂缓事件写批次级日志，避免抢占 `NN.log`，也不要覆盖已有日志。可先写临时日志，明确启动后再保存为该位置的记录。
- 所有可自动恢复的任务都在冷却时，等待最早到期时间。分段等待并检查批次目录下的 `STOP` 和配置变化。仅剩人工暂停项时列出原因并退出。不要忙等、反复打 API 或持有云端实例等供应恢复。
- 任务一旦产生尝试记录，即使正式请求随后失败，也不能放回未启动队列。按原逻辑清理和归档。健康恢复只放行尚未开始的任务。保留 `--continue-unstarted` 的显式授权要求。
- 区分三类结果。预检暂缓只留调度事件，不进 `incomplete` 或 `retry.jsonl`。已启动后发生渠道故障且未完成评分的尝试进入 `incomplete`，记录基础设施原因。完整评分但 F2P 失败的尝试进入 `completed`，标为未解出。

## 5. 不得改变的实验约束

- 每实例 4 vCPU、8 GiB 内存，实验磁盘预算最多 10 GiB。读取 [sandbox_resources.json](sandbox_resources.json)。平台累计费用硬上限分别为 Daytona 180 USD、E2B 90 USD、Docker 45 USD。安全余量不明时禁止启动。
- 队列等待发生在尝试创建之前，单独记录等待和调度探测耗时。正式尝试从准备开始共用 2400 秒，含云端 CLI 探测、解题、换实例和 GT 评分。Agent 解题上限 1800 秒，评分阶段上限 600 秒，均受剩余总时间约束。不要在阶段切换时重置计时。
- 解题和评分使用两个干净实例。禁止向解题 Agent 提供 GT。保留轨迹、patch、实验配置、各阶段耗时、费用和逐项测试结果。所有指定 F2P、P2P 明确通过才算解题成功。
- 不覆盖旧记录。中止、失败或超时后清理实例并核实。清理状态未知时停止后续相关任务并告警。未经授权不重试、不恢复。
- 当前 `job.py` 的预算检查针对 2026 年 12 月试跑。之后要运行大批量实验时需另行核对账期和费用预留，不能删除检查来放行。

## 6. 离线验收清单

建议新增 `test_model_health.py`，用临时目录、假时钟、模拟 HTTP 和模拟启动函数。测试不可读真实密钥、接触正式结果目录、请求外网或申请实例。

- [ ] 同一模型在 Daytona 首次成功后，E2B 和 Docker 在 5 分钟内不再发探测。过期后再查。并发读取只发一次请求，其他模型的状态不会丢失。
- [ ] 模拟 503 → 503 → 超时 → 成功。相邻等待依次为 300、600、900 秒，恢复后计数归零。冷却期间无 HTTP 调用、无沙箱创建、无尝试记录。
- [ ] 429 遵守较长的等待时间。TokenHub 401 暂停并告警，Docker 401 不污染模型状态。参数错误只影响相关组合。
- [ ] 覆盖流式和非流式成功、别名、错误模型、无文本、截断、错误事件、仅工具调用以及 MiniMax 适配器。确认没有快速重发或静默切换。
- [ ] 模型 A 暂缓时 B 继续。全部冷却时能响应 STOP。恢复后 A 只启动一次。旧日志、已开始位置、用户跳过项和预算阻塞都保留原有保护。
- [ ] 正式请求 503 后立即阻止其他平台启动同模型，当前尝试仍清理并归档。GT 失败不影响模型健康。状态文件及日志中不出现模拟密钥、鉴权头或响应正文。
- [ ] 更新 `tokenhub/README.md`，说明如何查看状态、区分暂停原因、修复鉴权后如何恢复检查，以及哪些实验需要人工批准重试。

在装有项目依赖的 Python 环境中运行以下命令。第二条在新增测试文件后运行。本次交接没有执行这些测试。

```bash
python3 -m unittest -v test_tokenhub test_experiment_results
python3 -m unittest -v test_model_health
bash -n tokenhub/run.sh
git diff --check
```

## 7. 历史记录与交付要求

最近批次为 `20261221T235602253506Z`。18 个位置中启动了 15 次，9 次完成评分，其中 3 次解题成功，另有 6 次中止和 3 个位置跳过。历史报告在 `/root/SWERPG-Bench-self-check/results/tokenhub.md`，同目录下有 `attempts.tsv`、`retry.jsonl` 和 `series/20261221T235602253506Z/`。只读参考，不要重新生成或覆盖。

可用 Daytona 的 AC Ultra 500、E2B 和 Docker 的 MiniMax 503 作为模拟故障场景。三次都已启动，不属于等待健康恢复的未启动任务。不要自动补跑。

交付时简述改动文件、验证命令和结果、未验证的真实 API 或云端行为。说明怎样查看哪个模型被暂缓、下次何时检查，以及如何区分渠道中止与 Agent 未解出。
