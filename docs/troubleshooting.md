# 排障手册（Troubleshooting）

[文档索引](INDEX.md) · [配置说明](configuration.md) · [已知问题](known-issues.md) · [MCP Server](mcp-server.md)

遇到报错先运行 `mcs doctor`（离线检查，不消耗 Token）；需要验证上游连通性再加 `--live`。

## 1. LLM 请求错误与重试

| 现象 | 原因 | 处理 |
|---|---|---|
| `401 / 403`（`AuthenticationError` / `PermissionDeniedError`） | API Key 或 `auth_token` 缺失、过期、端点不匹配 | 核对 `MCS_API_KEY`、`MCS_BASE_URL` 与 `MCS_PROVIDER`；此类错误**不会自动重试** |
| `402` | 账户额度不足 | 充值或更换可用 Key；此类错误**不会自动重试** |
| `429` / `500` / `502` / `503` / `504` / 网络超时 | 上游限流或瞬时故障 | 内置适配器默认按指数退避重试 `2` 次（失败先释放预算预留再重新准入）；可通过 `MCS_LLM_RETRIES` 调整（`0` 关闭），超时用 `MCS_LLM_TIMEOUT` 调整 |
| `OutputTruncated` | 模型达到单次输出上限 | 调大 `RequestBudget(output=...)` 或关闭冗余思考输出；Web `POST /chat` 返回 `502` |
| `LLM returned empty choices` | 上游兼容接口返回空响应体 | 检查代理/中转站兼容性与模型名是否有效 |

## 2. 预算与上下文错误

- **`BudgetError: Strict mode requires a trusted full-request token counter`**：编程调用 `RequestBudget` 默认 `strict=True`。生产环境传入真实 `counter(payload) -> int`；本地试用显式传 `RequestBudget(strict=False)`，或在 CLI / Web / MCP 中加 `--allow-estimate` / `MCS_ALLOW_ESTIMATE=1`。
- **`TooLarge`**：单条请求或当前中心的一跳完整视图超出 `window` / `working` / `total`。
  - 写入时触发：调小 `chunk_chars` 或检查单条异常超长记录。
  - 查询时触发：检查 `RequestBudget(window=..., working=..., total=...)`，或对超大中心运行 `mcs plan` / `mcs maintain`。
  - Web `POST /chat` 返回 `413`。

## 3. SQLite 锁定、迁移与备份

- **`database is locked`**：默认使用 rollback journal 模式（`timeout=10`），避免多进程同时写入同一图库。读写分离场景下：
  1. 不要在 `mcs ingest` 写入过程中用第二个写进程操作同一 `.db`；
  2. 只读分析或审阅优先使用副本库或 `readonly=True`（`mcs revisions list/show` 与默认 `--host-native` 已为物理只读）；
  3. 备份请使用 SQLite 在线备份 API（`sqlite3.Connection.backup`），不要直接拷贝正在写入的文件（若存在 `-wal`/`-shm` 须一并处理）。
- **`Legacy database detected`**：旧插件库无法直接打开，请先只读重建：`mcs migrate --allow-estimate --source OLD.db --target NEW.db`。
- **`vector_jobs` 队列有积压**：关闭向量服务时写入仍会记入 `vector_jobs`（预期行为），不影响关键词检索。启用或切换向量模型后执行：`mcs reindex --db memory.db --embedding local`（或 `--vectors`）。

## 4. MCP Server 与安装器

- **未知参数报错退出（退出码 2）**：`mcs-mcp` 已改为严格参数校验，拼错 `--no-learn`、`--allow-learn`、`--db` 等参数会直接拒绝启动，避免静默落回错误权限。
- **`Conflict in .codex/config.toml`**：如已存在自定义 `[mcp_servers.mcs]` 或 `[mcp_servers.mcs.*]` 子表（如 `.env`），安装器拒绝自动修改，请手工合并后重试。
- **`'mcs-mcp' was not found on PATH`**：安装器回退使用当前 Python 的 `-m mcs_mcp`；多虚拟环境机器请核对写入配置中的 `command` 路径是否指向目标环境。
- **`learn` 中断恢复**：宿主模式 `learn` 的待决步骤保存在内存；重启或超时后重提相同文本，系统会自动跳过已提交分块并从断点继续。

## 5. Web 服务（`mcs serve`）

- 绑到非 `127.0.0.1` / `localhost` / `::1` 地址时会打印无认证警告。Web UI 没有内置鉴权，切勿直接暴露到公网。
- 并发排查单次请求轨迹时，可携带 `GET /trace/latest?run_id=<id>` 读取对应 `run_id` 的缓存记录（默认保留最近 64 条）。
- 启用向量检索可直接传 `mcs serve --embedding local` 或 `--vectors`（也可设 `MCS_EMBEDDING`）。

## 6. 发布与环境自检

- GitHub Actions `publish.yml` 会校验推送的 git tag 与 `pyproject.toml` 中的 `project.version` 是否一致（剥离前导 `v`/`V`）。若仓库尚未配置 GitHub `pypi` environment，使用本地 `twine` 上传前请先运行 `python -m build` 并在干净虚拟环境完成冒烟验证。
