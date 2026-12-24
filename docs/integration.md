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

默认以关键词检索，向量索引保存在同一 SQLite 图库。源码安装后可直接在进程内运行 BGE-M3，无需启动额外服务。

```bash
python -m pip install ".[local]"
mcs models pull bge-m3 --source modelscope
mcs models list
mcs demo --embedding local --lang zh
```

预下载可省略。第一次编码时自动从 [Hugging Face](https://huggingface.co/Xenova/bge-m3/tree/main/onnx) 下载，失败时尝试 [ModelScope](https://www.modelscope.cn/models/Xenova/bge-m3)。下载使用文件锁、断点续传和 SHA-256 校验。默认缓存目录为 `~/.cache/mcs/bge-m3/<revision>`，可设置 `MCS_MODEL_CACHE` 更换缓存根目录。`MCS_MODEL_SOURCE` 支持 `huggingface`、`modelscope`、`auto` 和提供同样文件的 HTTPS 根地址。`MCS_OFFLINE=1` 禁止下载向量模型，LLM 和显式 HTTP 服务仍按各自配置运行。

CLI 的 `--embedding`、Python 的 `embedding=` 和环境变量 `MCS_EMBEDDING` 使用同一套模式。Web、`Memory.from_env()` 和 MCP 可通过环境变量启用，宿主启动的 MCP 需在宿主进程环境中设置。显式构造 `Graph`、`Memory` 或 `create_agent` 时直接传模式。

| 模式 | 行为 |
|---|---|
| `local` | 安装 `[local]`，按需加载 CPU 模型。同一进程内共享推理会话 |
| `http` | 安装 `[vector]`，使用 `MCS_EMBEDDING_URL` 或默认的 `http://127.0.0.1:11345/v1/embeddings`。旧参数 `--vectors` 保留 |
| `auto` | 有显式 URL 时用 HTTP，否则在已安装本地依赖时用内嵌模型，其余情况用关键词 |
| `off` | 仅关键词，默认不下载模型 |

要复用已有 storyteller-embed INT8 权重，设置 `MCS_MODEL_DIR` 指向含 `int8/model.int8.onnx` 和 `onnx/tokenizer.json` 的 BGE-M3 根目录。也支持直接指定公开版的根目录，内含 `onnx/model_int8.onnx` 和 `tokenizer.json`。自定义目录只读，仅接受校验通过的版本。

本机原版与公开版量化权重不同，向量不能混用。切换权重后，在可写图库上执行 `mcs reindex --db memory.db --embedding local`，无需重新抽取文档。只读 MCP 仅使用已匹配的索引。模型暂时不可用时，查询回退到关键词，待索引任务保留。可用 `mcs doctor --live` 检查当前环境。

## 联合验收

用同一份小型资料验证每个入口可完成安装、导入、查询、原文核对与重启后再次查询。对有写权限的 MCP/Skill，额外验证记忆写入、纠错提案和人工审批。对启用向量的入口，验证首次建索引、索引可复用、故障期间能走关键词，以及恢复后能补建索引。CLI 和 Web 的离线演示、MCP 协议测试、真实宿主会话验收分别记录。
