# 云端沙箱实验

## 单题限时

Daytona、E2B 和 Docker Cloud Sandboxes 每次尝试从准备开始计时，合计最多 40 分钟。调度机通过 `run_attempt.py` 读取 `/root/cloud_sandbox_spedup_exps/sandbox_resources.json`，在创建尝试时把三个限时写入 `metadata.json`。

- `agent_timeout_seconds` 为 1800 秒。通过模型探测后，Agent 从开始解题起最多运行 30 分钟。
- `grading_timeout_seconds` 为 600 秒。进入独立评分阶段后，创建评分实例、应用补丁、运行官方测试和生成评分结果共用 10 分钟。
- `attempt_timeout_seconds` 为 2400 秒。准备、探测、解题、提取补丁、换实例和评分都计入总时间。切换阶段或实例不重置总计时。阶段限时和总限时以先到者为准。例如，进入评分时已用 32 分钟，就只剩 8 分钟。费用保护仍可提前终止实验。

统一从对应目录的 `run.sh` 启动。新入口也必须执行上述限时。超时立即停止实验，退出码为 124。保留已同步文件，在 `metadata.json` 记录 `timed_out`、`timed_out_phase` 和耗时。解题超时不启动评分，评分超时不把未执行的测试计为通过。到时后只允许留档和清理，核实删除失败须告警。不得自动重试。另行重试须新建目录并重新核算预算。

每个实验实例使用 **4 vCPU、8 GiB 内存、最多 10 GiB 实验磁盘预算**。从仓库根目录读取 [sandbox_resources.json](sandbox_resources.json)。下表记录本账户上一次试跑的结果。

| 平台 | 创建方式 | 工作目录实测可用空间 |
|---|---|---:|
| Daytona | `daytona-large` 快照 | 约 10.00 GiB |
| Docker Cloud Sandboxes | REST 请求指定 4 核、8192 MiB，等同 medium | 27.82 GiB |
| E2B | 私有模板 `experiment-4cpu-8g-10g` | 9.99 GiB |

Daytona 的磁盘总容量为 10 GiB。Docker 和 E2B 由实验自行控制用量，配置文件不会给文件系统加硬限额。E2B 上次启动时距 10 GiB 空闲还差约 9 MiB。依赖、输入、缓存和结果都要计入预算。若任务确实需要整整 10 GiB 空闲，先检查工作目录的可用空间，不足就停止。

## 费用硬上限

按 [AGENTS.md](AGENTS.md) 和 [sandbox_resources.json](sandbox_resources.json) 执行。Daytona、E2B、Docker Cloud Sandboxes 分别在累计 180、90、45 USD 前停止。按原始额度计算，分别保留 20、10、5 USD。各平台独立累计，覆盖解题、评分和重试。账单未更新时连同尚未结算的用量一起估算上界。

**目前这些限额是项目执行规则。现有示例和单题脚本不会自动检查预算。** 不能确认剩余预算或运行中无法保证及时停机时，不执行下方的付费命令。触线立即清理本项目实例，禁止自动重试。

## 每题留档

每次运行在调度机保留独立目录，重跑另建目录。运行中持续保存，实例删除后仍能独立复核。

| 本地文件 | 要保留的内容 |
|---|---|
| `metadata.json` | 平台、题号、运行标识、数据集版本、基线提交和镜像摘要，Agent CLI 版本、实际模型 ID、资源配置、起止时间、各阶段耗时、费用及依据、实例 ID 和清理结果 |
| `prompt.txt`、`agent.jsonl`、`agent.err` | 实际输入、带时间戳的 OpenCode 事件及工具调用轨迹、错误输出。对凭证脱敏 |
| `agent.patch`、`apply.log` | Agent 的原始补丁和干净基线上的应用结果。区分空补丁、未取回和应用失败 |
| `tests.log`、`report.json` | GT 测试原始输出、退出码和官方解析结果 |
| `results.json` | GT 是否通过、F2P 和 P2P 的逐项结果及通过、失败、未执行计数。保留和原始解析不同的原因 |

只有所有指定测试明确通过才算解题成功。基础设施异常、未执行或预算中止单列。没有采集到的信息写明未知，估算费用与账单实查分开记录。不要保存真实密钥或完整环境变量。

## 准备调度机

以下命令从仓库根目录执行。已有凭证时保留原文件。新机器上先填好四个变量，格式见 [credentials.env.example](credentials.env.example)。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install requests python-dotenv daytona==0.242.0 e2b==2.68.0
file="$HOME/.config/cloud-sandbox/credentials.env"
if [ ! -e "$file" ]; then
    install -Dm600 credentials.env.example "$file"
    nano "$file"
fi
```

- [Daytona](https://www.daytona.io/docs/api-keys) 需要 `DAYTONA_API_KEY`，允许创建和删除沙箱。
- [Docker](https://docs.docker.com/sandboxes-api/authentication/) 需要 `DOCKER_API_USERNAME` 和 `DOCKER_API_PAT`，令牌须勾选 Allow Cloud Sandboxes access。
- [E2B](https://docs.e2b.dev/billing) 需要能访问上述私有模板的 `E2B_API_KEY`。当前账户不支持在启动时传入 `cpu_count` 和 `memory_mb`。换项目时先确认模板可见。

## 读取配置和只读检查

现有脚本 `python check_sandbox_access.py` 查询 Daytona 和 E2B 的沙箱列表。Docker 只读检查见下方第二段。

在仓库根目录运行 `python`。在同一个 Python 会话中先粘贴以下准备代码，再选择需要的平台。密钥只留在调度机。

```python
import json
from pathlib import Path
from dotenv import dotenv_values

cfg = json.loads(Path("sandbox_resources.json").read_text())
keys = dotenv_values(Path.home() / ".config/cloud-sandbox/credentials.env", interpolate=False)
cmd = "pwd && df -Pk . && echo $((6*7))"
```

Docker 先执行以下代码换取临时令牌，查询沙箱列表。它不会创建实例。

```python
import requests

auth = requests.post("https://hub.docker.com/v2/auth/token", json={
    "identifier": keys["DOCKER_API_USERNAME"],
    "secret": keys["DOCKER_API_PAT"],
}, timeout=15, allow_redirects=False)
auth.raise_for_status()
docker = requests.Session()
docker.headers["Authorization"] = "Bearer " + auth.json()["access_token"]
url = "https://public-api.docker.com/v0/sandboxes"
listing = docker.get(url, timeout=15)
listing.raise_for_status()
print("Docker sandboxes:", listing.json()["total_count"])
```

## 付费试跑

以下每段会创建一个实例，打印工作目录、磁盘用量和计算结果 `42`，最后删除实例。只运行需要的段落。正式实验时替换 `cmd` 并在单题总时限内设置命令超时，在删除前取回结果。若连接中断或清理失败，到对应控制台按实例 ID 核对并删除遗留实例。

### Daytona

```python
from daytona import Daytona, DaytonaConfig, CreateSandboxFromSnapshotParams

daytona = Daytona(DaytonaConfig(api_key=keys["DAYTONA_API_KEY"]))
box = daytona.create(CreateSandboxFromSnapshotParams(
    **cfg["daytona"], ttl_minutes=2, auto_stop_interval=1, auto_delete_interval=0
), timeout=45)
try:
    print(box.id, box.cpu, box.memory, box.disk)
    result = box.process.exec(cmd, timeout=10)
    print(result.exit_code, result.result)
finally:
    daytona.delete(box, wait=True, timeout=30)
```

### Docker Cloud Sandboxes

先执行上面的 Docker 只读检查。若接口返回 HTTP 202，按响应中的 Location 等待异步操作结束。

```python
import base64
import time
from urllib.parse import urljoin, urlsplit

def wait_docker(response):
    response.raise_for_status()
    if response.status_code != 202:
        return
    location = urljoin(response.url, response.headers["Location"])
    if urlsplit(location)[:2] != urlsplit(url)[:2]:
        raise ValueError("Unexpected Docker operation host")
    for _ in range(60):
        op = docker.get(location, timeout=10)
        op.raise_for_status()
        state = op.json()["status"]
        if state == "succeeded":
            return
        if state in ("failed", "cancelled", "canceled"):
            raise RuntimeError(state)
        time.sleep(1)
    raise TimeoutError("Check Docker console for pending operation")

created = docker.post(url, json=cfg["docker"], timeout=60)
created.raise_for_status()
target = url + "/" + created.json()["id"]
try:
    print(target)
    wait_docker(created)
    result = docker.post(target + "/exec", json={"cmd": ["sh", "-c", cmd]}, timeout=20)
    result.raise_for_status()
    data = result.json()
    print(data["exit_code"], base64.b64decode(data.get("stdout", "")).decode())
finally:
    wait_docker(docker.delete(target + "?force=true", timeout=30))
```

### E2B

```python
from e2b import Sandbox

box = Sandbox.create(**cfg["e2b"], api_key=keys["E2B_API_KEY"], timeout=60)
try:
    print(box.sandbox_id)
    result = box.commands.run(cmd, timeout=10)
    print(result.exit_code, result.stdout)
finally:
    print("E2B killed:", box.kill())
```

控制台入口：[Daytona](https://app.daytona.io/dashboard/sandboxes) · [Docker](https://sandboxes.docker.com/) · [E2B](https://console.e2b.dev/)

## 结果目录规范

在项目根目录运行 `python experiment_results.py`，刷新本地索引，列出所有尝试和可用的手动重试命令。该命令不访问云端。目录遵循 [result_layout.json](result_layout.json)。

```text
/root/SWERPG-Bench-self-check/results/
├── running/        进行中，超过限时仍留在此处的记录需排查
├── completed/      已完成评分，包括未解出的题
├── incomplete/     实验中止或没有可核验的评分，保留所有重试历史
├── attempts.tsv    每次尝试的状态、路径和说明
├── retry.jsonl     尚未重试的中止记录，含阶段或原因、缺失文件、清理状态
└── retry_history.json   历史归档的重试关系
```

三个目录下都按 `实验/数据集/CLI版本--模型/资源/平台/题号/运行编号/` 存储。调度机先创建 running 下的唯一目录，结束后整体移到对应目录。

### 判断进程是否中止

调度进程和本地工作进程共同持有运行目录的 `.owner` 文件锁。每次启动、归档或运行 `python experiment_results.py` 刷新索引时，调度机尝试获取该锁。仍有进程持锁时保留 running。锁已释放但目录还在 running 时，调度机检查已落盘的评分并归档。断电后需在恢复时刷新索引。旧目录没有锁时不自动迁移。

本地进程退出不能证明云端实例已删除。没有清理凭据的中止记录标为 `cleanup=unconfirmed`，不会生成重试命令。先到平台核对实例和快照，确认删除后再更新清理记录并刷新。该机制要求调度机文件系统支持 Linux 文件锁。

### 核对官方测试覆盖

新运行从 [result_layout.json](result_layout.json) 的 `test_source` 按题号读取官方清单，保存到调度机的 `metadata.json.expected_tests`。不得将该清单发给解题 Agent。旧实验不按新清单重新分类。

归档时检查必需文件、pytest 结束摘要和报告退出码。F2P 和 P2P 的用例 ID 必须与各自清单完全匹配，逐条结果还要与 `tests.log`、汇总计数和 `resolved` 一致。指定用例有遗漏、重复、跳过或结果冲突时，记录 `grading_error` 并归入 incomplete。先核查补丁是否删除了用例，再决定是否重试。所有指定用例均有明确结果时，即使有失败也进入 completed。只有全部通过且退出码为 0 才算解题成功。

离线验证运行 `python -m unittest -v test_experiment_results`。

重试前核对费用、清理状态和原配置。索引只为已清理或尚未申请资源的中止记录输出命令。使用命令中的 `RETRY_OF` 关联原运行编号，调度机会验证目录对应的实验配置、创建新编号，并在新 metadata.json 写入 `retry_of`。原目录保持不变。已重试的旧记录保留在 incomplete，不再重复排队。清理未确认时先核查平台。若调度机异常断电，先核实 running 中的进程和实例，禁止仅凭超时自动重启。

- 实验名要说明实验目的。不同实验条件如提示词版本或是否启用澄清应使用不同实验名。相同实验的多个平台共享同一个实验目录。各字段只占一层，禁止空值、路径分隔符、`.` 和 `..`。
- 一次完整尝试共用一个运行编号，解题和评分实例 ID 各自记录。用 UTC 启动时间（精确到微秒）和随机 UUID 生成编号。先独占创建末级目录（`mkdir(exist_ok=False)`），碰撞就换编号，禁止向已有目录写入新尝试。并行运行、失败后重跑和单独复评均如此。复评在 metadata.json 记录来源运行编号和补丁摘要。
- 目录仅存脱敏证据。运行脚本、镜像、依赖包、密钥和环境文件留在目录外。历史记录只读使用。最终结论看 results.json，原始解析看 report.json，逐条核对看 tests.log。每次归档校验文件摘要，缺失项在 metadata.json 明示。

## Claude Code 与 OpenLux

遇到探测成功、解题时报 `wrong model`，先分别核对模型名和 `stream`。参阅 [Daytona 复跑说明及故障记录](/root/SWERPG-Bench-self-check/daytona-claude/README.md)，其中保留了首轮报错、两种响应格式的处理方法和第二轮验证记录。

## TokenHub 三平台串行验证

[Harbor 断网解题试验](tokenhub/README.md#harbor-断网解题试验)仅用 Pi 1.4.0 和 DeepSeek V4.1 Flash 1214 运行 `sympy__sympy-26822`。每次启动 Pi 前检查网络，删除解题实例后另建实例评分。常规批次不会自动启用这个模式。

[固定组合清单](SELECTED_MODELS.md)列出了 4 组 Agent 及版本、模型、权重开放情况和请求 ID。调度程序读取[配置矩阵](experiment_matrix.json)。[常规批次](tokenhub/README.md#三平台串行批次)按 Daytona、E2B、Docker Cloud 的顺序串行运行，每个平台 4 组，共 12 次尝试。另可[单独选择 mini-swe-agent 或 Pi](tokenhub/README.md#可选-agent)，各自支持 DeepSeek V4.1 Flash 1214 和 Kimi K2.7 Code。经单独授权，[三平台并行试跑](tokenhub/README.md#三平台并行试跑)可选 OpenCode 配 Kimi，或用 mini-swe-agent、Pi 中的一个搭配 DeepSeek 或 Kimi。

执行 `python tokenhub/report.py` 只读取本地归档，重建当前批次的报告并打印路径。单模型报告保存在 `results/tokenhub-批次号.md`，全量报告保存在 [results/tokenhub.md](/root/SWERPG-Bench-self-check/results/tokenhub.md)。
