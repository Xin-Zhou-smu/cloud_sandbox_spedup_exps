# 云端实验 CLI · 2026 年 10 月

另备有 [mini-swe-agent 2.4.6 和 Pi Coding Agent 1.4.0](staged/README.md) 的离线安装包。这两个 CLI 可在 [TokenHub 调度](../tokenhub/README.md#mini-swe-agent-和-pi)中单独选择。下列安装和校验命令只处理原有的三个 CLI。

按 npm 的 UTC 发布时间，各取 10 月最后一个未弃用的正式版本。版本、来源、安装包 SHA-256、npm SHA-512 和可执行文件 SHA-256 见 [manifest.json](manifest.json)。

| CLI | 发布日期（UTC） | Linux x86_64 入口 |
|---|---|---|
| OpenCode | 10 月 30 日 | `opencode/2.2.5/linux-x64/bin/opencode` |
| Codex | 10 月 29 日 | `codex/0.166.0/linux-x64/bin/codex` |
| Claude Code | 10 月 31 日 | `claude-code/2.1.316/linux-x64/bin/claude` |

在本目录执行 `./scripts/download.sh` 下载缺失的 package.tgz，验证后解包。已有的同版本文件会按锁定包还原。需要 Python 3.10+、curl 和 Bash。大文件不进 Git。

执行 `./scripts/verify.sh` 校验归档和已解包的文件，并在断网、只读、非 root 的本地 Docker 容器中核对版本号。默认使用本地已有的 `python:3.11-slim-bookworm`，可用 VERIFY_IMAGE 指定其他本地 Linux x86_64 Python 镜像。

TokenHub 调度机只上传所选 CLI 的 package.tgz，在解题实例中解包。保留 Codex 的 bin、codex-path、codex-resources 目录相对位置。使用只读安装目录、沙箱专用可写 HOME 和绝对路径，按清单传入 auto_update_env，启动前校验哈希与版本。版本不符时停止，不回退到 PATH 中的工具。不要复制本机凭证目录。

此前的单题试跑使用 OpenCode 1.18.15。这里的 OpenCode 为 v2，接入前需重新验证命令行参数、模型配置和轨迹格式。本目录不会改变历史脚本的选版。
