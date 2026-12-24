# MCS 发布材料

- [中文图文稿](docs/launch/zh-CN.md)
- [English article](docs/launch/en.md)

每篇文章配有同语言的认知类比图、离线问答截图、检索路径示意图和全量评测图。发布到社区时请将对应的四张 PNG 一起上传。

## 英文 X 短帖

I open-sourced MCS, a Python/SQLite memory engine for LLM agents. It lets models navigate a knowledge graph, shift focus and recover source evidence. Full MultiHop-RAG (2,556 questions): 94.81% excerpt Hits@10, 93.04% stored-chunk Hits@10. https://github.com/Dhyana-c/MCS

该文本可作为一条英文短帖。第二条回复可以补充全量报告与无密钥演示命令。

## Show HN 作者事实清单

[Show HN](https://news.ycombinator.com/showhn.html) 欢迎用户可以立即使用的亲手开发项目。HN 要求发帖者亲自撰写帖子与交流内容，请用自己的文字描述下列事实。

- 项目由你开发，使用 Python、SQLite、MIT 协议。
- 设计动机是长期记忆持续增长时，模型需要按问题逐步取回知识，并管理每轮有限的上下文。
- 模型能决定下一步搜索、沿图展开、回读、切换焦点或者结束。
- 图中保留可追溯事实与不可压缩事件，语义审核的裁边有替代路径证明。
- 读者可以无 API key 打开 Web 体验预设问答、图谱和溯源。
- 完整运行 2,556 道 MultiHop-RAG 问题。官方评分统计 2,255 道有答案题，Hits@10 94.81% / 93.04% 对应实际片段和固定存储块。
- 诚实解释评测配置与成本。V3 有额外的英文证据核实要求，平均约 87K token，median 41.78s。
- 讨论主题可以是如何验证上下文管理与图压缩的独立价值，以及如何把查询成本降下来。

提交项目仓库链接，跟帖由作者本人回答。参见 [HN 社区规则](https://news.ycombinator.com/newsguidelines.html)。

## 常见技术问题与答复参考

| 问题 | 回答要点 |
|---|---|
| 与普通文档检索有什么区别？ | 通过持久化的实体、事实、事件和证据组织长期知识，模型按问题主动选择搜索、扩展关系、回读或恢复材料。图结构可以跨查询复用。 |
| 与 Claude Code / Codex 的索引相比，节省多少 token？ | MCS 在同一批知识反复查询时有摊薄建图成本的潜力。目前尚未完成同模型、同题、同预算的文件检索对照，暂无可靠的节省比例。 |
| 上下文会永远不溢出吗？ | 适配器在调用前检查完整请求，超大一跳可按完整记录分组。累计预算、单条记录过长与供应商实际窗口仍可能导致查询不能完成。 |
| 93.04% 是回答准确率吗？ | 是固定存储块的官方 Hits@10，即前十包含至少一条标准证据句的题目比例。语义问答正确率要另行核实。 |
| 目前是 MultiHop-RAG SOTA 吗？ | 公开的是完整题组官方检索评分。固定块 Hits@10 93.04%，与官方榜单公开的 Lumimax 92.95% 接近；MRR 等其他指标尚有差距。当前可以讨论具体指标，尚无充分证据支持综合 SOTA。 |
| 支持多模态吗？ | 当前产品重点是文本。未来可在输入层增加多模态理解，图内仍统一使用实体、事实和事件，并增加页码、区域、时间区间等证据坐标。 |
| 什么时候用它？ | 试验需要持续积累资料、跨文档关联和可追溯证据的 Agent 工作流。使用自己的资料或自由问答时需要配置模型。 |
| 如何获取最新源码？ | git clone https://github.com/Dhyana-c/MCS.git，然后 python -m pip install ".[agent]"；默认演示可用 PyPI 0.2.1。 |

## 公开数据与素材链接

- 项目：[MCS GitHub](https://github.com/Dhyana-c/MCS)
- 全量评测：[2,556 题报告](https://github.com/Dhyana-c/MCS/blob/main/bench/multihop_rag/reports/full_v3_20261220.md)
- 评测提示词：[公开 V3 配置](https://github.com/Dhyana-c/MCS/blob/main/bench/multihop_rag/profiles/english_v3.json)
- 压缩与容量：[压力测试报告](https://github.com/Dhyana-c/MCS/blob/main/bench/stress/report_20261220.md)
- 安装包：[PyPI](https://pypi.org/project/mcs-core/)
- 官方指标定义：[MultiHop-RAG](https://github.com/yixuantt/MultiHop-RAG)
