# Python SDK

这个接口面向通过脚本把资料建成图、随后查询或接入自有 Agent 的开发者。可以在一个脚本里完成导入和查询，也可以按同一路径分两次打开 SQLite 图库。

## 最小示例

在源码目录运行 `python -m pip install -e .`。复制 `.env.example` 为 `.env` 并配置模型，或直接设置环境变量。密钥填写在 `MCS_API_KEY`，自定义端点填写 `MCS_BASE_URL`。完整安装和四种入口的配置见 [安装与接入](integration.md)。

```python
from mcs_agent import Memory

with Memory.from_env("memory.db") as memory:
    result = memory.ingest("./documents", workers=8, resolve_workers=4, progress=print)
    print(result)
    print(memory.query("这些资料之间有哪些关联？"))
```

首次试用可在 `.env` 中设置 `MCS_ALLOW_ESTIMATE=1`。需要严格控制请求窗口时，传入带可信计数器的 `RequestBudget`。也可以通过 `Memory(..., llm=...)` 注入已有模型适配器，或在两种构造方式下用 `embedding=` 接入向量服务。默认使用关键词索引，不要求额外部署向量服务。

## 接口约定

| 接口 | 行为 |
| --- | --- |
| `Memory.from_env(db_path=None, *, budget=None, citation_memory=True, embedding=None, on_trace=None, answerer=None, preference_provider=None)` | 从环境变量或当前目录 `.env`（`MCS_NO_DOTENV=1` 可禁用）读取模型配置。显式预算优先。 |
| `Memory(db_path, *, budget, provider=None, model=None, api_key="", base_url=None, auth_token=None, llm=None, citation_memory=True, embedding=None, on_trace=None, answerer=None, preference_provider=None)` | 显式打开或创建图库。`on_trace` 接收 `ChatTrace`；`answerer` 与 `preference_provider` 可接入独立末轮回答器及偏好规则。 |
| `memory.ingest(path, *, checkpoint=None, chunk_chars=2400, workers=1, resolve_workers=1, progress=None)` | 导入单个 UTF-8 TXT、Markdown 文件，或递归导入目录中的这两类文件（跳过符号链接）。 |
| `memory.ingest_documents(documents, **options)` | 批量导入 `(稳定文档 ID, 原文文本)`，用于自有解析器、数据库或其他来源。支持与 `ingest` 相同的任务选项。 |
| `memory.query(question)` | 使用现有 MemoryAgent 查询，返回答案文本。 |
| `memory.graph` | 原生 `Graph`，可直接使用 `search`、`read_source`、时间线、修订及低层写入接口。 |
| `memory.close()` | 关闭图库。使用 `with` 会自动关闭。 |

## 文档和导入任务

- 单文件使用文件名作为文档 ID，目录使用相对该目录的路径（例如 `policies/retry.md`）。需要跨目录命名空间或接入自定义解析时，使用 `ingest_documents` 显式提供 ID。
- 默认 checkpoint 与图库相邻，例如 `memory.db.ingest/`。它可能包含原文片段和抽取结果。续跑时复用同一图库、文档 ID、内容和 checkpoint，已提交分块会被跳过。内存数据库需显式提供 checkpoint。
- `progress` 接收原生任务状态，包含本次已提交块数 `stored`、剩余块数 `remaining` 与隔离项数量 `rejected`。返回值另外含 `index_ready`。该字段表示向量队列是否清空，未启用向量时可为 `False`，导入结果仍可通过关键词检索。
- 同 ID 的正文变化需要显式版本。批量导入暂不支持版本替换，单文档版本写入可通过 `memory.graph.ingest_document(text, doc, version=...)` 完成。
- PDF、Office 和网页由调用者先解析为文本。文档级撤回、删除、任务取消和异步任务接口留待后续定义。

更多操作见 [API 参考](api-reference.md) 和 [原文溯源](provenance.md)。
