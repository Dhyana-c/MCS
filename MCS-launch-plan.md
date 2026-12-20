# MCS 中国与全球开源首发计划

执行周期为 2026 年 12 月 19 日至 26 日，全部时间为北京时间。以下是建议排期，帖子尚未发布。默认由一位作者负责对外交流，零广告预算，优先服务正在做 Agent 记忆、文档问答和 MCP 集成的开发者。

## 第一周要验证什么

首要目标是让 10 位外部开发者跑通离线示例，其中 5 位用自己的非敏感文档完成一次可回溯的问答，至少 2 位提供具体失败案例。中国和海外各争取至少 1 个真实接入。目标用于决定下一步做什么，不是流量预测。

**中文定位**　MCS 让 Agent 按问题逐步读取记忆，沿实体和事实找线索，需要时回到原文核对。

**English**　MCS is an open-source Python memory engine for agents. It lets an agent follow links between facts, revisit the original text, and work within a context budget.

**统一入口**　[GitHub](https://github.com/Dhyana-c/MCS) · [反馈](https://github.com/Dhyana-c/MCS/issues) · [全量评测报告](https://github.com/Dhyana-c/MCS/blob/main/bench/multihop_rag/reports/full_v3_20261220.md)

## 今天可以发布什么

**建议今天开放开发者预览。** 发布入口选已可安装的 PyPI 0.2.1。新分组逻辑、压力检测和更新后的示例可从最新源码体验。PyPI 0.2.1 保留为已验证的离线演示入口。

- 已验证。在 Windows、Python 3.13.5 的两个独立虚拟环境中，匿名克隆 GitHub main（3b5ea7f）和安装 PyPI 0.2.1 均通过。中英文 CLI、Web 首页与 API、示例问答、事件、图谱、回读和轨迹均能运行。尚未验证不同网络和全新用户能否独立完成操作。
- 已知边界。离线回答为预设，真实抽取可能将同一人拆成多个实体。真实问答可能需要多轮调用。服务无认证，只在本机使用，先用非敏感样例，远程模型会收到相关内容。
- 今天首选图文，视频可后补。收集安装环境、失败步骤和已脱敏的问题。不要公开密钥、原文或未脱敏的追踪。

### 试用命令

在 Python 3.10+ 虚拟环境中执行以下两条命令，然后打开 http://127.0.0.1:8000 。

~~~bash
python -m pip install "mcs-core[agent]==0.2.1"
mcs serve --demo --lang zh
~~~

英文入口为 `mcs serve --demo`。成功标志是能在图谱里看见人员和部门，用两道示例问题分别查看带出处的回答和证据不足的提示。

## 发布日历

时间按作者能够在线答疑安排，无平台流量保证。12 月 20 日是周日，先小规模试用。21 日周一再做英文技术首发。若作者不能值守，整体顺延。

| 日期与时间 | 对象与渠道 | 行动与唯一诉求 |
|---|---|---|
| 12/20 有空回复时 | [V2EX 分享创造](https://www.v2ex.com/go/create) | 若账号可发帖，直接公开分享。附两条试用命令和一张脱敏截图，只问能否从图谱找到借调通知 |
| 12/20 发帖后 | 原帖、GitHub Issues | 有人回复就处理具体问题。无人回复也不重复发帖，不以找到试用者作为发布条件 |
| 12/21 12:15 | 掘金或知乎，选一处 | 写技术拆解，展示压缩前后路径、出处及一个失败案例。引导自行复现 |
| 12/21 22:00 | [Show HN](https://news.ycombinator.com/showhn.html) | 对应纽约周一 09:00、伦敦 14:00。作者亲写并提交仓库地址，留 90 分钟回答问题。若英文说明或安装仍有阻塞，延后 |
| 12/22 09:00 | GitHub 与两端原帖 | 集中修复最高频的 1–3 个问题，在原帖补充修复版本和复测命令 |
| 12/22 21:00 | 英文开发者社区 | 在 DEV Community 写实现笔记，或选择允许作者自荐的 Reddit 社区发布一次有复现实验的技术讨论。先阅读当天版规，披露作者身份 |
| 12/23–26 | 已试用者、GitHub | 回访真实接入，发布双语周报。列出一个成功案例、一个失败案例和下一版要修的具体问题。对外引用反馈前取得同意 |

若只能维护两个平台，保留 V2EX 和 Show HN。GitHub 始终保存最新安装步骤与问题修复。第一周不安排付费推广、批量私信和多群刷屏。

## 可直接使用的素材

### 中文社区首帖

**标题**　我做了个开源的 Agent 记忆引擎，想让模型顺着线索回查原文

一个人临时借调到市场部，正式编制仍在研发部。如果你问他属于哪个部门，助手能解释两条记录的区别，并指出依据吗？

我做了 MCS，一个开源的 Python 记忆引擎。它用 SQLite 保存实体、事实、事件和原文，让 Agent 沿关系查找线索，再回读文档。今天先开放开发者试用。

在 Python 3.10+ 环境运行 `python -m pip install "mcs-core[agent]==0.2.1"`，然后运行 `mcs serve --demo --lang zh`，打开 http://127.0.0.1:8000 。离线模式展示预设问答、图谱和来源，不需要密钥。导入自己的资料和自由问答需要接入模型。

仓库 https://github.com/Dhyana-c/MCS 。最想知道你在哪一步卡住，或者哪条需要跨文档核对的信息被漏掉了。请只分享脱敏例子。

### X 英文短帖

Alice was on loan to Marketing but still belonged to R&D. Can an agent show both sources? I built MCS, an open-source Python memory engine. Explore the graph and scripted answers in the offline demo. No API key needed. https://github.com/Dhyana-c/MCS

### 技术长文选题

- 中文《借调和编制，Agent 能分得清吗？》用同一个例子讲有向路径、事件保留和回读，末尾给出可复现实验与失败场景。
- English: *What an agent misses after retrieval*. Show one question, the candidate documents, what the agent actually read, and what it cited. Explain the cost of another read and invite a reproducible counterexample.

### Show HN 作者准备卡

[HN 社区规则](https://news.ycombinator.com/newsguidelines.html)要求自行写作，禁止发布生成文本和自动发帖。请作者自己写标题、正文和回复，不复制本计划中的文案。[Show HN 说明](https://news.ycombinator.com/showhn.html)要求标题以 Show HN 开头，项目可直接试用，作者在场交流，不拉票、不组织评论。

提前准备四个事实。你亲历过什么上下文问题？为什么选择方向性压缩？离线示例中哪些步骤是预设的？目前哪类问题最容易漏读证据？提交可试用的仓库链接，准备好回答使用成本和已有工具的差异。

### 可选录屏

前 10 秒展示借调和编制的问题，再用 20 秒打开图谱、通知和人事记录，最后演示没有薪资证据时如何回答。全程明确标注离线演示和预设回答。真实模型另录，保留等待时间说明。

## 数据与反馈

已公开版本的帖子优先引用能复现的示例。[全量报告](bench/multihop_rag/reports/full_v3_20261220.md)已经覆盖 609 篇文章和 2,556 道题。官方文本匹配评分统计 2,255 道有答案题，实际回读 Hits@10 为 94.81%，对应固定块为 93.04%，两者的 MRR@10 分别为 67.45% 和 61.38%。从 300 题之外新增的有答案题上，片段 Hits@10 为 94.48%，固定块为 92.56%。公开说明使用 V3 英文评测配置、DeepSeek、BGE-M3 和 16 并发，平均累计 87,115 token/题，耗时中位数 41.78 秒。请勿将命中率当作回答正确率，不承诺永不遗忘、绝不溢出或零成本。

**每天 09:00 和 21:00**　记录各渠道的有效反馈、明确跑通 demo 的人数、完成自有资料问答的人数、阻塞问题和修复版本。用自愿回复去重，不加入隐式遥测。[GitHub Traffic](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-traffic-to-a-repository) 的访问、完整克隆和来源站点只作辅助信号，不能证明安装成功。

| 观察到的情况 | 下一步 |
|---|---|
| 两位用户遇到同一安装错误 | 暂停下一波发布，补兼容性测试与安装说明 |
| 运行 demo 的人多，但不会导入自己的资料 | 优先改首屏和可复制示例 |
| 能问答但没有原文、开销太大 | 收集脱敏案例，优先检查回读选择和停止条件 |
| 国内外反馈差异明显 | 分开核对下载、模型兼容、语言和文档问题，再决定优化顺序 |
