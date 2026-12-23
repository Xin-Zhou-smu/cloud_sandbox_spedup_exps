# mini-swe-agent 和 Pi Coding Agent 离线安装包

按 2026 年 10 月 31 日结束时（UTC）可用的最新稳定版选取，排除预发布、撤回和弃用版本。mini-swe-agent 在 10 月没有发版，2.4.6 之后的 2.4.7 于 12 月 18 日才发布。Pi 使用 `@earendil-works/pi-coding-agent` 项目的官方 Linux x86_64 独立包。

| 工具 | 发布日期（UTC） | 本地安装包 | 解包后的入口 |
|---|---|---|---|
| [mini-swe-agent 2.4.6](https://pypi.org/project/mini-swe-agent/2.4.6/) | 2026-07-23 | [package.tgz](../mini-swe-agent/2.4.6/linux-x64/package.tgz) | `bin/mini` |
| [Pi Coding Agent 1.4.0](https://github.com/earendil-works/pi/releases/tag/v1.4.0) | 2026-10-21 | [package.tgz](../pi/1.4.0/linux-x64/package.tgz) | `pi/pi` |

[版本清单](manifest.json)保存官方来源、发布时间、原包及分发包的 SHA-256。Pi 直接使用官方压缩包。mini 包含独立的 CPython 3.11.15、原版 CLI 和 93 个依赖，目标环境为 Linux x86_64、glibc 2.28 及以上。启动脚本使用包内的 Python，避免改动题目的 Python 环境。[wheel 清单](wheels.lock)按同一截止时间锁定了 94 个文件及其 SHA-256。LiteLLM 1.106.6 调用 Responses 时会加载 mcp，包内已包含该依赖及其所需的库。原始下载缓存放在 `agent_dist/.work/staged-cache/`，大文件不进 Git。

## 本地复验

在仓库根目录使用 Python 3.11+、curl、GNU tar 和本机已有的 Docker 镜像 `python:3.11-slim-bookworm`。

```bash
python3 swerpg/agent_dist/staged/prepare.py --offline
swerpg/agent_dist/staged/verify.sh
tokenhub/verify_clients.sh
```

首次在无缓存的机器上准备时，去掉 `--offline` 下载锁定文件。准备脚本只创建缺失的版本目录。校验脚本在断网、只读、非 root 容器里核对解包内容、CLI 版本、Python 依赖和模型配置。最后一条命令还会让两个原版 CLI 通过沙箱代理接收本地模拟响应，检查探测、工具调用、结果回传和最终轨迹。以上命令不启动云端实验，也不调用真实模型。

## 可选组合

| 模型 | TokenHub 请求 ID | mini 配置 | [Pi 配置](pi/models.json) |
|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | `deepseek-v4-1-flash-1214-standard` | [litellm_response](mini-deepseek.yaml) | `openai-responses` |
| Kimi K2.7 Code | `kimi-k2-7-code-standard` | [litellm](mini-kimi.yaml) | `openai-completions` |

四组均指向沙箱本地代理 `http://127.0.0.1:18431/v1`。Pi 从独立的 `PI_CODING_AGENT_DIR` 读取 `models.json`，设置 `PI_OFFLINE=1`、`PI_TELEMETRY=0` 和 `LOCAL_PROXY_TOKEN=local-only`。mini 先加载内置的 `mini.yaml`，再合并对应的模型配置，保留原版提示词。`openai/` 是 LiteLLM 的接口前缀，实际转发须核对上表中的请求 ID。真实密钥只留在调度机。

[调度程序](../../tokenhub/README.md#mini-swe-agent-和-pi)只上传本次模型的配置。mini 通过 `LITELLM_MODEL_REGISTRY_PATH` 读取[参考价](reference-rates.json)，用于原版 CLI 的 3 美元费用限制。费率来自 LiteLLM 1.106.6 的同系列模型，实际 TokenHub 账单可能不同。Pi 的自定义模型未填写费率，不能把模型费用记为零。
