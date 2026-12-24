# 安装与接入

MCS 的 Python SDK、独立 Agent、MCP 和 Skill 使用同一套 Graph。配置方式取决于由哪个进程调用模型。

| 入口 | 从当前源码安装 | 模型及密钥 | 首次操作 |
| --- | --- | --- | --- |
| Python SDK | `python -m pip install -e .` | 环境变量或当前目录 `.env`，也可显式注入模型对象 | `Memory.from_env()` 后调用 `ingest` |
| 独立 Agent / Web | `python -m pip install -e ".[agent]"` | `MCS_*` 环境变量或当前目录 `.env` | `mcs doctor`，然后 `mcs serve` |
| 服务端驱动 MCP | `python -m pip install -e ".[mcp]"` | `mcs.yaml` 配置模型，在 MCP 子进程环境中提供密钥 | `mcs-mcp --config /absolute/path/mcs.yaml --allow-estimate` |
| 宿主驱动 MCP 和 Skill | `python -m pip install -e ".[mcp]"` | 使用 Claude Code 或 Codex 已配置的账号，MCS 无需额外密钥 | 在目标项目运行 `mcs install-host --host codex --allow-learn`；Claude Code 将 `codex` 改为 `claude` |

安装宿主集成前，可以在安装命令后加 `--dry-run` 查看文件和配置改动。安装后重新打开可信项目，先确认 MCP 工具可见，再请宿主记住一条无敏感信息的项目决定，随后通过查询核对原文。需提交纠错提案时加 `--allow-revise`，审批走 `mcs revisions`。详细步骤和实验状态见 [MCP 与 Skill](mcp-server.md)。

## 配置独立模型

在运行命令的目录复制 `.env.example` 为 `.env`。OpenAI 兼容端点使用以下形式，替换模型和密钥：

```dotenv
MCS_PROVIDER=openai
MCS_MODEL=模型列表中的完整名称
MCS_API_KEY=填你的密钥
MCS_BASE_URL=https://your-provider.example/v1
MCS_DB=./memory.db
MCS_ALLOW_ESTIMATE=1
```

`MCS_BASE_URL` 填 API 根地址，SDK 会追加聊天请求路径。已有进程环境变量优先于 `.env`；密钥放在环境或本地 `.env`，无需写进脚本或 Skill。`MCS_ALLOW_ESTIMATE=1` 用于试用，SDK 可改为显式传入带可信计数器的预算。`mcs doctor` 默认离线，`mcs doctor --live` 可发起一次实时检查。

服务端驱动 MCP 仍需 YAML 模型配置。复制 `mcs.example.yaml` 后，可将对应 `api_key` 写成 `${MCS_API_KEY}`，并将变量注入 MCP 子进程环境。宿主驱动模式直接复用宿主模型。Skill 描述工作流程与权限，MCP 提供实际工具。

## 向量与安装成本

当前的向量索引存储在同一 SQLite 图库内。Python SDK 的 `Embedding` 内置实现通过 HTTP 调用向量模型。可以安装 `python -m pip install -e ".[vector]"`，并在 SDK 里传 `embedding=Embedding(url=...)`。关键词模式可以独立使用。

后续可提供可选的进程内模型适配器，实现与 HTTP 适配器相同的批量 `encode`、向量维度 `dim` 和模型指纹 `fingerprint` 契约。首次启用时下载固定版本的模型，之后从本地缓存加载。向量不可用时走现有关键词回退，保持待索引任务可恢复。模型版本、维度或权重变化需要重建向量索引。进程内向量能力应与宿主账号分开配置，SDK、独立 Agent 和 MCP 共用一份后端实现。这属于待实现方案。

## 联合验收

用同一份小型资料验证每个入口可完成安装、导入、查询、原文核对与重启后再次查询。对有写权限的 MCP/Skill，额外验证记忆写入、纠错提案和人工审批。对启用向量的入口，验证首次建索引、索引可复用、故障期间能走关键词，以及恢复后能补建索引。CLI 和 Web 的离线演示、MCP 协议测试、真实宿主会话验收分别记录。
