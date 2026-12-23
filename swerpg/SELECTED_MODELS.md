# 云端实验可选组合

共 5 个 Agent、4 个模型、8 种组合。每组均需主动选择。指定一个 Agent 和一个模型后，每题依次在 Daytona、E2B 和 Docker Cloud 各运行一次，随后结束。

| 编号 | Agent | 版本 | 模型 | 模型权重 | TokenHub 请求 ID |
|---|---|---|---|---|---|
| 1 | Claude Code | 2.1.316 | Claude Opus 5.5 | 未公开 | `ac-ultra-5-5-standard` |
| 2 | Codex | 0.166.0 | GPT-6.2 Astra | 未公开 | `og-6-2-astra-standard` |
| 3 | OpenCode | 2.2.5 | DeepSeek V4.1 Flash 1214 | 公开（[MIT](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/blob/main/LICENSE)） | `deepseek-v4-1-flash-1214-standard` |
| 4 | OpenCode | 2.2.5 | Kimi K2.7 Code | 公开（[Modified MIT](https://huggingface.co/moonshotai/Kimi-K2.7-Code/blob/main/LICENSE)） | `kimi-k2-7-code-standard` |
| 5 | mini-swe-agent | 2.4.6 | DeepSeek V4.1 Flash 1214 | 公开（[MIT](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/blob/main/LICENSE)） | `deepseek-v4-1-flash-1214-standard` |
| 6 | mini-swe-agent | 2.4.6 | Kimi K2.7 Code | 公开（[Modified MIT](https://huggingface.co/moonshotai/Kimi-K2.7-Code/blob/main/LICENSE)） | `kimi-k2-7-code-standard` |
| 7 | Pi Agent | 1.4.0 | DeepSeek V4.1 Flash 1214 | 公开（[MIT](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/blob/main/LICENSE)） | `deepseek-v4-1-flash-1214-standard` |
| 8 | Pi Agent | 1.4.0 | Kimi K2.7 Code | 公开（[Modified MIT](https://huggingface.co/moonshotai/Kimi-K2.7-Code/blob/main/LICENSE)） | `kimi-k2-7-code-standard` |

调度程序读取 [experiment_matrix.json](experiment_matrix.json)。[TokenHub 接入说明](tokenhub/README.md#可选组合)列出了各组合的接口和允许的返回模型名。
