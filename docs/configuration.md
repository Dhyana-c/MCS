# 配置说明

[文档索引](INDEX.md) · [上手指南](getting-started.md) · [API 参考](api-reference.md) · [迁移与兼容边界](migration.md)

MCS 当前支持三类配置入口：环境变量（CLI 与 Web 服务）、`AgentConfig.from_file(agent.yaml)` 和兼容旧配置的 `MCSConfig.from_file(mcs.yaml)`。YAML 读取需要可选依赖 `pip install -e ".[yaml]"`。

## 1. CLI 环境变量（`python -m mcs`）

CLI **默认自动读取 `.env`**（可设 `MCS_NO_DOTENV=1` 禁用），也可直接在当前进程环境中设置：

| 变量 | 用途 | 备注 |
|---|---|---|
| `MCS_MODEL` | 模型名 | 写图、查询、维护、迁移等付费操作必填 |
| `MCS_API_KEY` | API 密钥 | `--provider ollama` 时可留空 |
| `MCS_BASE_URL` | OpenAI / Anthropic 兼容端点 | 可选，覆盖 provider 默认地址 |
| `MCS_AUTH_TOKEN` | Claude Bearer 授权 | provider 为 `claude` 时读取，对所有走统一配置的入口生效（ingest / maintain / supplement / migrate、`mcs query`、`mcs serve`、`mcs doctor --live`） |
| `MCS_LLM_TIMEOUT` | 单次 LLM 请求超时（秒） | 可选，默认 600；对所有模型适配器生效 |
| `MCS_LLM_RETRIES` | 瞬时网络/429/5xx 错误重试次数 | 可选，默认 2（非负整数）；失败先归还预算预留再退避重试，鉴权/额度错误不重试 |
| `MCS_EMBEDDING` | 向量后端模式（`auto`/`local`/`http`/`off`） | `mcs serve` 也支持 `--embedding` / `--vectors` 覆盖 |

常用 CLI 标志：`--provider`（`deepseek` / `openai` / `claude` / `ollama`）、`--thinking`（`enabled` / `disabled`，仅 OpenAI 兼容适配器）、`--window` / `--working` / `--output` / `--total`、`--allow-estimate`（启用 UTF-8 字节估算）、`--vectors`、`--auto-split`、`--trace-db`。

## 2. `AgentConfig` YAML（`agent.yaml`）

`AgentConfig.from_file(path)` 读取以下字段并直接构建原生 `Graph` + `MemoryAgent`：

```yaml
llm:
  provider: deepseek            # deepseek / ollama / claude / openai
  model: deepseek-chat
  api_key: ${MCS_API_KEY}       # 支持 ${VAR} 环境变量插值（缺失立即报错）
  base_url: https://api.deepseek.com
  # auth_token: ...             # 仅 claude

db_path: memory.db              # 相对路径按 agent.yaml 所在目录解析
# mcs_config: mcs.yaml          # 可选：指向独立 mcs.yaml（相对路径按 agent.yaml 目录解析）
# storage: graph                # 仅接受 null 或 "graph"
thinking: disabled              # 可选：enabled / disabled（仅 OpenAI 兼容）
view_bytes: 12000                 # 可选；不传时若配置了 mcs_config 则沿用其 token_budget
auto_split: false
auto_revise: false
allow_learn: false
evidence_guidance: false
# trace_path: trace.db
# embedding: {}                 # 传任意真值或参数 dict 启用本地 BGE-M3 向量服务
request_budget:
  window: 50000
  working: 50000
  output: 4096
  total: 262144
  strict: false                 # 无 counter 时需显式设为 false 才能跑本地估算
context_budget: null
max_turns: 12
summary_budget: 1000
tools:
  enabled: null                 # null 表示启用默认工具集；可传子集列表
  params: {}                    # 按工具名覆盖默认参数
```

> **注意**：`AgentConfig.from_file` 已支持 `${VAR}` 环境变量插值（引用缺失时 fail-fast），相对 `mcs_config` 和 `db_path` 会按配置文件所在目录解析。不要把真实密钥硬编码进仓库内的 `agent.yaml`。

## 3. `MCSConfig` 兼容 YAML（`mcs.yaml`）

`MCSConfig.from_file(path)` 保留原有解析规则（`preset` 铺底、两层深合并 `plugin_configs`、`${VAR}` 环境变量插值且缺失即 fail-fast）。但构建期 `MCSBuilder._validate()` 会**拒绝所有无法映射到单一 `Graph` 的旧选项**：

```yaml
preset: knowledge_graph
write_llm: deepseek
read_llm: deepseek
token_budget: 8000              # 映射为 Graph.view_bytes（至少 256）
plugin_configs:
  deepseek_llm:
    model: deepseek-chat
    api_key: ${DEEPSEEK_API_KEY}
    # 支持键：model / api_key / base_url / auth_token / think
  sqlite_storage:
    path: memory.db
```

### 字段兼容与拒绝清单

| 配置项 | 当前行为 |
|---|---|
| `write_llm` / `read_llm` | `read_llm` 留空时默认与 `write_llm` 一致；非空时必须相同，且 `write_llm` 限定为 `deepseek_llm`、`claude_llm`、`ollama_llm` |
| `plugin_configs.<llm>` | 仅支持 `model`、`api_key`、`base_url`、`auth_token`、`think`；未知键抛 `NotImplementedError` |
| `plugin_configs.sqlite_storage.path` | 映射为 `Graph` SQLite 路径；在 `mcs-mcp --config`、`AgentConfig.from_file()` 与 `mcs serve`（`MCS_CONFIG`）下相对路径均按 `mcs.yaml` 所在目录解析（直接调 `MCSConfig.from_file()` 时保持纯叠加，不做路径改写）；指向旧插件库时拒绝打开 |
| `token_budget` | 映射为 `Graph.view_bytes`（至少 256）；经 `AgentBuilder(mcs_config=...)` 构建时仅在显式传入 `view_bytes` 时才会覆盖 |
| `shared_plugins` / `write_plugins` / `read_plugins` | 仅允许默认内置名集合；任何自定义或 import-path 插件抛 `NotImplementedError` |
| `prompt_overrides` | 非空即抛 `NotImplementedError`（不静默忽略） |
| `auto_persist: false` | 抛 `NotImplementedError`（原生 `Graph` 每次写入同步提交） |
| `max_rounds != 5` / `max_accumulated_nodes != 1000` | 抛 `NotImplementedError`（旧遍历限制无原生等价项） |
| 其他 `plugin_configs.*` 非空配置 | 抛 `NotImplementedError` |

> YAML 解析仅允许可信来源输入。`prompt_overrides` 中的 `parser` 字符串仍会经 `import_from_path` 解析，因此不要加载陌生来源的配置文件。

## 4. `mcs-agent` 与 `mcs-mcp` 环境变量

### `mcs-agent`（`mcs-agent` / `python -m mcs_agent`）

与 `mcs` CLI 共用第 1 节的统一 `MCS_*` 变量（默认自动读取 `.env`）；旧的 `AGENT_LLM_*` 名称仅作回退，`MCS_CONFIG` 只在 `mcs serve` 的传统 YAML 路径下可选使用。

| 变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `MCS_MODEL` / `MCS_API_KEY` | 付费操作必填 | 模型默认按 provider（`deepseek` 为 `deepseek-v4-flash`） | 统一模型配置；`AGENT_LLM_MODEL` / `AGENT_LLM_API_KEY` / `AGENT_LLM_BASE_URL` 为旧名回退 |
| `MCS_PROVIDER` / `AGENT_LLM_PROVIDER` / `MCS_LLM_PROVIDER` | 否 | `deepseek` | `MCS_PROVIDER` 优先级最高；可选 `deepseek` / `ollama` / `claude` / `openai`（配合 `mcs_config` 时注意 `MCSBuilder` 约束） |
| `MCS_CONFIG` | 否 | — | `mcs serve` 传统 YAML 路径及 `mcs-mcp` 默认配置文件路径 |
| `MCS_ALLOW_ESTIMATE`（或 `--allow-estimate`） | 是（CLI） | 未开启 | 设为 `1`/`true`/`yes`/`on` 或传 `--allow-estimate` 显式启用 UTF-8 字节预算估算；否则启动时拒绝 |

### `mcs-mcp`（`python -m mcs_mcp`）

通过 `--config /path/to/mcs.yaml` 或环境变量 `MCS_CONFIG` 指定配置，并通过 `--allow-estimate` 或 `MCS_ALLOW_ESTIMATE=1` 启用本地字节估算（否则启动阶段报错退出）。无需 `AGENT_LLM_*` 变量：服务端自动从 `MCSConfig.plugin_configs` 中识别 `{deepseek,ollama,claude}_llm`（多候选时按 `write_llm` 消歧）构造 `MemoryAgent`。

## 5. 默认 Provider 端点

| provider | 默认 `base_url` | 适配器 |
|---|---|---|
| `deepseek` | `https://api.deepseek.com` | `OpenAIAgentLLM` |
| `ollama` | `http://localhost:11434/v1` | `OpenAIAgentLLM` |
| `claude` | `https://api.anthropic.com` | `AnthropicAgentLLM` |
| `openai` | `https://api.openai.com/v1` | `OpenAIAgentLLM`（仅 `AgentBuilder` 原生路径可用） |
