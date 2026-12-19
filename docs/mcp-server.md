# MCP Server

[文档索引](INDEX.md) · [配置说明](configuration.md) · [记忆 Agent](memory-agent.md) · [迁移与兼容边界](migration.md)

`mcs_mcp` 将 MCS 作为 **MCP（Model Context Protocol）stdio server** 暴露给 Claude Desktop 等客户端，仅提供 `query` 和 `ingest` 两个工具。

底层直接持有 `MemoryAgent`（原生 `Graph` 内核）：`query` 委托 `agent.chat()` 执行多步 ReAct 探索，`ingest` 委托 `agent.memory.learn()` 直接写入原生图（不走 ReAct 循环）。

## 1. 安装

```bash
pip install -e ".[mcp]"   # 或 pip install "mcs-core[mcp]"（安装 mcp + pyyaml）
```

核心库不强依赖 `mcp` 与 `pyyaml`；未安装时 `import mcs` 不受影响。

## 2. 配置

`mcs_mcp` 复用 [MCS YAML 配置](configuration.md#3-mcsconfig-兼容-yamlmcsyaml)，自动从 `plugin_configs` 中识别 `{deepseek,ollama,claude}_llm` 构造 Agent LLM（无需 `AGENT_LLM_*` 环境变量）。存在多个可用 `*_llm` 时按 `write_llm` 消歧；没有可用候选或缺少 `model` 会早失败退出。

```yaml
# mcs.yaml
preset: knowledge_graph
write_llm: deepseek
read_llm: deepseek
plugin_configs:
  deepseek_llm:
    model: deepseek-chat
    api_key: ${DEEPSEEK_API_KEY}
  sqlite_storage:
    path: /data/mcs.db
```

> 请勿使用指向旧插件库的 `db_path`；旧库须先经 `python -m mcs migrate --allow-estimate --source OLD.db --target NEW.db` 迁移。另外，`mcs_mcp` 会透传 `mcs_config` 给 `MCSBuilder._validate()`，因此 `write_llm` 不能指向 `MCSBuilder` 不支持的自定义 LLM 名。

## 3. 运行与客户端接入

```bash
# 方式一：环境变量
export MCS_CONFIG=/path/to/mcs.yaml
export MCS_ALLOW_ESTIMATE=1              # CLI 无自定义 counter 时显式启用 UTF-8 字节估算
mcs-mcp

# 方式二：CLI 参数
mcs-mcp --config /path/to/mcs.yaml --allow-estimate
# 等价：python -m mcs_mcp --config /path/to/mcs.yaml --allow-estimate
```

Claude Desktop 配置示例（`claude_desktop_config.json`）：

```json
{
  "mcpServers": {
    "mcs": {
      "command": "mcs-mcp",
      "args": ["--config", "/absolute/path/to/mcs.yaml"],
      "env": {
        "DEEPSEEK_API_KEY": "sk-..."
      }
    }
  }
}
```

## 4. 暴露的工具

| 工具 | 参数 | 返回 |
|---|---|---|
| `query` | `query: str` | `agent.chat(query)` 返回的自然语言答复（可能含 `[id:...]` 引用） |
| `ingest` | `text: str, work_id: str \| None = None` | `agent.memory.learn(text, work_id=work_id)` 返回的 JSON 写入结果；`work_id` 非空时写入对应 `universe` |

单次工具异常会被隔离并返回 `[error] ...` 文本，不会让整个 stdio 服务崩溃。

## 5. 线程模型、生命周期与已知限制

- **线程模型**：原生 `Graph` 通过可重入锁 `RLock` 串行化写入并维护 Store 关闭状态（旧 `MemoryStore` 单 worker 线程池已移除）；`mcs_mcp` 在外层使用 `asyncio.to_thread` 把阻塞工具调用移出 stdio 事件循环。
- **退出清理**：进程退出（含 POSIX `SIGTERM` 转 `KeyboardInterrupt`）时在 `finally` 中调用 `agent.memory.shutdown()`，幂等关闭原生 Store。
- **单进程 / 单客户端**：stdio 仅面向单客户端本地调用；`query` 涉及多轮 LLM，建议客户端超时设 ≥120s。
- **预算要求**：`MCPServer(config_path)` 默认拒绝无计数器启动；CLI 启动需传 `--allow-estimate` 或设置 `MCS_ALLOW_ESTIMATE=1`，Python 调用也可直接传 `budget=RequestBudget(counter=...)`。
