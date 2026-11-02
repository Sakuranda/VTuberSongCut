# 拾歌规范导航

本目录只维护指向现有文件的导航。规则正文只在下面的源文件更新，不在 `.trellis/spec/` 复制或总结成第二份规范。
路径相对于仓库根目录；任务的 `implement.jsonl` / `check.jsonl` 可以直接列出原文件。

| 工作范围 | 唯一来源 |
| --- | --- |
| 开发与贡献、验证要求 | [CONTRIBUTING.md](../../CONTRIBUTING.md)、[开发指南](../../docs/DEVELOPMENT.md) |
| 模块、时间、版本与数据契约 | [架构](../../docs/ARCHITECTURE.md)、[HTTP 契约](../../packages/contracts/openapi.json)；接口变更核对实际路由 |
| 需求与验收、未实现能力 | [路线图](../../docs/ROADMAP.md)、[当前产品/工作区说明](../../README.md) |
| 模型、训练、上游补丁 | [模型说明](../../docs/MODELS.md)、[模型来源](../../packages/contracts/model-source.json) |
| 录制、服务器与资源限制 | [录制](../../docs/RECORDING.md)、[部署](../../docs/DEPLOYMENT.md)、[低配服务器](../../docs/LOW-RESOURCE-SERVER.md) |
| 桌面与发行 | [开发指南](../../docs/DEVELOPMENT.md)、[发行维护](../../docs/RELEASING.md) |
| 源码定位 | [交互架构地图说明](../../docs/architecture/README.md)；以当前代码为准 |

## Pre-Development Checklist

按任务选择上面的原文件阅读，并核对对应实现；无需每次加载所有文档。

## Quality Check

按 `CONTRIBUTING.md`、`docs/DEVELOPMENT.md` 与本任务适用的路线图验收项验证；如有新知识，更新其原始归属文件。
