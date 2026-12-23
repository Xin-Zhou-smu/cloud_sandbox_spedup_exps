# 仓库协作约定

根目录实现 Daytona、E2B 和 Docker Cloud Sandboxes 的共享基础设施。具体基准的实验配置、任务和结果应集中放在对应的子目录中。目前 SWERPG 规则见 [`swerpg/AGENTS.md`](swerpg/AGENTS.md)。

共享实现读取根目录 `sandbox_resources.json`。新增基准时保留平台 pool 的隔离、统一尝试限时、唯一结果目录和失败清理行为，不把基准专用默认值写进共享入口。

修改后运行受影响的离线测试。除非用户明确授权，不启动云端实例、不发起付费请求、不自动重试。
