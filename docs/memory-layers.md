# 记忆层、开关与刷新策略

[设计手册](system-design.md) · [表结构](architecture.md) · [建图](graph.md) · [上下文](retrieval.md)

修改查询排序通常只需升级代码。更换编码器需要重建向量。希望模型获得阶段摘要、用户规则或更准确的实体绑定，则分别需要派生处理或重新抽取。先判断改变的是哪一层。

## 数据从哪里来

```mermaid
flowchart LR
  D["原文与来源块"] --> C["目录和连续片段"]
  D --> X["时间与地点上下文"]
  D --> K["阶段摘要 checkpoint"]
  D --> F["实体、事实、事件"]
  F --> V["自身向量和可见一跳向量"]
  F --> H["热点事实组 hub"]
  F -->|可信用户来源| U["条件规则 rule"]
  C --> Q["本次查询"]
  X --> Q
  K --> Q
  V --> Q
  H --> Q
  U -->|配置提供器| Q
  Q -->|核验后的最终引用| A["引用热度"]
  A -->|后续超大节点的分组顺序| Q
```

`summaries` 通过 `scope` 区分热点、阶段和规则三类派生数据。三者面向不同问题。热点摘要回答「这个实体有哪些主题」，阶段摘要回答「这段材料讲了什么」，用户规则回答「什么条件下要按哪个偏好作答」。都不改写原始引文。

## 写完普通文档后实际有什么

| 数据 | 何时生成 | 何时要处理 |
|---|---|---|
| 原文版本、块和引用 | 文档入口登记 `originals`，`documents` 保存块，`source_locations` 连接两者，`evidence` 把对象映射到引文 | 直接写块可能缺全文坐标。版本变化要给新版本号 |
| 参与关系、方向和事件 | 来源块提交时生成 | 抽取漏项需补抽或修订，索引重建没有修复语义的能力 |
| 一跳分组 | 变动中心提交前检查，必要时写 `neighborhood_pages` | 老库可调用 `repartition(centers)`，不请求模型 |
| 目录与上下文 | 批量导入结束时刷新本次涉及的文档 | 单篇、单块写入后需要时显式调用 `build_catalog` 和 `build_frames` |
| 向量 | 有编码器时处理 `vector_jobs`，没有时可继续关键词检索 | 更换模型、指纹不兼容或队列积压时运行 `reindex` |
| 热点组、阶段摘要、用户规则 | 分别显式调用 `summarize_hubs`、`build_checkpoints`、`build_rules` | 资料变化后按受影响的中心、文档或可信来源刷新。不能假定普通写入已执行这三步 |
| 引用热度 | 可写库默认启用。成功回答后，满足核验要求的最终引用才产生增益 | 固定评测和不希望跨用户共享热度的场景关闭 `citation_memory` |
| 焦点、阅读档案、临时结论 | Agent 的一次查询或宿主任务 | 不需要重建或定期总结。新的任务不应沿用旧的 R 编号 |

### 原文的两种切法

`chunk` 是写入和引文定位单位。`segment` 是阅读单位，例如一个段落或一次发言。一个阅读单位可以跨块。`SourceAdapter.segment` 从原文提供结构信号，`GenericTextAdapter` 处理普通文本。自有格式可通过 `Graph.ingest_documents(adapter=...)` 传适配器。应保存说话人、时间和引号所在的上下文，不要用问题、答案或评分标签补充材料。

`build_catalog` 形成 `source_docs` 和 `source_segments`，便于顺序浏览或定点回读。`build_frames` 在 `chunk_frames` 保存上下文，处理时间和地点的延续、变化及层次。它帮助模型理解「那天」「在那里」，不能独立证明事件发生，也不会给冲突事件自动选出胜者。参见 [adapters.py](../mcs/core/adapters.py)、[catalog.py](../mcs/core/catalog.py) 和 [frames.py](../mcs/core/frames.py)。

### 向量与热点组

[向量索引](../mcs/core/index.py)把中心本身和完整可见一跳分开编码。一跳超过 `min(8000, view_bytes)` 字节时保留自身向量。对已有一跳向量的对象，向量分由 0.5 × 当前检索词对一跳、0.3 × 原问题对一跳、0.2 × 当前检索词对自身组成。混合检索还会融合关键词排名。事件和来源块不做一跳编码。

`embedding="off"` 只用关键词，`"http"` 请求配置的服务，`"local"` 使用进程内编码器，`"auto"` 优先看显式服务 URL，其次看本地安装状态，否则关闭。自动选择不等于自动下载。参见[安装与接入](integration.md)。

[热点摘要](../mcs/core/summaries.py)默认从压力中心选实体，至少 12 条可见事实才考虑聚组。成员存在 `summary_members`。生成失败或未配置模型时可退回成员摘录。已建分组且展开成本超过阈值时，普通 `associate` 可先显示 G 组。带 `query` 时还可能展示少量相关事实。新写入的事实可把原组标为 `[stale]`，此时优先核对原始参与关系，随后按中心刷新。G 组重建后 ID 可能变化。

### 阶段摘要和两种 checkpoint

**导入断点**是任务目录中的进度、缓存和隔离记录，用于故障续跑。**阶段摘要**是 `build_checkpoints` 生成的文档阅读材料，放在同一个 SQLite 库中。清空任务目录不会清空库中的摘要，重新生成摘要也不会重新建图。

阶段摘要按文档顺序读取来源块。默认以 6,000 字符为组批目标，累计达到 16,000 字符或到文档末尾时要求落一个阶段。中间可由模型决定边界。结构化条目携带来源 ID，生成失败时可以退回原文预览。指定文档刷新时会重新处理这些文档，不能把再次调用当成零开销。见 [build_checkpoints](../mcs/core/summaries.py)。

| `checkpoint_mode` | 检索阶段 | 末轮 |
|---|---|---|
| `off` | 不注入 | 不注入 |
| `final`，默认 | 不注入 | 允许 |
| `nav` | 允许导航 | 不注入 |
| `both` | 导航并提示核对原文 | 允许 |
| `nav_verify` | 导航并提示核对原文 | 移除派生摘要 |

这些开关控制 Agent 的派生摘要展示，不触发建库。实际加入多少还取决于摘要是否存在、预算和问题相关性。按文档优先分配可避免长文占满窗口，但未匹配的阶段仍可能遗漏。`stage_ledger` 另由本次工具观察生成，`checkpoint_mode="off"` 也不会删除已读原文。末轮投影的剩余额度低于 1,024 时不再注入阶段摘要，把空间留给原文证据。

### 用户规则和普通偏好事实

「周岚偏好书面通知」是可查的事实。它本身没有资格指挥当前用户的助手。若应用确知某条指令来自用户本人，可通过 `trusted_sources` 或 `source_filter` 限定候选，再调用 `build_rules`。未指定可信边界时构建会跳过。混合多人对话的整块不宜直接加入白名单，过滤器要能核实发言归属。

[规则层](../mcs/core/rules.py)根据来源顺序处理生效、替代和撤回。可复用分类结果时仍会重新检查信任条件。`match_rules` 根据问题与触发条件做词项和可选向量匹配，默认最多 6 条、1,800 UTF-8 字节，不另调语言模型。应用需显式配置 [GraphPreferenceProvider](../mcs_agent/answerer.py) 才会把匹配结果交给回答流程。审核时检查来源、命中理由、是否仍生效和本次注入顺序。

## 升级和验证清单

1. **只改检索、末轮复核或回答提示**。保留图快照和派生层，使用新目录重跑查询。旧回答缓存不会自动变成新结果。
2. **只改目录、上下文标记或摘要**。在副本上只重算对应派生数据。检查旧摘要来源、覆盖范围、脏标记和成员数。固定查询配置再做配对比较。
3. **更换编码器**。检查指纹、维度和队列。重建向量后再比较；使用向量聚类的热点组也应评估是否重算。
4. **改抽取、消歧或来源切分**。已有知识不会自动更新。少量错误可走有证据的修订，大范围变化应从原文另建对照库，避免重用旧抽取缓存或触发同版本去重。

查问题时先在副本上核实各层是否存在。以下是面向当前原生库的只读 SQL，较早的库可能缺表。

```sql
SELECT kind, count(*) FROM nodes GROUP BY kind;
SELECT count(*) FROM active_events;
SELECT reason, count(*) FROM pending GROUP BY reason;
SELECT count(*) FROM vector_jobs;
SELECT model, kind, count(*) FROM vectors GROUP BY model, kind;
SELECT scope, dirty, count(*) FROM summaries GROUP BY scope, dirty;
SELECT count(*) FROM source_docs;
SELECT count(*) FROM source_segments;
SELECT count(*) FROM chunk_frames;
SELECT count(DISTINCT src) FROM neighborhood_pages;
```

空表需结合配置解读。关闭向量后仍有任务并不代表写入失败。没有热点组时先查压力和可见事实数量。没有阶段摘要时调节展示模式也不会产生内容。
