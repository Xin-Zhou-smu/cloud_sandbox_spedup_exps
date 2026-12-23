# 云端实验

## 单题限时

Daytona、E2B 和 Docker Cloud Sandboxes 每次尝试从准备开始计时，合计最多 40 分钟。调度机通过 `run_attempt.py` 读取 `/root/cloud_sandbox_spedup_exps/sandbox_resources.json`，在创建尝试时把三个限时写入 `metadata.json`。

- `agent_timeout_seconds` 为 1800 秒。通过模型探测后，Agent 从开始解题起最多运行 30 分钟。
- `grading_timeout_seconds` 为 600 秒。进入独立评分阶段后，创建评分实例、应用补丁、运行官方测试和生成评分结果共用 10 分钟。
- `attempt_timeout_seconds` 为 2400 秒。准备、探测、解题、提取补丁、换实例和评分都计入总时间。切换阶段或实例不重置总计时。阶段限时和总限时以先到者为准。例如，进入评分时已用 32 分钟，就只剩 8 分钟。费用保护仍可提前终止实验。

统一从对应目录的 `run.sh` 启动。新入口也必须执行上述限时。超时立即停止实验，退出码为 124。保留已同步文件，在 `metadata.json` 记录 `timed_out`、`timed_out_phase` 和耗时。解题超时不启动评分，评分超时不把未执行的测试计为通过。到时后只允许留档和清理，核实删除失败须告警。不得自动重试。另行重试须新建目录并重新核算预算。

## 平台累计费用硬上限

- 读取 `sandbox_resources.json` 的 `hard_stop_usd`。Daytona 累计 180 USD、E2B 90 USD、Docker Cloud Sandboxes 45 USD。每家单独计算，不互借、不按题或重试重置。计入本项目已发生的试跑、失败、重试、评分及其他平台资源费用。单独结算的 OpenLux 费用另记。
- 每次启动、恢复或重试前核对累计费用，把未结算费用、并行任务已预留费用和本次最坏情况下的费用计入。须给终止及计费延迟留出余量。无法核实安全余量或无法在运行中及时停机时，不启动。禁止把未知费用当零。
- 运行中持续核对。预计将触线就提前终止。达到或超过上限时，立即停止该平台所有本项目任务，取消排队和重试，删除本项目实例并核实。不得为了下载文件或跑完当前题延迟停机。保留已同步的产物，记录预算中止及未执行项。未经用户明确调整，不自动恢复。

## 每题留档和清理

- 每个平台、每道题、每次尝试使用独立的本地目录。不得覆盖旧记录。将解题和评分分到两个干净的云端实例。严禁向解题 Agent 提供 GT patch、GT tests 或参考答案。
- 按 [README 留档清单](README.md#每题留档) 在运行中同步轨迹和日志。正常结束先取回并核验各阶段产物，再删除对应实例并查验。失败、超时、中断也要清理。留档失败时记录缺失项，清理失败时记录实例 ID 并告警，不得报告已释放。

- 创建 Daytona、Docker Cloud Sandboxes 或 E2B 实例时，读取仓库根目录的 `sandbox_resources.json`。每个实例统一使用 4 vCPU、8 GiB 内存，实验磁盘预算最多 10 GiB。不要回退到默认的小规格或自动扩大资源。
- 使用配置指定的 Daytona 快照、Docker REST 请求体和 E2B 私有模板。E2B 当前账户不支持在创建时动态调整 CPU 和内存。
- 磁盘预算包括实验依赖、数据、缓存和结果。运行前在实际工作目录用 `df -Pk .` 核对可用空间，按预算和实际剩余空间中的较小值规划。Docker 和 E2B 没有在此配置中强制磁盘上限。
- 具体用法见 `README.md`。管理密钥只在调度机读取，不提交、不打印、不传入沙箱。先取回结果，再清理本次创建的实例，失败时也要清理。
- 新运行必须按 `result_layout.json` 和 [结果目录规范](README.md#结果目录规范) 在调度机分配唯一目录，先建目录再申请实例。重试须另建目录，禁止复用历史目录或覆盖已归档文件。

## Claude Code 接入 OpenLux

复用或修改 Messages 转发脚本前，阅读 [Claude Code 接口复盘](../swerpg/results/claude-code-interface-review.md)。分别校验模型和传输方式，同时支持流式事件和非流式 JSON。请求、响应都必须匹配指定模型，禁止静默切换。不要把非流式请求或 CLI 的 `unrecognized_model` 警告直接判为模型不符。用转发日志和实际轨迹核实模型，按 GT 结果独立判定解题是否成功。

## 中止与重试

通过 run_attempt.py 统一分配和归档。已完成 GT 评分的尝试进入 completed，即使未解题。中止或缺失可核验评分的尝试进入 incomplete。运行 `python /root/cloud_sandbox_spedup_exps/experiment_results.py` 检查 attempts.tsv 和 retry.jsonl。不得自动重试。确认清理和预算后，按输出的 RETRY_OF 命令新建尝试，保留原记录。更换题目或实验配置时同步更新 experiment_results.py 中的配置及启动入口。

新实验开始时保存当次官方 F2P、P2P 清单，仅供调度机评分核验。逐项检查 ID、日志、计数及退出码，指定测试漏跑或跳过时不得认定评分完整。用例明确失败且评分完整时保留为已完成的解题失败。历史实验按当时清单解释。

调度机重启后运行 `python experiment_results.py`，通过共享文件锁识别中止。仍有进程持锁时不得移动目录。清理状态不明时不得重试。详见 README 的进程中止及官方测试覆盖说明。

## TokenHub 单题实验

### Harbor v2.1 历史批次（已暂停）

用户已于 2026 年 12 月 23 日批准在 `openai__openai-agents-python-1192` 上续跑以下两项。

1. 原批次 `20261222T170215801208Z` 的 Daytona 上，Claude Code + Opus 5.5 因联网搜索中止。允许用 `RETRY_OF=20261222T170217646555Z--9de48e3f621347b3998204be08108690` 手动补跑一次。保留原记录，跳过已完成评分的组合。
2. 本题启用 Kimi K2.7 Code（`kimi-k2-7-code-standard`），分别搭配 OpenCode、mini-swe-agent 和 Pi。使用 `--harbor-scope kimi-only` 的补充批次为 `20261223T004006022362Z`，按 Daytona、E2B、Docker Cloud 的顺序各跑三组，共九组，全局并发为 1。该批次如因环境或接口故障中止，允许排查修复后按原配置使用 `RETRY_OF` 手动补跑。已完成评分的组合不重跑。

每次启动前核对预算和资源清理状态，另建结果目录。本题每次尝试从准备到评分合计最多 1800 秒，其中评分最多 600 秒。以上授权不包含其他重试。

用户随后要求暂停实验。保留原批次的任务编号和 STOP 文件，收到恢复指令后再续跑。

### 新批次

`experiment_matrix.json` 中的 `models` 列出全部 8 个可选组合。没有默认组合。新批次须同时指定 `--agent` 和 `--model`，按 Daytona、E2B、Docker Cloud 顺序跑完该组合后结束。仅当用户明确要求一次跑多组时，Harbor v2.1 才可使用 `--harbor-scope`。每组跑完三个平台再切换下一组，全局并发为 1。单次启动和手动重试也必须按矩阵核对组合，按 `skip_models` 跳过 Qwen Flash 和 GLM 5.2。

DeepSeek 使用 Responses，Kimi 使用 Chat Completions。按已核验的模型名映射检查响应，未知名称必须停止核查。历史试跑配置不授权启动旧组合。同一批次内以平台、模型、CLI 和题号区分结果。通过 tokenhub/run.sh 启动。先核对已完成记录、资源清理和预算。请求模型 ID 固定，按矩阵核对实际返回的模型名及协议结束事件。不要把 HTTP 200 或 /v1/models 返回的清单当作推理成功。服务端缺少渠道时保留原错误，不得切换模型。

使用 agent_dist 中锁定的原始 CLI。只在调用或协议确有不兼容时做最小适配，按组合保存配置、改动原因和验证记录。不得为改善解题结果改写 Agent 提示词或解题策略。历史试跑结果只读保留。详见 tokenhub/README.md。
