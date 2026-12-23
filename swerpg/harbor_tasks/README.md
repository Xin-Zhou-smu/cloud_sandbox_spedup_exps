# SWERPG v2.1 的 Harbor 任务

本机的 [v2.1/manifest.json](v2.1/manifest.json) 列出 161 题，来自 30 个仓库，其中 Java 83 题、Python 78 题。每个任务在 `v2.1/<instance_id>/` 下。目录包含私有答案和测试，已加入仓库的 `.gitignore`。不要把整个目录上传到解题沙箱。

| 文件 | 用途 |
|---|---|
| `instruction.md` | 原始 `problem_statement`，保留源文件中的换行和反斜杠 |
| `environment/assets/` | 该题声明的公开附件，保留相对路径，压缩包不解压 |
| `task.toml` | 镜像摘要、基线提交、工作目录、资源、断网配置和提交补丁的收集命令 |
| `solution/gold.patch`、`solution/solve.sh` | 本地保存的参考实现，项目实验入口不会上传这两个文件 |
| `tests/` | 仅评分沙箱接收。含测试补丁、重建及测试命令、日志解析器、测试 ID 清单、评分入口和离线 Python |

## 生成和检查

从仓库根目录使用 [Harbor 0.31.0](../tokenhub/requirements-harbor.txt) 环境。已有任务只需执行下面的只读检查。

```bash
.venv/bin/python swerpg/harbor_tasks/build.py --check
```

首次生成使用 `.venv/bin/python swerpg/harbor_tasks/build.py`。生成器拒绝覆盖已有目录。默认数据源是 `/root/SWERPG-Bench/refined_swerpg_2612/v2.1/`，可用 `--source` 指定同一版本的其他路径。输入包括合并 JSONL、两份公开题表、明确列出的附件、参考补丁、官方评分源码及校验和。生成器不读取需求澄清 QA 或 planning GT 文件。评分器的解释器来自 `agent_dist/staged/manifest.json` 锁定的本地缓存。生成时先复制一份，再在任务目录间建立硬链接，移动目录时应保留硬链接。

检查程序比对源文件校验和、题号、原文、附件、补丁和命令，逐题核对两类测试 ID 的顺序、唯一性及交集。它用 Harbor 读取配置，用 Python AST、`bash -n` 和 `git apply --numstat` 检查语法。它不会拉取镜像、应用补丁、执行解析器或运行测试。

`manifest.json` 中的 `dependency_commands` 标出了重建命令含 `pip install`、`npm install`、`poetry install` 或 `--refresh-dependencies` 的题目。共 80 题。该字段只记录命令文本。离线缓存是否齐全、补丁能否应用到镜像里的基线、测试实际能否通过，都需要在获准后另行验证。

## 云端执行与清理

[原单题入口](../tokenhub/README.md) 保留 v1.3。使用 v2.1 时，每批选一道题，指定一个组合或一组配置，按 Daytona、E2B、Docker Cloud 的顺序串行执行。调度机通过 `tokenhub/run.sh` 和 `run_attempt.py` 控制预算、计时和清理。直接使用 Harbor 默认的本机 Docker 后端会绕过这些控制。

| `--agent` | 版本 | `--model` |
|---|---|---|
| `claude-code` | 2.1.316 | `ac-ultra-5-5-standard` |
| `codex` | 0.166.0 | `og-6-2-astra-standard` |
| `opencode` | 2.2.5 | `deepseek-v4-1-flash-1214-standard` |
| `mini-swe-agent` | 2.4.6 | `deepseek-v4-1-flash-1214-standard` |
| `pi` | 1.4.0 | `deepseek-v4-1-flash-1214-standard` |
| `opencode` | 2.2.5 | `kimi-k2-7-code-standard` |
| `mini-swe-agent` | 2.4.6 | `kimi-k2-7-code-standard` |
| `pi` | 1.4.0 | `kimi-k2-7-code-standard` |

8 组均为可选项。单组运行须同时指定 `--agent` 和 `--model`。下例只跑 Codex + GPT-6.2 Astra，三个平台各一次，完成后停止。示例会创建收费实例。仅在获得实验授权、核对预算和上轮清理记录后执行。

```bash
.venv/bin/python swerpg/tokenhub/serial.py --start --harbor --task-id sympy__sympy-26822 \
  --agent codex --model og-6-2-astra-standard
```

只有明确要运行多组时才使用 `--harbor-scope` 替换 `--agent` 和 `--model`。每组依次跑完 Daytona、E2B、Docker Cloud，再切换下一组。调度机将题号、组合和顺序写入批次的 `matrix.json`。每道题的每次尝试有单独的归档目录。

| 范围 | 每个平台运行的组合 | 三平台共计 |
|---|---|---|
| `without-kimi` | 表中前 5 组 | 15 次 |
| `kimi-only` | 仅 Kimi 配 OpenCode、mini-swe-agent 和 Pi | 9 次 |
| `all` | 全部 8 组 | 24 次 |

新批次不跨批次去重。已运行部分组合时，选择 `all` 会重复运行这些组合。旧批次继续按原有平台顺序和编号读取。

多组合批次遇到评分不完整时暂停。查明原因、确认资源释放并核对预算后，可以使用 `.venv/bin/python swerpg/tokenhub/serial.py --continue-unstarted` 继续未启动的组合。该命令跳过已有记录，补跑需另行授权并使用 `experiment_results.py` 输出的 `RETRY_OF` 命令。

Codex 关闭内置联网搜索。Claude Code 通过 `--disallowedTools WebSearch WebFetch` 禁用网页搜索和抓取。转发器接受本地工具声明，拒绝服务端搜索、远程 MCP 和复用对话。OpenCode 的私有服务需要临时端口。启动前检查容器的网络接口，除回环网卡外，其他接口必须停用且没有 IP 地址。所有 CLI 保留 UDP 和原始套接字限制。

1. [云端适配器](cloud.py) 在新沙箱内访问该沙箱的 Docker 服务，按摘要拉取镜像。沙箱缺少 Docker 时，[准备脚本](docker_host.sh) 在云端使用系统软件源安装运行时和客户端。调度机不拉取镜像，也不生成镜像压缩包。沙箱需要支持网络隔离，能访问镜像仓库并有足够的磁盘，准备失败时停止。
2. 解题容器使用 `--network none`，不挂载外层的 Docker 套接字。上传公开附件，核对基线，清理旧报告和 Git 历史。模型请求由调度机转发。探测和解题前分别检查网络隔离。轨迹、错误输出和提交补丁写回本地后，删除解题沙箱并确认删除。
3. 评分用另一个新沙箱重新拉取同一摘要的镜像。评分容器同样断网，只应用官方测试补丁和本次提交的补丁。重建时 pip 使用镜像中已有的构建依赖，实际命令写入 `verifier.command`。官方解析器逐项检查需要修复的测试（F2P）和必须保持通过的测试（P2P）。指定测试漏跑或跳过、清理失败、命令异常、日志或清单核对失败时，按评分不完整处理。
4. 调度机按[结果目录规范](../README.md#结果目录规范)保存本次尝试。除常规文件外，保留两阶段镜像日志、`stage_exit_codes.json`、`rebuild.log`、`test.log`、`status.json` 和 `reward.txt`。核验完成后删除评分沙箱，连同本题的容器和镜像缓存一起清除。超时、中断或缺件时，监督进程仍按本次实例 ID 清理。无法确认删除时记录 `cleanup=unconfirmed` 并告警。

v2.1 入口按本次指定的单题总限时，将准备、探测、解题、换实例和评分共用的时间上限设为 1800 秒。解题最多 1800 秒，评分最多 600 秒，均受剩余总时间限制。原有 v1.3 配置不变。

Harbor v2.1 也可按平台启动独立 pool。调度命令支持 `--platforms daytona,e2b,docker`，并通过 `--tasks` 指定各 pool 使用的同一组题目。平台间分别保存批次和停止标记，按 Daytona 25、E2B 10、Docker Cloud 10 的配置上限运行。各沙箱使用 4 vCPU 和 8 GiB 内存，磁盘预算最多 10 GiB。E2B 和 Docker Cloud 不对该磁盘预算提供硬上限保证。
