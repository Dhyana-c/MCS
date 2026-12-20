# MCS 开源发布与宣传方案

执行周期：2026 年 12 月 20 日至 27 日（北京时间），所有帖子尚未发出。零广告预算，单作者维护，优先面向正在做 **Agent 记忆、跨文档问答、MCP 集成** 的开发者。

## 一、核心定位（一句话立住）

> **MCS — 面向大模型的有界上下文记忆引擎**  
> 不赌无限大上下文窗口，也不做黑盒 Top-K 切片。把上下文锁死成有限工作记忆（如 `50K`），把长期记忆组织成可探索、可遗忘、可回读原文、可撤销纠错的知识图谱（存储层与协议解耦，当前默认内置单文件实现，零外部依赖即可跑）。

- **English**：*MCS is an open-source bounded-context memory engine for LLMs. It treats the context window as limited working memory and lets agents explore a growing knowledge graph, revisit verbatim sources, and stay inside a fixed per-turn budget.*
- **核心硬数字（统一引用自 [full_v3_20261220.md](bench/multihop_rag/reports/full_v3_20261220.md)）**：
  - **MultiHop-RAG 官方全量 2,556 题**（609 篇文章，官方 `retrieval_evaluate.py` 原版算法评分全部 `2,255` 道有答案题；`DeepSeek-V4.1-Flash-1017` 关推理 + 本地 `BGE-M3` + `50K` 窗口）
  - **实际回读片段**：`Hits@10` **94.81%** / `Hits@4` **89.58%** / `MRR@10` **67.45%** / `MAP@10` **36.39%** / 证据句召回 **64.38%**
  - **对应固定存储块**：`Hits@10` **93.04%** / `Hits@4` **80.84%** / `MRR@10` **61.38%** / `MAP@10` **31.63%**
  - **未见新题（剔除早期 300 题开发集，共 1,975 有效题）**：片段 **94.48%** / 固定块 **92.56%**
  - **成本与延迟**：均题 `87,115` token，`16` 并发 `P50 = 41.78s` / `P95 = 82.10s`，向量错误 `0`
- **图结构与压缩实证（见 [report_20261220.md](bench/stress/report_20261220.md)）**：三类对象（实体 / 事实 / 不可变事件）、无属性边、`fact_entities` 与 `adjacency` 分离、逐字校验与异步 `vector_jobs`。连续写入移除 `887` 条可见方向、609 篇大图定向压缩移除 `673` 条方向（`19` 个被 `50K` 拦截中心中 `8` 个恢复完整送达），零断链、SHA-256 完全一致。
- **统一入口**：[GitHub](https://github.com/Dhyana-c/MCS) · [Issues](https://github.com/Dhyana-c/MCS/issues) · [全量报告](bench/multihop_rag/reports/full_v3_20261220.md) · [中文技术长文定稿](docs/launch-article-zh.md)

## 二、语气原则（避免再写 low）

1. **硬核结果和数据开场**，不要用“张三借调”的样例故事占首屏（它只属于 Quickstart）。
2. **不拿 SQLite 当卖点**：存储层是可替换实现细节，真正卖的是“有界工作记忆 + 可追溯探索循环”。
3. **不用廉价营销词**（“重磅/炸裂/颠覆/革命性/赋能”全部禁用），用冷静、克制、敢亮短板的工程师语言。
4. **讲真实踩坑**：我们从 `74.29%` 迭代到 `94.81%` 的三件反直觉发现（人话提示词、`evidence_guidance` 矫枉过正、长文翻页 bug）比任何形容词都抓人。
5. **边界大方写明**：V3 英文评测配置非默认策略、检索证据分非端到端 QA 准确率、`MRR@10` 低于榜首参考 `Lumimax`（74.25%）、动态片段粒度差异、`null_query` 均耗 `115.8K`、`associate` 调用极少（`0.046/题`）——写清楚反而显得专业可信。

## 三、本周验证目标

争取让 **10 位外部开发者**跑通本地演示，其中 **5 位**用自己的非敏感文档完成一次可回溯问答，至少 **2 位**提交具体失败案例（国内外各争取 ≥1 个真实接入），用真实反馈决定下一步迭代顺序。

## 四、发布排期

| 时间 | 渠道 | 动作与唯一诉求 |
|---|---|---|
| 12/20 晚 / 12/21 上午 | GitHub | 同步更新中英文 README 首页、确认 PyPI `0.2.1` 安装顺畅、附全量报告链接 |
| 12/21 上午 | [V2EX 分享创造](https://www.v2ex.com/go/create) | 发下面的中文短版首帖 + 一张 Web UI“执行轨迹+原文回读”截图 |
| 12/21 12:15 | 知乎 / 掘金（选一处首发） | 导入 [docs/launch-article-zh.md](docs/launch-article-zh.md) 深度拆解长文，配 3 张 PNG 图 |
| 12/21 22:00 | [Show HN](https://news.ycombinator.com/showhn.html) | 纽约周一 09:00 / 伦敦 14:00。作者亲写英文标题与正文，留 90 分钟值守答疑 |
| 12/22 09:00 | 原帖 & GitHub Issues | 集中修高频 1–3 个问题，在原帖回补修复版本与复测命令 |
| 12/22 21:00 | X 英文预告 / DEV Community | 发短帖或工程复盘（遵守社区版规、披露作者身份） |
| 12/23–27 | 已试用者 & GitHub | 回访真实接入，发一份双语周报：一个成功案例、一个失败案例、下一版计划 |

*(若精力有限，只保 **V2EX + 知乎/掘金 + Show HN** 三个主阵地。)*

## 五、可直接发布的素材

### 1. 中文短版首帖（V2EX / 即刻）

**标题备选**
- 做了个有界上下文的开源 Agent 记忆引擎 MCS：锁死 50K 窗口，MultiHop-RAG 全量 2,556 题做到 94.81% Hits@10
- 不靠百万上下文：开源 Python 记忆引擎 MCS 实测 MultiHop-RAG 全量 2,556 题（94.81% Hits@10）

**正文**

现在做 Agent 记忆，两条主流路线各自卡在明显天花板上：一是硬塞超长上下文，语料一涨成本和注意力都失控；二是扁平向量库 Top-K 召回，多跳和跨文档核验容易漏前提，而且召回过程是个黑盒。

我做了个换思路的开源 Python 引擎 **MCS（Maximum-Context Subgraph）**：
- **上下文是有界工作记忆**（单轮锁死 `50K`），外部是**可持续生长的长期记忆图**（实体 / 事实 / 不可变事件 / 原文版本与字符坐标；存储层与检索协议解耦，当前默认内置单文件实现，零外部依赖即可跑）。
- **检索是模型驱动的探索循环**：找线索 → 沿关系补缺 → 回读原文核实（`read_source`）→ 放掉旧工作材料但保留引用编号随时 `restore` → 交付带引用的回答与完整执行轨迹。

刚跑完 **MultiHop-RAG 官方全量 2,556 题**（609 篇文章，官方 `retrieval_evaluate.py` 原版算法评分全部 `2,255` 道有答案题，`DeepSeek-V4.1-Flash-1017` 关推理 + 本地 `BGE-M3`）：
- **实际回读片段**：`Hits@10` **94.81%** / `Hits@4` **89.58%** / `MRR@10` **67.45%** / `MAP@10` **36.39%**
- **对应固定存储块**：`Hits@10` **93.04%** / `Hits@4` **80.84%** / `MRR@10` **61.38%**
- **剔除早期 300 题开发集后的 1,975 道未见新题**：片段 **94.48%** / 固定块 **92.56%**
- **成本与延迟**：均题 `87,115` token（16 并发 `P50 = 41.78s`），按平价 Flash 路线算不到 1 分钱/题。

边界也坦白写在明面：这是 V3 英文评测配置的**检索证据评分**（非端到端语义回答正确率，不等同产品默认策略成绩）；`MRR@10` 低于公开榜单参考 `Lumimax` 的 `74.25%`，动态回读片段粒度与传统固定切块不完全等价；`301` 道无答案题均耗 `115.8K` 还有止损空间；本轮极少直接展开图节点（`associate` `0.046/题`），图遍历/压缩的独立收益还在单独验证。

MIT 开源，PyPI 已发 `0.2.1`，内置离线四区面板（导入 / 问答 / 图谱 / 执行轨迹）和 MCP server：

```bash
python -m pip install "mcs-core[agent]==0.2.1"
mcs serve --demo --lang zh
```

- GitHub：https://github.com/Dhyana-c/MCS
- 全量报告与复现命令：`bench/multihop_rag/reports/full_v3_20261220.md`

如果你也在折腾 Agent 记忆或跨文档问答，欢迎来拍砖——最想知道它在什么真实场景下会漏读或失控。

### 2. 中文深度长文（知乎 / 掘金）

完整成品已独立存放在 [docs/launch-article-zh.md](docs/launch-article-zh.md)，导入前只需把里面的 mermaid 架构图和 1 张迭代柱状图 + 1 张 Web UI 执行轨迹截图导成 PNG 上传图床。

### 3. X 英文短帖

> Most agent memory systems bet on bigger context windows or flat Top-K chunks. I built **MCS**, an open-source Python memory engine that locks each turn to a 50K working window and lets the model explore a growing graph, revisit verbatim sources, and recover dropped context by ref.
>
> On the full official **MultiHop-RAG** benchmark (2,556 queries / 2,255 answerable, official `retrieval_evaluate.py`, DeepSeek-V4.1-Flash-1017 + BGE-M3, V3 eval profile):
> - Read excerpts: **94.81% Hits@10** / **89.58% Hits@4** / **67.45% MRR@10**
> - Fixed chunks: **93.04% Hits@10**
> - Unseen 1,975 holdout: **94.48%** / **92.56%**
> (Avg 87K tokens/q, p50 41.8s; retrieval score, not QA accuracy.)
>
> MIT, zero-key offline demo included: `pip install "mcs-core[agent]==0.2.1" && mcs serve --demo`
> https://github.com/Dhyana-c/MCS

### 4. Show HN 作者准备卡

[HN 社区规则](https://news.ycombinator.com/newsguidelines.html)要求作者亲写标题、正文与回复，**不要直接粘贴本文文案**。提交前备好 4 个事实：
1. 你自己遇到过的真实上下文/检索失误（设计动机）；
2. 为什么锁死单轮窗口而不是直接堆 `1M` 上下文；
3. 评测里 `94.81%` / `93.04%` 和 `Lumimax` `92.95%` / `74.25%` 的口径差异、以及无答案题成本与 `associate` 低调用率；
4. 离线演示哪些是预设的、真实模型会耗多少 token。

### 5. 45 秒实录脚本

| 时间 | 画面 | 讲清楚什么 |
|---|---|---|
| 0–8s | 展示 `2,556` 题全量结果对比表 | 锁死 `50K` 窗口做到 `94.81%` / `93.04%` |
| 8–22s | 打开 Web UI：执行轨迹 → 搜线索 → `read_source` 回读 | 和普通聊天框/黑盒 RAG 的根本区别 |
| 22–36s | 切到图谱与原文高亮 | 事实、事件、字符坐标可核验、可撤销 |
| 36–45s | 终端两条命令 + GitHub 地址 | 零密钥 30 秒本地跑起来 |

## 六、反馈跟踪

每天 `09:00` 与 `21:00` 记录：跑通演示人数、完成自有文档问答人数、具体失败案例与阻塞版本（自愿回复去重，不加隐式遥测）。

| 观察到的情况 | 下一步 |
|---|---|
| 两位以上用户遇到同一安装错误 | 暂停扩大发布，先补兼容性与安装文档 |
| 跑通 demo 多，但没人导入自己文档 | 优先简化首屏接入和最小 Python 示例 |
| 反馈太贵或太慢 | 重点落快慢双轨路由和 `null_query` 早退止损 |
| 反馈图遍历没发挥作用 | 单独设计需要多跳关系/压缩的评测并优化工具选择 |
