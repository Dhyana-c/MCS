# 插件体系（已退役）

> **历史归档文档**：提交 `47c2169` 已移除运行时插件体系（`mcs/core/plugin.py`、`mcs/interfaces/*`、`mcs/plugins/*`）。本页仅保留供查阅历史提交，**不适用于当前代码**。
>
> 当前架构与兼容边界见[架构总览](architecture.md)和[迁移与兼容边界](migration.md)。

> MCS 的核心引擎稳定不变，功能通过插件链组合。本文讲清 13 类插件、统一基类、注册机制、生命周期，
> 以及如何写一个自定义插件。契约（已归档）见 [`openspec/archive/legacy-specs/plugin-protocol`](../openspec/archive/legacy-specs/plugin-protocol/spec.md)。

## 统一基类

所有插件继承 `mcs/core/plugin.py` 的 `Plugin`（ABC）：

| 方法 | 必填 | 作用 |
|------|:--:|------|
| `get_name() -> str` | ✓ | 插件标识符；用于日志、配置索引、`node.extensions` 键名 |
| `get_type() -> PluginType` | ✓ | 主类型；`PluginManager` 按它索引 |
| `get_types() -> set[PluginType]` | | 多接口插件覆写，返回其全部类型（默认 `{get_type()}`） |
| `get_priority() -> int` | | 链内排序（越大越先）；默认 `0` |
| `execute(**kwargs) -> Any` | ✓ | 统一执行入口，便于管线统一调用 |
| `initialize(context)` / `shutdown()` | | 生命周期钩子，默认空操作 |

每类插件还各有一个**接口 ABC**（`mcs/interfaces/`），在 `Plugin` 之上定义该类型的专属方法。

## 13 类 PluginType

`PluginType` 枚举（`mcs/core/plugin.py`）定义 13 个有效类型 + 1 个废弃别名：

| PluginType | 接口（`mcs/interfaces/`） | 关键方法 | Phase 1 内置 |
|---|---|---|---|
| `ENTRY` | `EntryPluginInterface` | `locate(query, ctx) -> list[Node]`；`exclusive` | AliasEntry, HubFallback |
| `TRIM` | `TrimPluginInterface` | `trim(...)` | PriorityTrim,（SemanticTrim opt-in） |
| `WRITE_PREPROCESS` | `WritePreprocessPluginInterface` | `preprocess(text, ctx: WriteContext) -> str` | IdempotencyCheck |
| `COMPACTION` | `CompactionPluginInterface` | `should_run(changed, store)`；`run(...)` | FanoutReducer, SummaryRegen, GraphSummary |
| `INDEX` | `IndexInterface` | `build/lookup/add_entry/remove_entry/update_entry` | AliasIndex |
| `LLM` | `LLMInterface` | `call(purpose, nodes_in?, free_args?) -> Any` | DeepSeek, Claude, Ollama |
| `NODE_EXTENSION` | `NodeExtensionInterface` | `schema/default/serialize/deserialize/render(node, purpose)` | SourceTracking, Summary |
| `EDGE_EXTENSION` | `EdgeExtensionInterface` | `schema/default/serialize/deserialize/render(edge, purpose)` | —（opt-in） |
| `STORAGE_SCHEMA_EXT` | `StorageSchemaExtensionInterface` | `node_columns()`；`auxiliary_tables()` | SourceTracking（多接口） |
| `MAINTENANCE` | `MaintenanceInterface` | `run(store)`；`should_run()` | FanoutReducer / SummaryRegen / GraphSummary |

废弃别名：`PREPROCESS` → 指向 `WRITE_PREPROCESS`（保留一个版本后移除）。`SEED_SELECTOR` 已移除——语义筛选并入 `TrimPlugin`（`SemanticTrimPlugin`）。

> **多接口插件**：一个插件可同时实现多个类型——如 `SourceTrackingPlugin` 既是 `NODE_EXTENSION` 又是
> `STORAGE_SCHEMA_EXT`，覆写 `get_types()` 返回 `{NODE_EXTENSION, STORAGE_SCHEMA_EXT}`，`PluginManager`
> 按每个类型都索引到它。

![插件类继承：Plugin(ABC) → 各 *PluginInterface(ABC) → 具体实现；多接口插件 SourceTracking 同时实现 NODE_EXTENSION + STORAGE_SCHEMA_EXT，get_types() 返回两者](diagrams/plugin-class-diagram.png)

## 双 PluginManager 与执行链

`MCS` 持两套 `PluginManager`：`write_manager`（写入侧）与 `read_manager`（读取侧）。`PluginManager`
按 `PluginType` 索引插件；同类型多个插件按 `get_priority()` 排序成链。写 / 读分离让两侧可用不同 LLM 后端
（`write_llm` / `read_llm`），也让 LLM、`NodeExtension` 这类**共享插件**用同一实例注册到两侧。

插件链执行流：write_manager 侧（写入 ingest：ENTRY→WRITE_PREPROCESS→LLM 抽取→COMPACTION）；read_manager 侧（读 locate_seeds：ENTRY→TRIM，供 agent search / 写管线 query_nodes）；shared_plugins 同实例横跨登记两侧（源 `diagrams/plugin-chain.mmd`）。

```mermaid
flowchart TB
    WSTART(["写入 ingest<br/>write_manager"]) --> W1
    W1["ENTRY 链<br/>按 priority↓ · alias_entry=100 → hub_fallback=0"] --> W2
    W2["WRITE_PREPROCESS 链<br/>idempotency_check（幂等跳重）"] --> W3
    W3["LLM 抽取 + 连边<br/>（见 ingest 流程）"] --> W4
    W4["COMPACTION 链<br/>fanout_reducer / summary_regen / graph_summary<br/>守门 + 裂变收敛"] --> WEND([写入完成])

    RSTART(["读 locate_seeds<br/>read_manager"]) --> R1
    R1["ENTRY 链<br/>按 priority↓ · alias_entry=100 → hub_fallback=0"] --> R2
    R2["TRIM 链<br/>priority_trim（按 priority 截断候选）"] --> REND([种子定位完成<br/>供 agent search / 写管线 query_nodes])

    SH1["LLM 后端<br/>deepseek / claude / ollama"] -. 同实例登记 .-> W3
    SH2["NodeExtension / StorageSchemaExt<br/>source_tracking / summary"] -. 节点扩展 .-> WEND
    SH2 -. 节点扩展 .-> REND
```

## 注册机制

插件不在代码里硬编码，而是经 `MCSConfig` 的三个列表声明，由 `MCSBuilder.build()` 按名解析、实例化、注册：

```python
config = MCSConfig(
    shared_plugins=["source_tracking", "summary"],      # 注册到两侧
    write_plugins=["idempotency_check", "fanout_reducer"],
    read_plugins=["alias_index", "alias_entry", "hub_fallback", "priority_trim"],
    write_llm="deepseek_llm", read_llm="deepseek_llm",
    plugin_configs={"deepseek_llm": {"api_key": "..."}},
)
```

`Phase1Builder.get_plugin_class(name)` 的查找顺序：

1. **内置注册表**（`get_phase1_plugin_registry()`）命中 → 返回插件类；
2. 无 `:` 的未知名 → 返回 `None`（被跳过、不抛异常）；
3. 含 `:` 的 `"module:attr"` → import-path 解析；失败或结果非 `Plugin` 子类 **MUST 抛**（用户配置错误，不静默）。

第 3 条让你无需改核心即可挂第三方插件——配置里写 `"my_pkg.exts:MyPlugin"`，对应 `plugin_configs` 的键
也用**整条 import-path 字符串**（运行期注册名是其 `get_name()` 返回值）。详见 [configuration.md](configuration.md)。

![插件注册解析时序：MCSConfig 三列表 → MCSBuilder.build() → get_plugin_class 三步查找(内置注册表 / 无:跳过 / module:attr 解析) → PluginManager 按 PluginType+priority 索引 → initialize](diagrams/plugin-registration-sequence.png)

## 生命周期

![插件生命周期状态机：Unbuilt → build / initialize(一次) → Active(ingest / query 反复 execute) → Shutdown(每实例一次，共享插件不重复)](diagrams/plugin-lifecycle.png)

- `initialize(context)`：build 时调用，可访问 graph / config 等做一次性准备（如 `IndexInterface.build`）。
- `shutdown()`：`MCS.shutdown()` 时调用，每个插件实例只 shutdown 一次（共享插件不重复）。

## 自定义插件示例

写一个把文本统一转小写的写入前置插件：

```python
from mcs.core.plugin import PluginType
from mcs.interfaces.write_preprocess_plugin import WritePreprocessPluginInterface


class LowercasePlugin(WritePreprocessPluginInterface):
    def get_name(self) -> str:
        return "lowercase"

    # get_type() 由接口基类返回 PluginType.WRITE_PREPROCESS

    def preprocess(self, text: str, ctx) -> str:
        return text.lower()

    def execute(self, **kwargs) -> str:
        return self.preprocess(kwargs["text"], kwargs.get("ctx"))
```

挂载（两种方式）：

```python
# A. 代码注册
mcs.register_plugin(LowercasePlugin(), target="writer")

# B. 配置 import-path（无需改核心）
#   write_plugins: ["my_pkg.plugins:LowercasePlugin"]
```

## 内置插件清单（Phase 1）

来自 `get_phase1_plugin_registry()`：

| 名称 | 类型 | 作用 |
|------|------|------|
| `source_tracking` | NODE_EXTENSION + STORAGE_SCHEMA_EXT | 记录节点来源文档 / chunk，供出处回读与评测映射 |
| `summary` | NODE_EXTENSION | 节点摘要字段 |
| `idempotency_check` | WRITE_PREPROCESS | 跳过已摄入的相同块，避免重复建图 |
| `fanout_reducer` | COMPACTION | 邻域超 T 时经 `decide_hub` 裂变 + 星型重组（守门主力） |
| `summary_regen` | COMPACTION | 重组后再生摘要 |
| `graph_summary` | COMPACTION | 图级主题摘要（learn 后归纳顶层 hub） |
| `alias_index` | INDEX | 名 / 别名倒排索引 |
| `alias_entry` | ENTRY | 字面匹配名 / 别名定位种子（主力，priority=100） |
| `hub_fallback` | ENTRY | 无命中时回退到顶层 hub（priority=0） |
| `priority_trim` | TRIM | 按 priority 截断候选集 |
| `deepseek_llm` / `claude_llm` / `ollama_llm` | LLM | 三种 LLM 后端适配 |
| `semantic_trim` | TRIM | 语义筛选（opt-in，需手动注册） |

> `rerank`（POSTPROCESS）已随读查询编排退役删除（retire-framework-query-pipeline）——节点→文档级重排改由评测层 `bench.plugins.doc_rerank` 离线完成。`sqlite_storage` 不是插件，是 Store 配置项（`plugin_configs["sqlite_storage"]["path"]`），不在注册表中。

## 进一步阅读

- [architecture.md](architecture.md) — 插件体系在整体架构中的位置
- [api-reference.md](api-reference.md) — `MCS.register_plugin` 等 API
- [configuration.md](configuration.md) — 用 YAML 声明插件链与 import-path 第三方插件
