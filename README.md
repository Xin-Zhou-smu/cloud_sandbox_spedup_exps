# 云端沙箱实验框架

本仓库提供 Daytona、E2B 和 Docker Cloud Sandboxes 的共享创建、调度、限时、清理与结果归档实现。SWERPG 专用的任务、Agent/模型组合、实验入口和运行结果集中在 [`swerpg/`](swerpg/README.md)。

## 目录

- `tokenhub/` 等平台实现现已归入 `swerpg/tokenhub/`。通用云端 pool 和尝试归档入口仍位于仓库根目录。
- [`swerpg/harbor_tasks/`](swerpg/harbor_tasks/README.md) 保存本地 Harbor 任务生成器及私有题目数据。
- `swerpg/agent_dist/` 保存 Agent CLI 的版本清单和配置。大体积下载包与缓存由目录内 `.gitignore` 排除。
- `swerpg/results/` 保存 SWERPG 实验归档。原始轨迹不纳入 Git。
- `sandbox_resources.json` 保存共享沙箱规格、并发及费用限制。

## 离线检查

从仓库根目录运行：

```bash
python -m unittest -v test_experiment_results test_harbor test_tokenhub test_platform_pools
```

修改实验入口、资源配置或结果结构后，先检查 [`swerpg/AGENTS.md`](swerpg/AGENTS.md) 的运行规则。没有明确实验授权时，只运行离线测试，不创建云端实例。
