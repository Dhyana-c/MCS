# Changelog

> 所有归档 change 的按时间倒序索引。每个条目链接到对应的 `openspec/changes/archive/` 目录。

## 0.3.3 — 2027-01-02

### Added
- **Session hooks for Claude Code / Codex**: `mcs install-host` now also writes zero-LLM hooks (`mcs-hook`, a new console script). `SessionStart` injects a short briefing of the project memory, `Stop` saves the assistant's final text of each turn as a dated raw note (at least 40 characters, common credential shapes redacted), and `--recall` adds a `UserPromptSubmit` hook that injects the notes related to the prompt. Captured notes are filed under their host session (document `session:<id>`, one chunk per turn), so a resumed or compacted session sees its own earlier notes first in the briefing and `Memory.recall(session=...)` can filter by session. Claude Code hooks go to `.claude/settings.local.json`, Codex hooks to `.codex/hooks.json`; `--no-capture` keeps only the briefing and `--no-hooks` installs none. Hooks fail open (any error exits 0 silently), read-only events never create a database, reinstalling is idempotent and uninstalling removes only MCS handlers. No model, key or vector service is involved.
- **Model-free `Memory` helpers**: `Memory.open(db)` opens a local memory whose `capture`, `retrieve` and `recall` never call an LLM (the primitives the hooks use); every `Memory` gains these three methods, and `query_result()` returns an `AgentAnswer` carrying the reply, termination, cited IDs and token cost (`mcs_agent.ask` does the same for any `MemoryAgent`). `mcs install-host` now warns when the `mcp` / `yaml` packages are missing or Codex hooks are disabled.

### Changed
- **Vectors documented as optional**: the quick-start build commands no longer carry `--vectors`. A regression test pins that the kernel, hooks and MCP server import and build without `numpy` or an embedding service, and that an unreachable vector service never blocks a write.
- **Host-native MCP tool tiers**: `mcs-mcp --host-native` defaults to the new `core` tier (`search`, `read_source`, `restore`); `--tools full` restores every native read tool (`associate`, `reason`, `timeline`, `events_for`, `recall`), and `learn` / `revise` keep following their flags. Existing host configs without `--tools` therefore switch to `core` on upgrade; add `--tools full` to keep the previous set. `mcs install-host --tools full` writes the flag into the generated config (the default tier stays implicit so earlier configs still match on reinstall/uninstall). Rationale: in the frozen evaluations `search` and `read_source` carry more than 90% of tool calls and nearly all adopted evidence, while every exposed schema costs host tokens each turn.
- **Structured `search` state in host-native mode**: `search` responses carry `state` = `found` / `none` / `empty_graph`, so a host can tell "nothing ingested yet" from "no match" without re-querying; a hidden tool now reports that it is not exposed by the server's tool set instead of "unknown tool".

### Documentation
- Root `llms.txt` and a zero-cost onboarding path at the top of both READMEs (`pip install "mcs-core[mcp]"` → `mcs install-host`, no model key, vector service or config file). `docs/mcp-server.md` documents the session hooks, their flags and limits; `docs/python-sdk.md` and `docs/api-reference.md` cover the model-free `Memory` helpers and `AgentAnswer`; the bundled `mcs-memory` Skill explains the `[mcs-memory]` context block and `session:<id>` document tags.
- `docs/getting-started.md` builds and queries without `--vectors`; vectors are presented as an opt-in with their prerequisites.

### Known limitations
- **No per-note delete or retract.** The kernel has no deletion API and was not changed: a note captured by the hooks can only be removed by deleting the whole project database (path shown by `mcs install-host`), or by installing with `--no-capture`. Automatic capture is on by default; `mcs install-host --no-capture` keeps only the session briefing.
- **Captured notes stay raw.** Nothing extracts entities or facts from them later; they are searchable by keyword and readable verbatim.
- **Host-native MCP, the `core` tier and the session hooks are still Preview.** They pass unit tests, real stdio subprocess round-trips and real-process hook runs; live interactive Claude Code / Codex acceptance has not been done yet. Codex project hooks must be trusted with `/hooks` before they run.
- Memory is isolated per project by database file (`~/.mcs/projects/<hash>/memory.db`); sessions are tagged, but there is no multi-user or namespace scope.

## 0.3.2 — 2027-01-02

Reliability, bug-fix, and default-safety release on `main` after tag `V0.3.0`. Frozen full benchmark tables continue to refer to `v0.3.0`; `0.3.2` was verified with targeted `BEAM` (`100K` 400Q + 120Q single-factor ablation, `500K/1M` 80Q), `LoCoMo` 100Q, and `MultiHop-RAG` 200Q checks.

### Changed
- **Default search ranking**: `Graph.search` now ranks keyword hits with BM25 (exact alias and exact name matches first, preserving optional dense vectors in `hybrid` mode) and degrades to it when no encoder is configured; event hits carry the original time expression with the normalized date.
- **Opt-in wide final review (`wide_final_review=False` default)**: the explicit final turn stays at `v0.3.0` limits (4 reviewing items or 4–8 with `evidence_guidance`, up to 10 observations, 8,000/3,000-character slices, 18,000 projection cap) and orders dated observations chronologically. Setting `wide_final_review=True` on `QueryState` / `MemoryAgent` / `AgentConfig` / `create_agent` opts into 8–16 reviewing items, up to 24 observations, 12,000/4,000-character slices, and 48,000/32,000 projection caps.
- **Answerer payload fitting**: `fit_final_payload()` trims a structured final context to the answer budget while protecting conclusion evidence and preserving checkpoint structure and truncation metadata; an answerer with `manages_budget=True` may declare a `RequestBudget` as `budget` to opt in.
- **LLM transient retries**: built-in adapters retry transport/429/5xx failures with backoff (`MCS_LLM_RETRIES`); the SDK's own retries are disabled.
- **Stricter configuration**: `AgentConfig.from_file` rejects unknown keys and mis-shaped sections and resolves relative paths against the YAML file; `mcs serve --vectors/--embedding` override `MCS_EMBEDDING`; `mcs-agent` / `python -m mcs_agent`, `python -m mcs` and `mcs-mcp --config` reject arguments they do not use.
- **Removed legacy tools**: `split`, `merge`, and the cross-universe tools no longer exist in `BUILTIN_TOOLS`.

### Fixed
- Segment reads record verifiable provenance spans, nested asides resume their parent frame, `recall(doc=…)` is no longer rewritten as an ID, unknown ids raise `KeyError`, and event corrections cannot drop a dated anchor.
- Judges refuse non-answer terminations (BEAM & LoCoMo `eval_existing_graph`), repair invalid LaTeX backslash escapes with warning logs (BEAM, LoCoMo, abstention), retry event-equivalence verdicts (BEAM), and retry before failing (LoCoMo V2); the Web UI trace now exposes `context_events`.

## 0.3.0 — 2026-12-27

### Added
- **Python `Memory` SDK & documentation**: High-level `Memory` facade (`mcs_agent`) plus bilingual system design, memory-layer, retrieval, provenance, and launch documentation.
- **Host-native keyless MCP & canonical Skill**: Shared `Graph` tool contract and strict schema validation across Agent and MCP, physical read-only `Store`/`Graph` access, four-stage pausable ingest, human-approval `mcs revisions` CLI, canonical Skill, and host installer.
- **Embedded local embeddings**: Optional `[local]` extra bundling verified BGE-M3 ONNX INT8 downloads and caching.
- **Derived memory layers**: Plug-in `SourceAdapter` interface, derived source catalog (`source_docs` / segments), multi-axis `ContextFrame` stack, episodic checkpoints (`checkpoint_mode="final"` default), L2 hub summaries, and standing user rules index (`summaries(scope="rule")`).
- **Pluggable final-turn `Answerer`**: Clean tool-free synthesis turn (`ANSWER_SYSTEM_PROMPT`) with `PreferenceProvider`, `AnswerInput`/`AnswerResult`, and independent answer-model/thinking support.
- **Context efficiency & honest evidence lifecycle**: Lossless `QueryCodec`, span-level read deduplication, raw-coordinate `shown_intervals` presentation tracking (`discovered < scanned < read < presented < verified < consolidated`), side-effect-free `project()`, untruncated `docs_unseen_count` and `unread_candidates`, and complementary evidence reranking (`mcs.core.ranking.rerank_complementary`).
- **Explicit metacognition modes**: Split `metacognition_mode` into `"off"` (default), `"state"`, `"hint"`, and `"policy"`.
- **Benchmark harnesses & strict judges**: Added BEAM harness with official Nugget/Kendall Tau-b judge, LoCoMo adapter and strict/custom-template judge options (defaulting to raw replies), and MultiHop-RAG complementary reranking integration.

### Changed
- Converted product prompts and tool schemas to concise semantic English; decoupled speaker binding from core ingest.
- Hardened grounding, transactional neighborhood capacity, `RequestBudget` scoping, and HTTP `/ingest` error handling (400 for ungrounded/malformed inputs).
- Aligned `ANSWER_SYSTEM_PROMPT` with `_PROMPT_COMMON` to explicitly identify and reject false or mismatched premises, polarity, or actor attributions before stating supported records.

### Fixed
- Fixed `FrameStack` nested aside popping, checkpoint packing truncation, cache-pointer/partial-overlap presentation tracking bugs, `docs_unseen`/`unread_candidates` count truncation, and judge validation of non-finalized runs and non-numeric criterion scores.
- Stubbed optional `openai` and `anthropic` modules in client timeout tests for minimal CI environments.

## 0.2.1 — 2026-12-19

### Fixed
- Pinned `mcp>=1.0,<2.0` in `[project.optional-dependencies].mcp` to stay compatible with `mcp.server.fastmcp` (`mcp 2.x` removed `FastMCP`).
- Added `pythonpath = ["."]` under `[tool.pytest.ini_options]` and switched CI test commands to `python -m pytest` so bare `pytest` resolves `tests` and `bench` cleanly.

## 0.2.0 — 2026-12-19

### Major Architecture & Onboarding Release
- **Single native `Graph` core**: Unified storage, extraction, resolution, retrieval, provenance, maintenance, and revisions onto `mcs.core.graph.Graph` (`APP_ID = 0x4D435332`). Removed legacy plugin pipelines, `SQLiteStore`, `InMemoryStore`, and `MemoryStore`.
- **Clean package boundaries**: Moved shared LLM adapters (`OpenAIAgentLLM`, `AnthropicAgentLLM`, `CallableAgentLLM`), `build_llm`, `bounded_chat`, `DEFAULT_BASE_URLS`, and call-trace dataclasses into `mcs/core/llms/`. Enforced unidirectional `mcs_mcp -> mcs_agent -> mcs` via AST regression tests (`tests/test_public_facade.py`).
- **Source provenance & reversible revisions**: Immutable document versions, character-level source coordinates (`evidence` / `endorsements`), `read_source` multi-scope inspection, independent review (`auto_revise`), and `undo`.
- **Read-only legacy migration**: Added `mcs migrate --allow-estimate --source OLD.db --target NEW.db` with SHA-256 verification (including `-wal` sidecar), cross-page chunk sampling, and resumable checkpoints.
- **Unified onboarding & configuration**:
  - Unified `MCS_PROVIDER` / `MCS_MODEL` / `MCS_API_KEY` / `MCS_BASE_URL` / `MCS_DB` / `MCS_ALLOW_ESTIMATE` + lightweight `.env` loader (keeping legacy variables compatible).
  - Added top-level `mcs` console script (`mcs demo`, `mcs serve`, `mcs doctor`, `mcs ingest`, `mcs query`, `mcs evaluate`, `mcs migrate`, ...).
  - Shared five-minute quickstart story (`en` / `zh`) across `mcs demo`, `mcs serve --demo`, and `examples/quickstart.py`.
  - Upgraded the built-in Web UI (`mcs_agent/static/index.html`) into a four-panel dashboard: Import (paste / TXT·MD upload / sample loader), Memory Chat, Graph Explorer (entities/facts/events/source), and Execution Trace panel.
  - Added `pyyaml>=6` to `[project.optional-dependencies].agent`.
- **Docs, CI & release hygiene**: Added English primary `README.md` + `README.zh-CN.md`, consolidated `docs/`, added `mcs.example.yaml`, GitHub Actions CI matrix (Python 3.10–3.13 × Linux/Windows + wheel smoke test), `SECURITY.md`, `ROADMAP.md`, Issue templates, and Dockerfile/Compose.

### Breaking Changes
- Removed runtime plugin APIs (`register_plugin`, `write_pipeline`, `query_engine`, `write_manager`, `read_manager`, custom import-path plugins, `prompt_overrides`, `auto_persist=False`, distinct `read_llm`/`write_llm`).
- `mcs` no longer exports `create_agent`; import from `mcs_agent`. Agent CLI `query`/`evaluate` live in `mcs_agent.__main__` (accessible via `mcs query` / `mcs evaluate` or `python -m mcs_agent query|evaluate`).
- `RequestBudget` defaults to `strict=True`; CLI and services require explicit `--allow-estimate` / `MCS_ALLOW_ESTIMATE=1` when no provider-exact token counter is supplied.

## 2026-07-26

- **[agent-source-recall](openspec/changes/archive/2026-07-26-agent-source-recall/)** — LoCoMo single-hop 精度解法=原文回溯（非改抽取）：`document_chunks` 表加 `content` 列存原文 chunk；ingest 时 `IdempotencyCheckPlugin` 把 chunk text 连同 hash 写入；agent 新增 `read_source(node_id)` 工具，从事实/概念节点的 source_tracking 回溯来源 chunk 原文拿精确措辞（事实仍 lean 不破坏不变量，原文按需调取有界）；locomo `QUERY_TOOLS` 加 `read_source`。
- **[unified-extract-events](openspec/changes/archive/2026-07-26-unified-extract-events/)** — 收尾 merge content 冗余压缩层：删 `_dispatch_merge` 后的二次 `gen_summary` LLM 压缩、`summary_regen` 退出默认 write 链（插件类保留供 opt-in）；`merge_content` 加 `max_len` 硬截断兜底 + 强化 ~24 token prompt 上限，一步保证 lean（原 D1-D6「改抽取」路线经评测验证后搁置，single-hop 精度改走 agent-source-recall 原文回溯）。

## 2026-07-22

- **[migration-audit-fixes](openspec/changes/archive/2026-07-22-migration-audit-fixes/)** — 收口迁移后 code-review 发现的 15 个遗留问题，分两簇扫净：① agent 时代 multi-universe 完整性缺口（宪法级——作品摄入断链 work_id 永不传导致 ③b 静默禁用、裁决/回忆反查事件不传 universe 跨世界污染、节点渲染不标 universe）；② 退役收尾遗漏（`_traverse` 默认值指向已删 bundle、locomo `__main__` 仍传已删 `track` 形参等零散引用）。
- **[prompt-language-following](openspec/changes/archive/2026-07-22-prompt-language-following/)** — prompt 语言跟随：实测英文 ingest 35 节点中 34% 被翻译成中文（`Apple→苹果公司`）破坏英文 bench 召回；13 个抽取/生成类 prompt 加「用输入/节点原文语言、知名实体不翻译」指令、`gen_aliases` 示例去中文化、`node_class` 协议层英化（`concept`/`fact`，parse 映射回中文常量、向后兼容中文值、存储层不变），回答侧 `LANGUAGE_FOLLOW_PROMPT` 增强为主动语言对齐；疑似 multihop -21pt 直接根因。

## 2026-07-19

- **[agent-associate-neighbors](openspec/changes/archive/2026-07-19-agent-associate-neighbors/)** — `associate` 工具新增 `neighbors` 模式并设为默认：一跳邻居纯图读（`store.get_relations`，载重双类过滤天然继承）零 LLM 调用，互斥邻居前置、邻居数截断（默认 60）；旧 BFS 重管线保留为显式 `mode="mcs"`——解决 conv-26 实测每次 associate 触发整条框架查询管线（select_facts 被调 14691 次/21.2M token、单题 60-80s）的双重游走问题，预期单题降到 ~15s。
- **[conversational-memory-bench](openspec/changes/archive/2026-07-19-conversational-memory-bench/)** — LoCoMo（ACL 2024）长期对话记忆评测落地：10 对话 1922 题覆盖 temporal/adversarial/multi-hop/single-hop/open-domain 五类，正中 MCS 双轨事件模型 + universe 时间轴 + 互斥裁决能力；按 `work_id=对话id` 走 ③b 叙事事件抽取，temporal 题由叙事时间线回答。
- **[work-event-anchor-resolution](openspec/changes/archive/2026-07-19-work-event-anchor-resolution/)** — ③b 作品叙事事件时间戳锚点解析：`extract_work_events` SYSTEM_PROMPT 增加锚点解析例外——文本自带显式时间锚点且相对时间可确定到具体某天时 `narr_timestamp` 写 ISO 日期（`yesterday`+锚点 2023-05-08 → `2023-05-07`），确定不了/无锚点/作品纪年保留原文；纯 prompt 规则 + 测试，不改 parse/排序器/管线。LoCoMo temporal 308 题中 71% 依赖此解析。
- **[retire-framework-query-pipeline](openspec/changes/archive/2026-07-19-retire-framework-query-pipeline/)** — 退役框架读查询固定管线（`QueryEngine.query()` / `MCS.query()` 的 5 阶段编排）；读查询改由记忆 agent 驱动（`mcs_agent` 的 search/associate/reason/generalize/arbitrate/timeline 分步游走图底座——agent 的分步探索本身就是 BFS，无需再搬一套固定管线）。框架保留**图导航 + 遍历原语**（`locate_seeds` / `_traverse` / `query_nodes` / `get_related_events` / `narrative_timeline`）供 agent 与写管线复用。删 `PluginType.ARBITRATION`/`POSTPROCESS`/`QUERY_PREPROCESS` + 3 接口 + `RerankPlugin` + `render_query_result` + `associate(mode="mcs")`；bench 框架基线轨（runner/eval/query/test/3 诊断）删、agent 评测轨留。10 份 spec delta（8 走 archive apply + query-pipeline/query-rerank 整目录删——全退役无存活 requirement，`openspec archive` 不支持空 spec 故手动删）。顺带修 2 个 beta 漏洞（plugin-protocol/preprocess-plugin delta 标题错配）+ Phase 2 landmine（builder `rerank=True` 注册已删插件）。1084 测试绿。
- **[mcs-mem-extract-and-publish](openspec/changes/archive/2026-07-19-mcs-mem-extract-and-publish/)** — 发布底层 `mcs-core==0.1.0` 到 PyPI（分发名 `mcs-core`、import 名 `mcs`/`mcs_agent`/`mcs_mcp` 不变、entry `mcs-mcp`/`mcs-agent`）；拆 `mcs_mem` 到独立 repo [mcs-mem](https://github.com/Dhyana-c/mcs-mem)（private）+ 7 测试 + demo + 5 mem spec + `docs/memory-agent.md` mcs_mem 节 + 2 mcs_mem 图随迁；原仓清理 `mcs_mem/` + 7 测试 + demo + 5 spec + 2 图。TestPyPI 跳过（本地全验证覆盖；用户执行时决策）。

## 2026-07-18

- **[agent-context-autonomy](openspec/changes/archive/2026-07-18-agent-context-autonomy/)** — agent 路径单一硬 `context_budget` + 模型自治工作集：每轮组装 messages 由框架估算并保证总量 ≤ 会话预算（估算 == 发送口径，MUST NOT 交 LLM 自估），超限触发确定性兜底（逐出最旧未 pin 工具结果 → 存根）；非最近未 pin 工具结果自动折叠为带 `[id:...]` 的一行存根（遗忘可逆，按 id 取回）；`pin`/`FINISH` 语义 + 同参重复调用不拦截仅标注；解决 multihop 127K token/题、黄金笼有题死于上下文膨胀；框架 BFS 四区模型原样保留作对照。
- **[mcp-via-agent](openspec/changes/archive/2026-07-18-mcp-via-agent/)** — `mcs_mcp` 后端从 MCS 框架管线全部切到 `mcs_agent`：`query`→`agent.chat` 多步探索、`ingest`→`agent.memory.learn`；删自建 executor，串行 + SQLite 线程亲和收敛到 `MemoryStore` 自带单 worker；LLM 配置从 `MCSConfig.plugin_configs` 反推复用 MCS yaml（无新增 env）；BREAKING——`query` 返回从结构化渲染文本变为 agent 自然语言答复；顺手修 3 处资源泄漏（builder 兜底 shutdown、`MemoryStore.__init__` 失败兜底、LLM `_get_client` double-init 锁）。

## 2026-07-16

- **[real-narrative-events](openspec/changes/archive/2026-07-16-real-narrative-events/)** — 时间归属规则边界精确化：被禁的「事件性命题」收窄为相对/单次/未完成时间发生（归用户事件层或去时间化）；带固定历史时间的已完成世界发生（"2023 年 1 月 Google 裁员 12000 人"）是合法历史事实命题 MUST 可抽取；清单/汇总型内容 MUST 逐条抽取、MUST NOT 卷成聚合概念。修复 71KB 裁员清单文档规则后从 222 节点塌缩到 4 节点（规则是主因）。

## 2026-07-14

- **[work-narrative-events](openspec/changes/archive/2026-07-14-work-narrative-events/)** — per-universe 事件层 + 作品叙事事件抽取：事件按 universe 分立（每 universe 一条独立扁平时间轴，帧相对扩展）；事件产生分流——现实摄入事件（`__reality__`）规则产生不经 LLM、作品叙事事件（`work_id`）由 `extract_work_events` LLM 抽取（产 `WorkEventDraft` 带 `narr_timestamp` 作品纪年）；参与者限同 universe 解析连背书边；`timestamp` 口径放宽为 universe 内时间语义字符串；叙事时间线查询期组装不落图，Phase 1 仅数字年纪年可排。

## 2026-07-12

- **[multi-universe-graph](openspec/changes/archive/2026-07-12-multi-universe-graph/)** — 节点加 `universe` 归属轴（默认 `__reality__`、`work_id` 非空判定不经 LLM）：封闭=写入期对齐开关（同名复用/同义合并/互斥/read-repair/dedup 均限同 universe，修「虚构 vs 真实误判互斥」bug）；载重双类过滤（同 universe 事件边核心单向不反查、跨 universe 边双向不反查，经 `get_cross_universe_edges` 定向查可达）；不变量精确为单 universe 内；universe 元节点作身份锚点（`概念`/`__reality__`、不持成员、自动建）；`work_id` 经 universe 注册表规范化（宁裂不并）。

## 2026-07-11

- **[core-graph-time-attribution](openspec/changes/archive/2026-07-11-core-graph-time-attribution/)** — 三类节点时间归属不变量：概念 content 零时间、事实禁相对/单次时间允许固定历史时间、事件带 timestamp；`extract_concepts` prompt 守时间归属、带时间发生去时间化、不抽事件性/偏好性命题；merge content 从「追加」改「语义合并」（抽公共 `merge_content` helper 统一 3 条字面合并路径——write path LLM 语义合并、read-repair/dedup 零 LLM 子串才合非子串保留）；清理 mcs_mem db 损坏的 content。

## 2026-07-05

- **[agent-split-merge](openspec/changes/archive/2026-07-05-agent-split-merge/)** — 记忆 agent 补「分」对称「合」：新增 `split` 工具（拆分·写图，经 `split` purpose 判耦合多语义中心 → 产拆分方案 → core 原语执行 → 过守门）+ `merge` 工具（合并·写图，经 `merge` purpose 判异名同义/重复 → 边/背书/互斥安全迁移 + 删被吸收节点，互斥对禁合）；双重防误触发（主 LLM 判断 + 专用 prompt 复核 noop）；core Store 零改动、铁律不动。
- **[graph-view-event-neighborhood](openspec/changes/archive/2026-07-05-graph-view-event-neighborhood/)** — 修图谱页只显示 4-5 点但 db 有 14 节点：`graph_view` 用 `get_related_events` 补背书焦点的事件节点（绕载重）、`get_relations` 一字未改；`degree` 从「下钻子数 + 关系边度数」改不同邻居数去重（修统一模型下翻倍）；事件节点可下钻（去叶子预判 BREAKING）；载重适用边界细化为只约束 LLM 查询路径、不约束可视化。
- **[mem-confirm-entry-polish](openspec/changes/archive/2026-07-05-mem-confirm-entry-polish/)** — 打磨碎片「保存 → 入图」路径：note 成功后给即时单条确认入口（缩 2 跳为 1 跳，可忽略）；所有触发确认入图的地方（收件箱逐条、即时确认）加轻量二次确认防误（`confirmed` 不可撤销）；纯前端改 `manage.html` 调既有 API，不碰批量确认约束（仍交 scheduler 兜底）。

## 2026-07-04

- **[fragment-confirmation](openspec/changes/archive/2026-07-04-fragment-confirmation/)** — 碎片从「按天 MD」→「结构化逐条记录」（JSONL per day），三态状态机 `pending→confirming→confirmed` + CAS 保证并发确认不重复入图；确认即 `ingest_structured` 入图、挂 `event_id`（每碎片一个事件）；移除去噪 LLM（`Denoiser`/`LLMDenoiser`/`denoise.py`），过滤改由用户删除 pending；`Consolidator` 改批量调 `confirm_one` 确认剩余 pending（增量幂等、移除单日 done 锁定）；scheduler 次日兜底确认。
- **[graph-renderer-align](openspec/changes/archive/2026-07-04-graph-renderer-align/)** — `mcs_mem/static/graph.html` 自建对齐统一模型的 Cytoscape 图谱视图（节点 `node_class`+`hub`+`degree` 热力图、边 `type` 关联/互斥互斥虚线、下钻判 `node_class∈{概念,事实}` 叶子 `∈{事件,source}`、根视图折叠按 `hub`），供管理看板嵌入。

## 2026-06-28

- **[agent-consolidation](openspec/changes/archive/2026-06-28-agent-consolidation/)** — 个人记忆整合管线（Slice 2）：读当天 MD 碎片 → 逐行解析 → 去噪筛选（Consolidator 内、ingest 之前的应用层过滤，因 `WRITE_PREPROCESS` 契约不能 skip）→ 逐条 `ingest` 入图（一碎片一事件）；`MemoryStore` 新增 `ingest_structured` 原语；整合状态追踪 + 单日锁定；APScheduler 默认凌晨整合「昨天」；HTTP 端点 `/consolidate`/`/status`/`/statuses`（无 date 默认整合昨天防孤儿）。整合模块经 mcs-mem-package-extract 迁入 `mcs_mem` 包。
- **[diary-generation](openspec/changes/archive/2026-06-28-diary-generation/)** — 日记生成（Slice 3）：读当天碎片 → 一次 LLM 概括 → 生成人读 Markdown 连贯叙述、存独立目录，不进图（不 ingest/不建 source）；筛选标准独立于 Slice 2（日记概括全部碎片含图噪声）；HTTP 端点 `/diary`/`/diary/{date}`/`/diaries`。日记模块经 mcs-mem-package-extract 迁入 `mcs_mem` 包。
- **[mcs-mem-package-extract](openspec/changes/archive/2026-06-28-mcs-mem-package-extract/)** — 个人记忆功能独立成顶层 `mcs_mem` 包（与 `mcs`/`mcs_agent` 平级、单向依赖 `mcs_mem`→`mcs_agent`→`mcs`）：迁移 `fragments`/`consolidation`/`scheduler`/`diary`/`static/manage.html`；新增 `mcs_mem.create_app(agent, fragment_store)` 自建 FastAPI app 注册记忆路由 + 复用 `mcs_agent.register_base_routes`；`mcs_agent/app.py` 剥离记忆路由；推翻各片 D1「代码放 mcs_agent 内」决策。
- **[memory-management-ui](openspec/changes/archive/2026-06-28-memory-management-ui/)** — 个人记忆管理看板（Slice 4）：`mcs_mem/static` 一张管理页六块——记录/碎片列表+网页内编辑/整合日历+触发/日记生成+查看/召回（`POST /recall` 只读 ReAct 用 `ToolsetConfig` 构只读 agent 禁 `learn` 工具）/嵌入图谱；纯 HTML/JS 零构建步骤。
- **[personal-memory-system](openspec/changes/archive/2026-06-28-personal-memory-system/)** — 个人记忆系统捕获层（Slice 1，capability `fragment-capture`）：低摩擦随手记入口——发条消息即记为当天 Markdown 碎片（零 LLM、零 agent 决策）；是整合/日记/管理 UI 三片的地基。

## 2026-06-27

- **[agent-generalize-arbitrate](openspec/changes/archive/2026-06-27-agent-generalize-arbitrate/)** — 记忆 agent 补两个只读语义判断工具：`generalize`（归纳·给定节点 id 经 `generalize` purpose 让 LLM 概括公共上位概念，不建节点不改图）+ `arbitrate`（仲裁·给定互斥事实 id 反查背书事件 `get_related_events` 组装素材经 `adjudicate` purpose 裁决采信哪个 + 理由，素材按 T 上界截断轮转保底）；默认工具集 5→7；框架层一行不改。
- **[agent-recall-recent-events](openspec/changes/archive/2026-06-27-agent-recall-recent-events/)** — 实装 `recall` 工具（5 工具中最后空壳）：扫全图 `node_class=事件` 节点按 `event_meta.timestamp` 时间倒排（无 timestamp 排末尾），全文渲染、按 limit 与 token 上界 T 双约束截断（最近 1 条无条件全文返回）；排序口径纯近期不掺热度（与 `get_related_events` 对齐）；工具名保留、语义改名为「回忆最近发生的事件」；框架层一行不改。
- **[dedup-fact-merge](openspec/changes/archive/2026-06-27-dedup-fact-merge/)** — 区分聚类裂变与后台去重对事实的合并：「图质量最终收敛」requirement 由「事实 MUST NOT 走合并去重」改为后台去重 MAY 合并同名字面事实（背书/互斥边重挂）+ 互为互斥的两事实 MUST NOT 合并；聚类裂变「只重组不合并」禁令逐字保留；`DedupMaintenance` 加 `get_edges_between` 互斥安全闸。

## 2026-06-26

- **[memory-agent-builder](openspec/changes/archive/2026-06-26-memory-agent-builder/)** — `mcs_agent` 构造层 + 可插拔 LLM：引入 `AgentConfig`/`AgentBuilder`/`create_agent`/`AgentConfig.from_file(yaml)`；`AgentLLMInterface` ABC + 后端注册表（`OpenAIAgentLLM` openai 兼容覆盖 deepseek/ollama + `AnthropicAgentLLM` 原生 claude 双向翻译）；`ToolSpec` 工具注册表（默认 5 工具、删 `MEMORY_TOOLS` 硬编码）；`db_path` 一等旋钮指向已有图谱；`build_agent_from_env` 降级为 env→config→builder 薄预设（env 契约不破）。

## 2026-06-23

- **[separate-accumulate-frontier](openspec/changes/archive/2026-06-23-separate-accumulate-frontier/)** — 把 `_traverse` 的「探索召回」与「进 LLM 输出」解耦：`select_facts` 同一次 LLM 调用用双角色标签区分——`结果`（进 accumulated 吃 T）/`探索`（进 frontier 不吃 T）/`两者`；frontier 用完即弃、`_traverse` 仍只返回 accumulated（解耦意义）；写侧 `select_facts_write` 零变化；种子只进 frontier（修正既有 drift）；新增 frontier 规模安全阀防每轮 LLM 爆炸。

## 2026-06-21

- **[agent-llm-trace](openspec/changes/archive/2026-06-21-agent-llm-trace/)** — `mcs_agent` LLM 调用链路追踪：新增 `mcs_agent/trace.py` 定义 `LLMCallTrace`/`ToolCallTrace`/`ChatTrace` 数据类；`MemoryAgent.chat()` 每次产出一个 `ChatTrace` 经 `on_trace` 回调暴露；`make_openai_llm_call` 内部从响应 `usage` 提取 token 用量；`create_app` 配结构化日志输出。
- **[broad-recall-select-facts](openspec/changes/archive/2026-06-21-broad-recall-select-facts/)** — 读侧 `select_facts` prompt 从窄召回改宽召回（宁多勿漏、候选充足时下限返回）：MultiHop-RAG 200 题 overall hit@10 0.55→0.695（+0.145）、comparison 0.367→0.671（+0.304）；仅读侧验证收益，写侧污染隔离由 read-write-select-prompt-split 解决。
- **[read-write-select-prompt-split](openspec/changes/archive/2026-06-21-read-write-select-prompt-split/)** — 读写事实筛选 prompt 解耦：`_traverse` 新增 `select_purpose` 参数（默认读侧 `select_facts` 零变化），写路径 `query_nodes` 切换为独立窄召回 `select_facts_write`；解决 broad-recall 宽召回溢出污染写管线阶段② 关联节点定位（抬高对齐误判率、放大输入成本）的核心矛盾——读侧要宽、写侧要窄。

## 2026-06-20

- **[docs-migration](openspec/changes/archive/2026-06-20-docs-migration/)** — 文档体系对齐统一图模型：删 `core-flows.md`/`technical-design.md`/`memory-agent-design.md`（被 `graph-model-design.md` 取代或基于旧双模式）；重写 `architecture.md`（删 relation_model 双模式、改 node_class/extensions 标记）、`graph-model-design.md` 升 v1.0；新建 `getting-started.md`/`plugin-system.md`/`api-reference.md` 等。
- **[spec-hygiene](openspec/changes/archive/2026-06-20-spec-hygiene/)** — 迁移后 spec 与草稿清理：7 个主 spec 非法 delta 头（`## ADDED/MODIFIED Requirements`）改为 `## Requirements`；`project-skeleton` 内容刷新（目录结构/接口层/核心引擎骨架）；删过时 `README_v2.md` 草稿。
- **[unified-graph-schema](openspec/changes/archive/2026-06-20-unified-graph-schema/)** — 彻底重构为单一图模型：4 类节点（概念/事实/事件/source，取代 role 分类轴）、hub 降为标记；谓词落事实节点 content（取消带 label 事实边）；边极简 2 类（关联结构基础边 + 互斥唯一语义类型）；删 `relation_model` 双模式与 `kind`/`label` 边模型；事实为一等节点才能被事件背书、被互斥连接。完整权威定义见 `docs/graph-model-design.md`。
- **[unified-ingest](openspec/changes/archive/2026-06-20-unified-ingest/)** — ingest 对齐 `graph-model-design.md` §5.1 统一流程：输入从 `str` 改结构体（向后兼容薄封装）；每次 ingest 把整个输入记为一个事件节点（落用户时间轴）、source 按规则切分（不经 LLM）、LLM 只解析 content 抽概念/事实；事件/source 对抽出节点连背书边；`ingest_event`/`ingest_source` 从游离方法变为统一 ingest 内部规则原语；写流程扩含规则入库段、`WriteContext` 增字段。

## 2026-06-19

- **[architecture-hygiene](openspec/changes/archive/2026-06-19-architecture-hygiene/)** — 行为保持型结构清理：MCP server 从 `mcs/mcp/` 迁为顶层包 `mcs_mcp/`（与 `mcs_agent` 对称）；抽共享渲染纯函数到核心库 `mcs/rendering.py`（`render_query_result`/`format_ingest_status`），消除 `mcs_agent→mcs_mcp` 跨应用私有引用；`SemanticTrimPlugin` 从 `plugins/seed_selector/` 归位到 `plugins/trim/`；修正 `architecture.md` 目录结构段漂移。
- **[graph-summary](openspec/changes/archive/2026-06-19-graph-summary/)** — 图级摘要作 agent 背景知识：`StoreInterface` 新增 `get_graph_meta`/`set_graph_meta` 图级 kv 原语；新插件 `GraphSummaryPlugin`（compaction）每次 `learn` 后读顶层 hub 经 LLM 语义归纳为 ≤1000 字图主题摘要、注入 agent 每轮 system prompt；摘要为图级 meta 不进节点活跃视图 token 口径、不触碰核心不变量。

## 2026-06-18

- **[graph-visualization](openspec/changes/archive/2026-06-18-graph-visualization/)** — 记忆图谱只读可视化：`MemoryStore.graph_view(node_id)` 只读原语返焦点+邻居节点+边集+`relation_model`（worker 线程、`relation_model` 感知）；`GET /graph/expand` JSON 端点；`static/graph.html`（Cytoscape.js CDN）默认拉根子图、点节点增量并入图；人面只读视图不进写入/守门/裂变路径、不复用 LLM 渲染口径。
- **[memory-agent-navigation](openspec/changes/archive/2026-06-18-memory-agent-navigation/)** — 工具体系重构为 5 个导航工具（learn/search/associate/reason/recall）替换原 `memory_query`/`memory_ingest`，导航交给 LLM：`search(mode)` 种子搜索（keyword jieba 字面/direct 拿根高层节点/vector 未实现）、`associate(seed_id, mode)` BFS 扩展、`reason(source,target)` 双向 BFS 找路径、`recall` 热点（未实现）；agent 从 `mcs/agent/` 移到顶层 `mcs_agent/` 包。
- **[memory-agent-skeleton](openspec/changes/archive/2026-06-18-memory-agent-skeleton/)** — 记忆 agent 应用骨架：`MemoryStore` 单 worker 线程包 MCS（复用 mcp-server 渲染纯函数）；`MemoryAgent` ReAct loop（agent 自有 LLM 经 openai 兼容 tool calling）；`memory_query`/`memory_ingest` 两粗粒度工具；FastAPI `/chat`/`/health` + 静态前端；`python -m mcs.agent` 入口。算法层（置信度/折叠/事件）命门验证前不引入。
- **[test-and-script-cleanup](openspec/changes/archive/2026-06-18-test-and-script-cleanup/)** — 测试基础设施优化 + 过期清理：`_MockLLMBuilder` 继承 `MCSBuilder`、提取 `init_plugin_manager()` helper、图构建 fixture 集中到 conftest；删过期 `_run_eval_variants.py` 脚本；提取 `bench/_env.load_dotenv()` 统一 `scripts/_common` 与 `runner` 两处重复解析、消除 runner 硬编码本机路径。

## 2026-06-17

- **[config-file-loading](openspec/changes/archive/2026-06-17-config-file-loading/)** — `MCSConfig.from_file(YAML)`：preset 叠加（复用已测 preset 工厂）+ 其余字段叠加；环境变量插值（`${VAR}` 从 `os.environ` 展开，秘密走环境、缺失 fail-fast）；`import-path` 解析（`"mod:attr"` 经 importlib，插件类/parser 共用）改 `Phase1Builder.get_plugin_class` 回退；`prompt_overrides` parser 写 import-path 字符串 from_file 阶段解析；PyYAML 作可选依赖。MCP server 的地基。
- **[mcp-server](openspec/changes/archive/2026-06-17-mcp-server/)** — MCS 作 MCP（stdio）server：从 `MCS_CONFIG` 环境变量指向 YAML 经 `from_file` build；暴露 `query`/`ingest` 两工具（query 结果经 `render_facts` 渲染文本、ingest 返回状态摘要）；调用串行化 + 线程亲和（单 worker executor 保证同线程访问 SQLite）；`mcp`+`PyYAML` 可选依赖 + `mcs-mcp` console 入口；错误隔离单次调用异常不崩溃。

## 2026-06-16

- **[edge-extension-model](openspec/changes/archive/2026-06-16-edge-extension-model/)** — 边的可扩展字段模型（与节点对称）：新增 `EdgeExtensionInterface` + `PluginType.EDGE_EXTENSION`、`Edge` 增 `extensions` 字段、`edges.extensions_json` 列 + 逐条保真编解码；`render(edge, purpose)` 返回 None 即字段级隐藏；`render_fact_edge`/`render_assoc_edge` 增 extensions+purpose 参；`PriorityScorer` seam（Phase 1 默认 0.0）；store provenance 记录 `relation_model`+schema 版本（不一致拒绝、附加列补齐）；阶段 2 遗忘降权地基。

## 2026-06-15

- **[attribute-node-model](openspec/changes/archive/2026-06-15-attribute-node-model/)** — 关系表示可切换第二模型：新增 `relation_model` 开关（`property_graph` 默认现状零变化 | `attribute_node` 新增），后者用无类型关联边 + 属性节点（`Node.role="attribute"` 持自然语言说法）表示关系语义；`judge_relations` 走专属 prompt、token 估算随模式切换与渲染同口径；把 `docs/technical-design.md §2.2` 被搁置的设计作为 Phase 1 选项复活，便于按领域选型与 A/B 评测（不含版本化）。
- **[entities-package](openspec/changes/archive/2026-06-15-entities-package/)** — 纯数据模型抽到独立 `mcs.entities` 包：迁移 `graph.py`/`decisions.py`/`config.py`（Node/Edge/Subgraph/ConceptDraft/Decision/MCSConfig 等）逐字不变；清理 `graph.py` 死代码（去 `StoreInterface` 反向 re-export）；删旧 `mcs.core.graph`/`decisions`/`config` 模块不留兼容层、全量迁移约 50+ 处引用；运行时行为零变化，为 Phase 2 实体扩展提供落点。

## 2026-06-13

- **[doc-system-reorg](openspec/changes/archive/2026-06-13-doc-system-reorg/)** — 文档体系规整（开源前）：定义三层文档体系（L1 入口 README+docs/INDEX.md / L2 概念层 / L3 规范层）；`README.md` 精简为「定位+快速开始+导航」、`MCS技术方案.md` 迁 `docs/technical-design.md`、删过期 `测试方案.md`、`PENDING_FIXES.md` 改 `docs/known-issues.md`；建 `docs/` 目录（architecture/core-flows/technical-design/known-issues/faq）；增 LICENSE/CONTRIBUTING.md/CHANGELOG.md 开源必备文档。
- **[dual-edge-model](openspec/changes/archive/2026-06-13-dual-edge-model/)** — 有界记忆 + 事实模型：全图两类边——层级边 `父→子`（单向无 label 结构骨架）+ 事实边 `主—谓→宾`（带 label 命题，两端邻接都索引可反查，带 priority/activation）；content 精简为裸定义+短叶子属性（~24 token）；核心不变量 BREAKING 修订为「任意节点的活跃双向视图 ≤ T」（视图=出事实+入事实+层级邻居，有界指活跃视图非存储）；遗忘=降权（Phase 2）；查询入口 jieba 切词+字面匹配+反查+多种子。
- **[perf-optimization-overhaul](openspec/changes/archive/2026-06-13-perf-optimization-overhaul/)** — 性能优化：estimate_node 缓存、写管线复用优化、LLM 重试退避、SQLiteStore.delete_node 优化、rerank 分词缓存
- **[fix-rich-content-gaps](openspec/changes/archive/2026-06-13-fix-rich-content-gaps/)** — 修复 rich-concept-content 引入的风险：merge content 无界增长、别名通道收窄、检索指标验证

## 2026-06-25

- **[model-aware-token-estimation](openspec/changes/archive/2026-06-25-model-aware-token-estimation/)** — 模型感知 token 估算：`LLMInterface` 新增 `count_tokens` / `context_window_size`；DeepSeek/Ollama 用 tiktoken 本地精确计数（Ollama 走 ollama 族系数），Claude 运行时用 claude 族校准式（不调 API，避免 O(邻域) 网络调用与 429 降级破坏口径一致性，API 仅离线校准）；`TokenBudget` counter 改由 write_llm 注入、兜底统一为 `CalibratedEstimator("unknown")` ×1.7；`knowledge_graph()` 按上下文窗口自动算 T（保守上限 8000）。待跟进：7.4 校准系数实测验证

## 2026-06-24

- **[reposition-general-memory-engine](openspec/changes/archive/2026-06-24-reposition-general-memory-engine/)** — 重定位为通用记忆引擎：文档去除「核心赌注 / 局部性假设 / 面向单一领域」，局部性改述为「系统主动维持」；README「核心赌注」节→「核心定位」；doc-hierarchy spec 同步

## 2026-06-11

- **[rich-concept-content](openspec/changes/archive/2026-06-11-rich-concept-content/)** — 丰富概念描述 + 移除 statements 机制，解决 root 扇出过高和 navigate_hub 信息不足
- **[directed-edges-proactive-fanout](openspec/changes/archive/2026-06-11-directed-edges-proactive-fanout/)** — 定向边 + 主动扇出控制，修复扁平直挂反例

## 2026-06-09

- **[batch-neighbor-selection](openspec/changes/archive/2026-06-09-batch-neighbor-selection/)** — 批量邻居选择，减少频繁小规模 LLM 调用

## 2026-06-07

- **[unified-storage-abstraction](openspec/changes/archive/2026-06-07-unified-storage-abstraction/)** — 统一存储抽象，合并 GraphStoreInterface 和 StorageInterface
- **[token-budget-traverse](openspec/changes/archive/2026-06-07-token-budget-traverse/)** — token 预算驱动的遍历，替代 max_picked 节点计数
- **[preprocess-split](openspec/changes/archive/2026-06-07-preprocess-split/)** — 前置处理插件拆分（WRITE_PREPROCESS / QUERY_PREPROCESS）
- **[preprocess-plugin-type](openspec/changes/archive/2026-06-07-preprocess-plugin-type/)** — 前置/后置插件类型分离，类型系统静态约束
- **[plugin-type-reorg](openspec/changes/archive/2026-06-07-plugin-type-reorg/)** — 插件类型重组，目录按类型而非阶段分组
- **[mcs-builder-refactor](openspec/changes/archive/2026-06-07-mcs-builder-refactor/)** — MCS 退化为瘦门面，Builder 负责组装
- **[mcs-builder-abstraction](openspec/changes/archive/2026-06-07-mcs-builder-abstraction/)** — MCSBuilder 抽象，支持 Phase 1/2 不同构建策略

## 2026-06-06

- **[unify-plugin-base](openspec/changes/archive/2026-06-06-unify-plugin-base/)** — 统一插件基类 core/plugin.py
- **[storage-abstraction-layer](openspec/changes/archive/2026-06-06-storage-abstraction-layer/)** — 存储抽象层，GraphStore 与存储实现解耦
- **[seed-graph-directional-hierarchy](openspec/changes/archive/2026-06-06-seed-graph-directional-hierarchy/)** — 分层种子图 + 定向层级边
- **[max-context-reclustering](openspec/changes/archive/2026-06-06-max-context-reclustering/)** — 最大上下文重聚类，修复不变量违背
- **[bench-restructure](openspec/changes/archive/2026-06-06-bench-restructure/)** — 评测目录重构，bench/ 从 mcs/ 包中独立

## 2026-06-05

- **[subgraph-bounding](openspec/changes/archive/2026-06-05-subgraph-bounding/)** — 子图边界能力，量化诊断语义层空转问题
- **[ollama-llm-adapter](openspec/changes/archive/2026-06-05-ollama-llm-adapter/)** — Ollama 本地 LLM 适配器，零 token 成本
- **[graph-construction-quality](openspec/changes/archive/2026-06-05-graph-construction-quality/)** — 图构建质量研究，量化稀疏/碎片化问题

## 2026-06-02

- **[query-rerank-and-persistence](openspec/changes/archive/2026-06-02-query-rerank-and-persistence/)** — 查询重排 + 持久化修复，recall@10 从 0.14→0.81
- **[bench-doc-rerank](openspec/changes/archive/2026-06-02-bench-doc-rerank/)** — 文档级重排评测，量化节点→文档映射的稀释问题

## 2026-06-01

- **[multihop-rag-eval](openspec/changes/archive/2026-06-01-multihop-rag-eval/)** — MultiHop-RAG 评测框架，替代范式错配的 HotpotQA

## 2026-05-31

- **[add-claude-llm-adapter](openspec/changes/archive/2026-05-31-add-claude-llm-adapter/)** — Claude/Anthropic LLM 适配器
- **[add-auto-persistence](openspec/changes/archive/2026-05-31-add-auto-persistence/)** — 自动持久化机制，SQLite 增量落盘

## 2026-05-30

- **[phase1-implement-unified-workflow](openspec/changes/archive/2026-05-30-phase1-implement-unified-workflow/)** — Phase 1 完整实施：接口重写、核心引擎改造、5 个默认插件

## 2026-05-29

- **[unified-workflow-architecture](openspec/changes/archive/2026-05-29-unified-workflow-architecture/)** — 统一工作流架构定义（4 个 capability）

## 2026-05-28

- **[init-project-skeleton](openspec/changes/archive/2026-05-28-init-project-skeleton/)** — 项目骨架初始化
