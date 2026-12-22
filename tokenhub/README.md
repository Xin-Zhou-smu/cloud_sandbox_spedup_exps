# TokenHub 单题验证

## Harbor 断网解题试验

本入口只跑 [sympy__sympy-26822](tasks/sympy__sympy-26822/task.toml)。调度机通过 Harbor 0.31.0 读取原题、创建解题环境、执行网络检查并回收实例。项目的 [Harbor 自定义环境](harbor_solver.py) 使用原有云平台接口，保留 Daytona 的题目快照、E2B 私有模板和 Docker Cloud REST v0 资源配置。评分沿用独立实例，解题端没有 Harbor 的验证器、官方测试补丁或参考答案。

| 平台 | 解题实例创建时的网络限制 |
|---|---|
| Daytona | 指定 `network_block_all=True`，连接时核实返回值 |
| E2B | 指定 `allow_internet_access=False` |
| Docker Cloud | 通过 `policy_ids` 只给本次实例绑定拒绝 TCP 和 UDP 的策略，核对 `deny_all` 及域名、IPv4、IPv6 规则。核实实例删除后再删除策略 |

调度机编译 [solver_guard.c](solver_guard.c)。Linux 的 seccomp 限制 Pi 及其子进程创建 UDP 和原始套接字，防止直接发出 DNS 查询。内核支持网络 Landlock 时，TCP 连接还会限制在本地代理使用的 18431 端口。平台的公网限制始终开启。Pi 只连接 `127.0.0.1:18431`。调度机通过文件通道取回请求，核对模型和工具类型，再向 TokenHub 发出请求。真实密钥只留在调度机。

在仓库根目录准备 Python 3.13 独立环境。调度机使用 Linux x86-64，需要能静态链接的 C 编译器、Linux 头文件以及前述单题脚本和离线包。以下命令只做安装和本地检查。

```bash
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r tokenhub/requirements-harbor.txt
.venv/bin/python -m unittest -q
bash tokenhub/verify_clients.sh --harbor
```

以下命令会启动新批次并产生费用。仅在获准、核对预算和清理状态后执行。调度机依次调用 `tokenhub/run.sh ... --harbor`，顺序为 Daytona、E2B、Docker Cloud，每个平台一次。沿用解题 30 分钟、评分 10 分钟、整次尝试 40 分钟的限制。

```bash
.venv/bin/python tokenhub/serial.py --start --harbor --agent pi --model deepseek-v4-1-flash-1214-standard
```

调度机在模型探测和正式解题前各检查一次网络。回环不可用、能访问公网、DNS 未受限或检查结果缺失都会中止。检查记录为 `network-probe.json` 和 `network-agent.json`，`tcp_control` 标明是否启用 Landlock。`offline-pytest.log` 保存基线仓库自带的一项测试结果。两次检查只证明当时测到的行为。

取回补丁并核实解题实例删除后，调度机创建新评分实例，核对两个实例的 ID 不同、Git 文件树相同，再应用补丁和官方测试。运行 `.venv/bin/python tokenhub/report.py` 查看当前批次报告路径。若获准重试，使用 `.venv/bin/python experiment_results.py` 为原记录生成的含 `--harbor` 的命令。

## 固定组合

[实验矩阵](../experiment_matrix.json) 的 `models` 固定以下 4 组。每个平台按表中顺序运行。全量批次共 12 次尝试。

| Agent 及版本 | 模型 | TokenHub 请求 ID | 已核验的返回别名 |
|---|---|---|---|
| Claude Code 2.1.316 | Claude Opus 5.5 | `ac-ultra-5-5-standard` | `claude-opus-5-5` |
| Codex 0.166.0 | GPT-6.2 Astra | `og-6-2-astra-standard` | `gpt-6.2-astra` |
| OpenCode 2.2.5 | DeepSeek V4.1 Flash 1214 | `deepseek-v4-1-flash-1214-standard` | `deepseek-v4-1-flash-261214` |
| OpenCode 2.2.5 | Kimi K2.7 Code | `kimi-k2-7-code-standard` | `kimi-k2.7-code` |

单次启动和手动重试可以选择上表或下节的可选组合。Qwen Flash 和 GLM 5.2 已停用，MiniMax M4 和 Grok 已移出矩阵。历史批次沿用各自的配置快照和编号。[原 11 个试跑组合](experiment_matrix.pilot.json)仅供查阅。

仅使用原始版本的安装包。调度机校验包和云端可执行文件的 SHA256，使用专用目录和本地转发地址。Claude Code 使用 Messages，OpenCode + Kimi K2.7 Code 使用 [Chat Completions](adapters/opencode--kimi-k2-7-code-standard.json)，Codex 和 OpenCode + DeepSeek 使用 Responses。调度机只向 TokenHub 发送矩阵中选定的请求 ID。响应模型名需与请求 ID 或该 ID 实测对应的名称一致。HTTP 200 仍要检查结束事件。密钥仅从调度机的 /root/.env.tokenhub 读取。

## 可选 Agent

[mini-swe-agent 2.4.6 和 Pi Coding Agent 1.4.0](../agent_dist/staged/README.md) 各自支持上表中的 DeepSeek 和 Kimi。调度机读取 `optional_agents`，只有显式指定 CLI 才会运行。两个 CLI 都用 Responses 调用 DeepSeek，用 Chat Completions 调用 Kimi。Pi 使用流式响应，mini 使用非流式 JSON。

| 获准运行的范围 | 启动命令 |
|---|---|
| mini 配两款模型，三平台串行，共 6 次 | `python tokenhub/serial.py --start --agent mini-swe-agent` |
| Pi 配 Kimi，三平台串行，共 3 次 | `python tokenhub/serial.py --start --agent pi --model kimi-k2-7-code-standard` |
| 只在 E2B 运行一次 Pi 配 DeepSeek | `bash tokenhub/run.sh e2b pi deepseek-v4-1-flash-1214-standard` |

串行批次的 `--agent` 可填 `mini-swe-agent` 或 `pi`，`--model` 可选其中一个请求 ID。调度机在批次配置中保存选择，按 DeepSeek、Kimi 的顺序编号，报告写入 `results/tokenhub-批次号.md`。经单独授权，mini 和 Pi 都可配其中一款模型做三平台并行试跑。

两个 CLI 在独立目录里探测，再到 `/testbed` 读取原题。Pi 探测要求只回复 `OK`。mini 要求调用 bash，因此探测先执行 `echo OK` 再提交。解题时保留 CLI 内置提示词。mini 用 [LiteLLM 参考价](../agent_dist/staged/reference-rates.json)执行默认的 3 美元费用检查，实际 TokenHub 费用以账单为准。

在仓库根目录运行 `tokenhub/verify_clients.sh` 可在断网容器中用模拟响应验证四组配置。检查覆盖请求路径、模型名、工具调用和回传、正常结束及轨迹格式。2026 年 12 月 22 日，mini-swe-agent 和 Pi 各自搭配 DeepSeek 和 Kimi，四组均在三平台通过了真实模型探测。

## 三平台串行批次

仅在获得新批次授权后，按获准的范围选择命令。调度机依次运行 Daytona、E2B、Docker Cloud，全局并发为 1。上组清理完毕后才启动下一组。清理状态不明或预算不足时停止调度。

| 范围 | 启动命令 | 汇总报告 |
|---|---|---|
| 只跑 OpenCode + Kimi K2.7 Code，每个平台一次 | `python tokenhub/serial.py --start --model kimi-k2-7-code-standard` | `results/tokenhub-批次号.md` |
| 每个平台运行固定的 4 组 | `python tokenhub/serial.py --start` | `results/tokenhub.md`，替换上次全量汇总，保留旧证据目录 |

`results/tokenhub-current` 记录当前批次号。`results/series/批次号/` 保存本轮配置和按原位置编号的启动日志。默认串行批次中，OpenCode 配 Kimi 对应 `04.log`、`08.log`、`12.log`。单模型批次在 `matrix.json` 的 `selected_model` 中保存完整请求 ID，继续未启动任务时沿用该选择。已启动的任务不会自动重跑。在批次目录创建 `STOP` 可阻止下一组启动。

## 三平台并行试跑

三平台并行试跑需单独授权。每批只启动一个组合，各平台各跑一次。以下命令按授权范围选择一条。

```bash
python tokenhub/serial.py --start --model kimi-k2-7-code-standard --parallel-platforms
python tokenhub/serial.py --start --agent mini-swe-agent --model deepseek-v4-1-flash-1214-standard --parallel-platforms
python tokenhub/serial.py --start --agent mini-swe-agent --model kimi-k2-7-code-standard --parallel-platforms
python tokenhub/serial.py --start --agent pi --model deepseek-v4-1-flash-1214-standard --parallel-platforms
python tokenhub/serial.py --start --agent pi --model kimi-k2-7-code-standard --parallel-platforms
```

调度机通过 `tokenhub/run.sh` 并行启动三次尝试，每个平台只允许一个任务。三个任务共享全局锁和组合锁，其他批次和普通单次启动不能同时运行。各平台独立核算预算、计时、留档和清理。每次尝试从准备开始共用 2400 秒。解题最多 1800 秒，评分最多 600 秒，均受剩余总时间约束。某个平台中止后不自动重试。

批次目录的 `01.log`、`02.log` 和 `03.log` 分别对应 Daytona、E2B 和 Docker Cloud。三个任务结束后，调度机生成 `results/tokenhub-批次号.md`。并行启动后，`STOP` 只会阻止尚未通过预检的任务。要中止已启动的任务，向本批次对应的 `run_attempt.py` 进程发送 `SIGTERM`，等待清理结束并核实删除状态。

## 单次启动

本机需要 /root/SWERPG-Bench-self-check 下的 daytona-codex、daytona-single、daytona-hub、docker-single 和 e2b-single。使用此前单题脚本的 Python 环境，安装 daytona、e2b、requests、python-dotenv。Daytona 从 Docker Hub 创建临时快照。Docker 和 E2B 使用此前从相同镜像导出的 repo.tgz、python.tgz，E2B 还需要 runtime.tgz 和 python-e2b。脚本不会在本机拉镜像。各平台系统环境不同，不能用单题耗时判断模型速度。

先核对费用、可用配额、上轮清理和 [结果索引](/root/SWERPG-Bench-self-check/results/attempts.tsv)。仅在授权运行时执行以下命令。三个参数依次是平台、CLI、模型。重复组合将被拦截。

```bash
PY=/path/to/python bash tokenhub/run.sh docker codex og-6-2-astra-standard
```

普通单次启动独占全局锁。任务切换时先核实上一对实例已释放。每次实验总限时 2400 秒，使用 4 vCPU、8 GiB、10 GiB 磁盘预算。当前用量核算仅覆盖本次 2026 年 12 月试跑，按历史每次至少预留 1 美元并另留 5 美元余量。扩大规模或跨月前重新对账。费用估算按实例创建至删除的时长，Docker 每小时 0.28 美元，E2B 每秒 0.000092 美元，Daytona 以用量接口复核。不包括模型和快照费用。

## 验证与排障

- 运行 `python tokenhub/report.py` 从本地归档生成当前批次的汇总并打印报告路径。每次尝试均保留独立目录。已完成评分但没有解出题目时不重试。
- 查看 api.jsonl 核对请求、返回模型、结束事件和服务端报告的用量。agent.command 为启动命令，agent.jsonl 为 CLI 轨迹。原始补丁和独立评分日志分别为 agent.patch 和 tests.log。缺少 GT 结果时先读 setup.log 和 solve.log。
- Pi 的 agent.jsonl 保存原始事件。mini 的 agent.traj.json 保存完整轨迹，agent.jsonl 按消息逐行导出，agent.stdout 保存终端输出。adapter.json 和对应配置文件记录本次使用的接口和参数。
- E2B 首轮复用 /tmp/question 时，文件接口报 permission denied。探测和解题现分别使用 /tmp/question-probe 与 /tmp/question-agent。此次修复仅涉及调度机。
- 中止后运行 `python experiment_results.py` 查看重试命令。仅在确认资源清理、重新核对预算且获得重试授权后使用。不要复用旧目录。

## 本次实测的兼容性差异

- 旧试跑中的 [OpenCode + GLM 5.3](adapters/opencode--glm-5-3-standard.json) 遇到 HTTP 400 InvalidParameter，移除 `reasoning.effort=none` 后恢复。该规则只用于 5.3。
- TokenHub 可能在 HTTP 200 的流中返回错误。AC 的首批请求显示当前分组没有可用渠道，恢复后云端和独立探测均返回 claude-opus-5-5。矩阵记录的是响应名，不能据此独立证明后端身份。遇到未知名称时停止并重新核实。
- Docker 的管理凭证曾在一次较长的解题过程中返回 401。docker_auth.py 每 600 秒或遇到 401 时刷新调度机的管理凭证。使用只读实例列表请求验证刷新成功。没有重跑中止的 Codex + Qwen。
- Codex + DeepSeek 曾遇到上游 502。仅在网关返回 502、503 或 504 且没有收到模型事件时允许同一请求最多重发两次。不得因此自动重启实验。
- [单题限时](../README.md#单题限时)从准备开始计算。探测通过后开始解题计时，创建评分实例前开始评分计时。超时退出码为 124，`timed_out_phase` 标记 `agent`、`grading` 或 `attempt`。历史记录沿用当时的限时。
- 运行 `python tokenhub/daytona_usage.py` 可查询已结束的 Daytona 实例并保存 [平台返回的费用](/root/SWERPG-Bench-self-check/results/tokenhub-daytona-usage.json)。[Docker 价格](https://www.docker.com/c/sbx-promo/) 和 [E2B 价格](https://e2b.dev/pricing) 用于估算另外两家的计算费用。


## 历史模型预检记录

- 2026-12-22 调度机用 `gk-4-7-standard` 请求 Responses。带 `reasoning.effort=none` 时收到 HTTP 400 `unsupported_value`。仅省略这个值后，收到 `grok-4.7`、可见回答 `OK` 和 `response.completed`。Grok 4.7 已移出矩阵，原适配规则保存在[试跑记录](/root/SWERPG-Bench-self-check/results/series/20261222T033215493196Z/compatibility.json)中。
- Qwen Flash 的 Responses 返回 qwen3.8-flash。
- 2026-12-22 调度机向 Responses 发送 `glm-5-2-standard` 和 `reasoning.effort=none`，收到 `glm-5.2`、可见回答 `OK` 和 `response.completed`。OpenCode 2.2.5 直接使用原始请求。
- Kimi K2.7 Code 的 Responses 返回 response.failed，提示当前模型没有启用 Agent 能力。Messages 探测成功返回 kimi-k2.7-code、tool_use 和 message_stop，但正式 CLI 探测及单独请求均未得到可见文本。Chat Completions 可分别返回文本和工具调用，当时改用内置 openai-compatible 提供器。
- 2026-12-22 [Kimi 三平台试跑](/root/SWERPG-Bench-self-check/results/tokenhub-20261222T040118653121Z.md)使用 OpenCode 2.2.5 和 Chat Completions。三个平台均通过探测、提交补丁并完成评分，均未通过目标测试。此次仅对 `sympy__sympy-26822` 临时配置了 `parallel_trial`，试跑结束后已移除该字段。随后将 OpenCode + Kimi K2.7 Code 纳入固定组合。

经明确授权继续当前批次时，先核实并移走 STOP 文件，运行 `python tokenhub/serial.py --continue-unstarted`。保留原编号，只启动没有历史记录且未停用的任务。
