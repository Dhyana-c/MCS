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

> **Preview（待真机交互验收）**：本模式及配套的 `learn` 四阶段协议、`revise` 提案、`mcs install-host` 安装器、会话 hooks 与 `mcs-memory` Skill 已通过单测和真实子进程 stdio 离线往返测试，但**尚未**在 Claude Code 或 Codex 真机交互会话中完成端到端验收（Codex CLI 在开发验证机未安装）。CLI 参数现采用严格校验（未知参数直接报错退出）；Codex 配置如包含 `[mcp_servers.mcs.*]` 子表会显式报冲突避免误删；`mcs revisions` 人工审批命令已通过副本库表级核验。生产重要资料使用前请先在副本库上试用。

### 一键安装 Skill 与 MCP 配置

```bash
# 预览将要写入的文件与配置（不落盘）
mcs install-host --host claude --dry-run

# 为 Claude Code 或 Codex 安装（默认只读、core 工具档 + 会话 hooks，数据库位于项目外 ~/.mcs/projects/<hash>/memory.db；首次安装会自动初始化空原生库）
mcs install-host --host claude
mcs install-host --host codex --allow-learn --allow-revise
mcs install-host --host claude --tools full   # 暴露全部原生只读工具
# 注：Codex 配置写入项目级 .codex/config.toml（多项目互不冲突），请在 Codex 中将项目标为可信目录。

# 卸载（仅移除由 MCS 写入且内容匹配的条目，保留其他 MCP 服务与 hooks）
mcs install-host --host claude --uninstall
```

遇到同名 `mcs` 配置或 `[mcp_servers.mcs.*]` 子表冲突时会直接报错而不覆盖；若 `mcs-mcp` 不在 `PATH` 会提示实际回退的可执行路径；若未安装 `mcp` / `yaml` 包会提示 `pip install "mcs-core[mcp]"`；若显式将 `--db` 设在项目目录内，会提醒加入 `.gitignore`。

### 会话 hooks：开场简报与自动记录（默认开启）

`mcs install-host` 同时写入零 LLM 的宿主 hooks（入口 `mcs-hook`，同样不需要 API key 与向量服务，进程内不发起任何网络请求）：

| 宿主事件 | 行为 | 超时 |
|---|---|---|
| `SessionStart` | 用 `graph_summary()` 加最近 5 条记录生成一段 `[mcs-memory]` 简报注入上下文；带 `session_id` 且该会话已有笔记时（恢复 / 压缩之后），先列 "Earlier in this session"；库为空时只说明“最终回答会自动记录”；库文件不存在时什么都不做 | 10 s |
| `Stop` | 把助手本轮最终回复（≥ 40 字符）原样存为带日期的记录事件，并按宿主的 `session_id` 归到同一文档（`session:<id>`，每轮一个分块）；常见密钥形态先脱敏；`stop_hook_active`（宿主续跑）时不写 | 5 s |
| `UserPromptSubmit`（仅 `--recall`） | 注入与当前提示最相关的几条预览（默认 ≤ 1200 字符，`--max-chars` 可调） | 5 s |

- **写入位置**：Claude Code 为项目内 `.claude/settings.local.json`（命令里带本机数据库路径，属于个人设置，不要提交）；Codex 为项目内 `.codex/hooks.json`（需在 Codex 中用 `/hooks` 审阅并信任；若 `.codex/config.toml` 写了 `[features] hooks = false`，安装器会提示 hooks 不会生效）。
- **开关**：`--no-capture` 只装开场简报；`--no-hooks` 完全不装（再装时已有的 MCS hooks 会被移除）；`--recall` 追加提示前召回。
- **会话标签（多空间只做到这一层）**：记忆按项目隔离靠“一项目一库”，不做多用户或命名空间；唯一的细分是会话——同一会话的笔记挂在文档 `session:<id>` 下，`--tools full` 的 `recall` 工具或 Python `Memory.recall(session=...)` 可按会话过滤，`read_source` / `evidence` 输出里的文档名就是它。
- **不能单条删除**：内核没有删除 / 撤回接口，记错的笔记目前只能整库删除（库路径见 `mcs install-host` 输出），或用 `--no-capture` 关闭自动记录。
- **失败即放行**：hook 进程内任何异常都以退出码 0 结束且不输出，不会阻塞宿主；只读事件永不创建数据库。
- **只动自己的条目**：重装幂等，卸载只移除运行 `mcs-hook` / `mcs_mcp.hooks` 的 handler，其他 hooks 与设置原样保留。
- **手动调用**：`mcs-hook session-start|stop|prompt --db <path>`，stdin 读取宿主的 JSON（`session-start` / `prompt` 输出 `hookSpecificOutput.additionalContext`）。同一套动作也有 Python 入口：`Memory.open(db).capture(...)` / `.retrieve(...)` / `.recall(...)`。

### 手动启动参数

```bash
# 默认物理只读（SQLite mode=ro，不建库、不改表、不执行 DDL）
mcs-mcp --host-native --db /absolute/path/to/memory.db

# 显式开启宿主驱动增量建图与待审纠错提案
mcs-mcp --host-native --db /absolute/path/to/memory.db --allow-learn --allow-revise --max-output-bytes 16000

# 暴露全部原生只读工具（associate / reason / timeline / events_for / recall）
mcs-mcp --host-native --db /absolute/path/to/memory.db --tools full
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--db PATH` | 必填 | 项目独立 SQLite 图库（项目隔离靠独立文件，不使用多 `universe`） |
| `--allow-learn` | 关 | 启用四阶段宿主驱动增量写入 `learn`（`extract → resolve_entities → resolve_facts → commit`） |
| `--allow-revise` | 关 | 启用基于本任务 `read_source` 的 `revise` 提案（仅落 `pending`，不可自审） |
| `--tools core\|full` | `core` | 工具档位：`core` 只暴露 `search` / `read_source` / `restore`，`full` 暴露下表全部只读工具；`learn` / `revise` 不受档位影响 |
| `--max-output-bytes` | `16000` | 单次工具返回 JSON 的 UTF-8 字节上限；超限一跳会自动分组并返回 `next_restore` |
| `--max-tasks` / `--task-ttl` | `64` / `1800` | 内存任务句柄数量上限与闲置回收秒数 |

### 暴露工具与契约差异

| 工具 | 档位 | 权限 | 说明 |
|---|---|---|---|
| `search` | `core` | 只读 | `keyword` / `vector` / `hybrid`；未配置向量时回退关键词。返回带 `state`：`found` / `none`（换关键词，别原样重试）/ `empty_graph`（库内还没有文档） |
| `read_source` | `core` | 只读 | 按 `quote`/`context`/`paragraph`/`chunk`/`document`/`lineage` 回读原文与分页 |
| `restore` | `core` | 只读 | 按 `task_id` 与 `R` 编号恢复本任务已读记录或后续完整分组（`group`） |
| `associate` | `full` | 只读 | 默认完整一跳展开（仅 `seed_id`/`query`/`complete`，不接受 `limit`/`offset`）；超限自动分组 |
| `reason` | `full` | 只读 | 沿可见出边查有向路径（`find_path`） |
| `timeline` / `events_for` / `recall` | `full` | 只读 | 事件时间线、随机抽样事件、最近写入文档 |
| `learn` | 随 flag | `--allow-learn` | 四阶段协议：`extract → resolve_entities → resolve_facts → commit`，候选过多按预算分批，同一阶段可能重复多次，无候选自动提交 |
| `revise` | 随 flag | `--allow-revise` | 仅接受本任务 `read_source` 的 `R` 引用，写入 `pending` 提案（`M...`） |

`core` 档的依据是冻结评测的工具统计：`search` 与 `read_source` 占九成以上调用、几乎全部被最终采用的证据，`restore` 是超限分组后的续读伴生；其余工具调用少、独立贡献弱，留给需要走图或查时间线的场景。已有配置若没写 `--tools`，升级后默认即为 `core`；要恢复全部工具需显式加 `--tools full`。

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

传统模式只使用 `--config` / `--allow-estimate` / `--no-learn`（后者关闭 `ingest` 工具）；传入 `--db`、`--tools`、`--max-output-bytes`、`--max-tasks`、`--task-ttl` 等 host-native 专用参数会直接报错退出。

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
