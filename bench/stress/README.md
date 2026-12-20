# MCS 容量与连续压缩实验

[2026-12-20 实验结果](report_20261220.md)

本目录分开测三件事。图上能否沿保留方向到达原事实，Agent 能否把完整一跳放入下一次请求，模型能否通过检索回答早期问题。三者不能互相替代。

## 运行

从项目根目录执行。先安装项目评测依赖。在线命令从环境变量 MCS_API_KEY 读取凭据，使用兼容 OpenAI 的端点和支持关闭推理的模型。以下 PowerShell 示例假定已设置 MCS_BASE_URL 和 MCS_MODEL。使用未占用的输出目录，每次在线运行都会产生费用。

~~~powershell
$shared = @("--model", $env:MCS_MODEL, "--base-url", $env:MCS_BASE_URL)
python -m bench.stress.growth bench/stress/outputs/pilot --view 1600 --waves 6 18 40 @shared
python -m bench.stress.growth bench/stress/outputs/linked --linked --seed 1897 --waves 48 96 160 --workers 12 --passes 12 --cap 4000000 @shared
python -m bench.stress.summary bench/stress/outputs/linked
~~~

- waves 是累计组数，必须递增。每组包含 5 名员工或 5 件藏品、一个共同归属和一个带日期的事件。linked 额外生成独立地点文档，问题需要跨文档找编号。固定种子和完整规模可重建同一批文本，模型输出和节点 ID 会变化。
- 使用产品的 ingest_documents、maintain 和 Agent.chat。每轮先写后问，维护后重开数据库再问。取最早两组和最新两组，不向模型展示目标、评分、组号或标准来源。每次最多 8 轮，按原有策略收尾。无向量服务，未开启读时改图。没有手工补图或挑选回答。
- contains 只检查回答是否含目标数字，retrieved / cited 检查所需文档是否全部进入 ranked_docs / ranked_used。共享节点可能关联多个原文，不能据此断定逐句引用正确。rejected 是本轮数量，cuts 为累计值。摘要只读取完整运行。
- 复用现有预算表。usage.json 的 query 还包含压缩审核，charged 包括无法结算的预留。cap 是每次运行的总额度，默认增长实验 300 万，维护实验 100 万。窗口和累计费用独立控制。

## 在已有图上测完整一跳

~~~powershell
$db = "path/to/graph.db"
python -m bench.stress.admission $db bench/stress/outputs/real50000.json
python -m bench.stress.admission $db bench/stress/outputs/real150000.json --window 150000
python -m bench.stress.maintenance bench/stress/outputs/review $db bench/stress/outputs/real50000.json @shared
~~~

前两条离线执行。只读打开源库，用 SQLite backup 创建临时副本。扫描所有实体和事实，选出全部超过默认视图目标的节点以及目标内最大的一个。用本地传输桩发起一次 associate，检查下一次模型请求中解码后的 node.text 与完整一跳是否逐行一致，允许重排，保留重复次数。该探针不生成语义答案。请求预算使用产品的非严格 UTF-8 字节估计、4096 输出预留和 1024 余量。

第三条在线执行。使用同一未变更的源库和对应基线，在独立保留的副本上仅对预算拒绝的中心做最多 4 轮维护。候选路径文本会发送到指定端点审核。检查原文、证据、节点、事实参与者、事件和事件引用的摘要是否变化，再检查所有丢失方向的证明路径。重新打开副本，按原预算复测相同节点。输出含原始数据，请保护好本地 outputs 目录。

当前版本的离线探针会继续调用 restore 取回全部分组。deliveries 为送达次数，full 按去重中心后的完整记录集合判断。maintenance 和下方在线定位实验均接受旧版预算拒绝或新版需要分组的节点。运行在线定位时会将事实片段与工具返回内容发送至指定端点。

~~~powershell
python -m bench.stress.navigation bench/stress/outputs/dev $db bench/stress/outputs/real50000.json --cap 1000000 @shared
python -m bench.stress.navigation bench/stress/outputs/check $db bench/stress/outputs/real50000.json --held-out --cap 2000000 @shared
~~~

按视图大小排序，每隔四个中心并加上最后一个作为开发样本，剩余中心用于留出检查。固定同一数据库和基线文件以保持分组一致。题目引用事实节点的内容片段，该内容可能是原文概括。
