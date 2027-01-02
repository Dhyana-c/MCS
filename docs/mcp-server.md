# MCP Server

[文档索引](INDEX.md) · [配置说明](configuration.md) · [记忆 Agent](memory-agent.md) · [迁移与兼容边界](migration.md)

`mcs_mcp` 提供两种显式 **stdio MCP** 启动模式（依赖 `mcp>=1.0,<2.0`，核心库仍不强依赖 `mcp`/`pyyaml`）：

1. **宿主驱动无密钥模式（推荐用于 Claude Code / Codex）**：`mcs-mcp --host-native --db <absolute-path>`。无需额外 API Key 或向量服务，直接暴露与原生 `MemoryAgent` 共用的工具契约；
2. **传统配置模式（兼容保留）**：`mcs-mcp --config mcs.yaml --allow-estimate`。内部持有 `MemoryAgent`，只暴露 `query` / `ingest`。

配置缺失时不会在两种模式之间静默切换。

## 1. 安装

```bash
pip install -e ".[mcp]"   # 或 pip install "mcs-core[mcp]"
```

## 2. 宿主驱动无密钥模式（`--host-native`）

> **Preview（待真机交互验收）**：本模式及配套的 `learn` 四阶段协议、`revise` 提案、`mcs install-host` 安装器与 `mcs-memory` Skill 已通过单测和真实子进程 stdio 离线往返测试，但**尚未**在 Claude Code 或 Codex 真机交互会话中完成端到端验收（Codex CLI 在开发验证机未安装）。CLI 参数现采用严格校验（未知参数直接报错退出）；Codex 配置如包含 `[mcp_servers.mcs.*]` 子表会显式报冲突避免误删；`mcs revisions` 人工审批命令已通过副本库表级核验。生产重要资料使用前请先在副本库上试用。

### 一键安装 Skill 与 MCP 配置

```bash
# 预览将要写入的文件与配置（不落盘）
mcs install-host --host claude --dry-run

# 为 Claude Code 或 Codex 安装（默认只读，数据库位于项目外 ~/.mcs/projects/<hash>/memory.db；首次安装会自动初始化空原生库）
mcs install-host --host claude
mcs install-host --host codex --allow-learn --allow-revise
# 注：Codex 配置写入项目级 .codex/config.toml（多项目互不冲突），请在 Codex 中将项目标为可信目录。

# 卸载（仅移除由 MCS 写入且内容匹配的条目，保留其他 MCP 服务）
mcs install-host --host claude --uninstall
```

遇到同名 `mcs` 配置或 `[mcp_servers.mcs.*]` 子表冲突时会直接报错而不覆盖；若 `mcs-mcp` 不在 `PATH` 会提示实际回退的可执行路径；若显式将 `--db` 设在项目目录内，会提醒加入 `.gitignore`。

### 手动启动参数

```bash
# 默认物理只读（SQLite mode=ro，不建库、不改表、不执行 DDL）
mcs-mcp --host-native --db /absolute/path/to/memory.db

# 显式开启宿主驱动增量建图与待审纠错提案
mcs-mcp --host-native --db /absolute/path/to/memory.db --allow-learn --allow-revise --max-output-bytes 16000
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--db PATH` | 必填 | 项目独立 SQLite 图库（项目隔离靠独立文件，不使用多 `universe`） |
| `--allow-learn` | 关 | 启用四阶段宿主驱动增量写入 `learn`（`extract → resolve_entities → resolve_facts → commit`） |
| `--allow-revise` | 关 | 启用基于本任务 `read_source` 的 `revise` 提案（仅落 `pending`，不可自审） |
| `--max-output-bytes` | `16000` | 单次工具返回 JSON 的 UTF-8 字节上限；超限一跳会自动分组并返回 `next_restore` |
| `--max-tasks` / `--task-ttl` | `64` / `1800` | 内存任务句柄数量上限与闲置回收秒数 |

### 暴露工具与契约差异

| 工具 | 权限 | 说明 |
|---|---|---|
| `search` | 只读 | `keyword` / `vector` / `hybrid`；未配置向量时回退关键词 |
| `associate` | 只读 | 默认完整一跳展开（仅 `seed_id`/`query`/`complete`，不接受 `limit`/`offset`）；超限自动分组 |
| `reason` | 只读 | 沿可见出边查有向路径（`find_path`） |
| `timeline` / `events_for` / `recall` | 只读 | 事件时间线、随机抽样事件、最近写入文档 |
| `read_source` | 只读 | 按 `quote`/`context`/`paragraph`/`chunk`/`document`/`lineage` 回读原文与分页 |
| `restore` | 只读 | 按 `task_id` 与 `R` 编号恢复本任务已读记录或后续完整分组（`group`） |
| `learn` | `--allow-learn` | 四阶段协议：`extract → resolve_entities → resolve_facts → commit`，候选过多按预算分批，同一阶段可能重复多次，无候选自动提交 |
| `revise` | `--allow-revise` | 仅接受本任务 `read_source` 的 `R` 引用，写入 `pending` 提案（`M...`） |

`generalize` 默认不暴露；所有隐藏/未实现参数（如 `universe`、`work_id`、`associate.limit`）在校验层直接拒绝。省略 `task_id` 会新建独立任务，禁止跨任务引用 `R` 编号。

### 人工审批纠错提案（无需 API Key）

宿主模式无法自行批准 `revise` 提案，由用户在终端确认：

```bash
mcs revisions list --db /path/to/memory.db --status pending
mcs revisions show M... --db /path/to/memory.db
mcs revisions approve M... --db /path/to/memory.db --reason "已核对原文"
mcs revisions reject M... --db /path/to/memory.db --reason "证据不足"
mcs revisions undo M... --db /path/to/memory.db
```

`list` 和 `show` 同样以物理只读（`mode=ro`）打开数据库。

### 运行说明与限制

- **零额外密钥、宿主计费**：MCS 进程不发模型/网络请求，但宿主自身推理与工具调用仍按宿主账号计费。
- **向量队列**：关闭向量服务时，写入触发器仍会把变更记入 `vector_jobs`（预期行为）；未来启用向量时运行 `reindex`。
- **中断恢复**：`learn` 的待决策步骤保存在内存（不污染数据库 schema）；重启或超时后重提相同文本，会跳过已提交分块并从断点继续。

## 3. 传统配置模式（`--config` / `MCS_CONFIG`）

复用 [MCS YAML 配置](configuration.md#3-mcsconfig-兼容-yamlmcsyaml)，自动从 `plugin_configs` 中识别 `{deepseek,ollama,claude}_llm` 构造 Agent LLM。存在多个可用 `*_llm` 时按 `write_llm` 消歧。

```bash
export MCS_CONFIG=/path/to/mcs.yaml
export MCS_ALLOW_ESTIMATE=1
mcs-mcp
# 等价：mcs-mcp --config /path/to/mcs.yaml --allow-estimate
```

传统模式只使用 `--config` / `--allow-estimate` / `--no-learn`（后者关闭 `ingest` 工具）；传入 `--db`、`--max-output-bytes`、`--max-tasks`、`--task-ttl` 等 host-native 专用参数会直接报错退出。

Claude Desktop 示例（`claude_desktop_config.json`）：

```json
{
  "mcpServers": {
    "mcs": {
      "command": "mcs-mcp",
      "args": ["--config", "/absolute/path/to/mcs.yaml"],
      "env": { "DEEPSEEK_API_KEY": "sk-..." }
    }
  }
}
```

| 工具 | 参数 | 返回 |
|---|---|---|
| `query` | `query: str` | `agent.chat(query)` 返回的自然语言答复 |
| `ingest` | `text: str` | `agent.memory.learn(text)` 返回的状态摘要 |

## 4. 线程模型与退出清理

- **线程模型**：原生 `Graph` 通过可重入锁 `RLock` 串行化写入；宿主 `learn` 在等待模型回复期间不持 `Graph.lock` 或 SQLite 写锁；`mcs_mcp` 通过 `asyncio.to_thread` 把阻塞工具移出 stdio 事件循环。
- **退出清理**：进程退出（含 POSIX `SIGTERM` 转 `KeyboardInterrupt`）时在 `finally` 中释放任务并幂等关闭原生 Store。
