# 别名抽取字段定义对照

## 目标与结果

在上一轮 [别名与语言实验](extraction-alias-language-20261222.md) 的相同 81 个输入分块上，进一步对照实体指代步骤、别名证据、显式局部 ID 绑定以及简单字段定义。使用同一模型、同一调用管线、同一引用校验、12 路并发及每组 2M token 上限。参与者的已知别名仅用于离线诊断。

| 指标 | 原版 | 上轮别名约束 | 实体指代步骤 | 别名证据 | 局部 ID 绑定 | 简短定义 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 分块 | 81 | 81 | 81 | 81 | 81 | 81 |
| 实体 | 503 | 540 | 499 | 444 | 555 | 466 |
| 事实 | 630 | 622 | 681 | 622 | 725 | 612 |
| 事件 | 56 | 64 | 57 | 70 | 61 | 53 |
| 拒绝抽取项 | 19 | 17 | 31 | 28 | 38 | 18 |
| 总别名 | 104 | 127 | 185 | 88 | 65 | 149 |
| 原文无逐字匹配的别名 | 2 | 1 | 0 | 1 | 0 | 1 |
| 参与者别名 | 83 | 77 | 128 | 71 | 56 | 107 |
| 已知正确参与者别名 | 73 | 70 | 109 | 53 | 48 | 96 |
| 已知跨参与者别名冲突 | 8 | 5 | 13 | 14 | 5 | 8 |
| 冲突占参与者别名比例 | 9.64% | 6.49% | 10.16% | 19.72% | 8.93% | 7.48% |
| 抽取请求 | 109 | 111 | 114 | 109 | 112 | 102 |
| token 合计 | 146,109 | 162,294 | 190,864 | 205,140 | 185,626 | 137,147 |

简短定义保留原有实体结构，已知正确的参与者别名增加 23 条，已知冲突数量与基线相同；冲突率较低，单次运行总 token 也较低。实体、事实与事件数量均有所减少，尚未评估语义召回及问答表现。复杂方案没有稳定改善别名质量，故只将以下两句话加入产品默认抽取提示，其余保留在评测入口。

> aliases 表示原文中与该实体指向同一个实际对象的其他名称，例如全称、简称、昵称。实体提到或称呼的其他对象的名称不属于该实体的别名；没有明确别名时填 []。

已经逐字核验当前产品抽取提示与实际测量的 `alias-definition` 请求相同，且历史四组提示保持原样。建图流程继续使用现有抽取和消歧逻辑。

## 错误原因复核

别名证据组的 14 条错误归属中，11 条的解释实际上明确指出昵称指向另一位参与者。例如，模型解释了发言者正在用昵称称呼对方，却将该昵称写进发言者的数组。其余三条的指代判断本身错误。该诊断说明输出归属错误和语义理解错误均存在。

显式 ID 绑定能让代码依据模型输出的目标 ID 填充既有 aliases 数组，但已知正确的参与者别名降至 48 条，因而未采用。证据组与 ID 绑定组均只增加单次抽取调用内的输出结构，没有新增抽取模型轮次。

## 通用语料冒烟验证

对以下六个独立短文本，原版及四种新提示分别使用相同产品抽取流程实际运行，并核对输出的指代与别名。五组均满足下列目标。这是针对明确场景的冒烟检查，不能代表真实大规模语料准确率。

| 输入 | 检查点 |
| --- | --- |
| `Nora: Hello, Val!`、`Valerie: Hi, Nora. My friends call me Val.`、`Nora: Nice to see you again.` | Val 归属 Valerie，Nora 独立 |
| `National Water Research Institute (NWRI) hired Sofia. NWRI works with River Engineering Ltd.` | 组织简称和聘用对象正确区分 |
| `澜云三号（简称澜三）是北辰公司的产品。北辰公司还发布了澜云四号。` | 产品简称归属正确，其他产品和公司独立 |
| `海桥公司的工程师陈晨负责设备维修。远峰公司的工程师陈晨负责市场调研。两人此前从未见过。` | 两位陈晨有独立局部 ID |
| `Marco told Elena that Sophie, nicknamed Soph by her family, had joined the cycling club.` | 转述中的昵称归属 Sophie |
| `Oliver: Hi, Sam!`、`Samuel was born in 1981. The report does not say whether Sam and Samuel are the same person.` | Sam 与 Samuel 保持独立 |

四组 81 块新增用量共 718,777 token，通用短文本五组共 26,776 token，总新增用量 745,553 token，均使用关闭推理的同一模型。未重复使用历史基线进行付费建图或问答。

## 复现

```powershell
python -m bench.locomo.extraction_probe bench/locomo/outputs/native-extraction-alias-definition --baseline bench/locomo/outputs/native-official-pilot-speaker --profiles alias-definition --known-alias Melanie=Mel,Mell --workers 12 --cap-per-profile 2000000
```

完整结果分别保存在本地忽略目录 `native-extraction-entity-ownership`、`native-extraction-alias-evidence`、`native-extraction-alias-links`、`native-extraction-alias-definition`。通用语料的缓存和运行脚本位于 `native-extraction-alias-evidence/generic-cases` 及其父目录。每组为单次模型采样；后续需在未参与调优的真实语料上验证最终图准确率及问答指标。

## 对话格式声明复验

逐条核对简短定义组的 8 个错误分块，11 次 `Mel` 的原始发言完整保留，其中 9 次有前置逗号。为检验模型是否误解冒号的用途，在简短定义组的完全相同的输入与系统提示基础上，仅增加对话格式声明：

> 当前语料是对话记录。每条记录的格式为 [时间] Speaker 编号 (姓名): 发言内容。冒号左侧标记实际说话者，右侧是这个人说的话。每个 Speaker 行是一轮独立发言。

| 指标 | 简短定义 | 加对话格式声明 |
| --- | ---: | ---: |
| 完成分块 | 81 | 81 |
| 实体 | 466 | 433 |
| 事实 | 612 | 586 |
| 事件 | 53 | 56 |
| 拒绝抽取项 | 18 | 11 |
| 参与者别名 | 107 | 84 |
| 已知正确参与者别名 | 96 | 62 |
| 已知跨参与者别名冲突 | 8 | 19 |
| 冲突占参与者别名比例 | 7.48% | 22.62% |
| 抽取请求 | 102 | 104 |
| token 合计 | 137,147 | 144,282 |

原有 8 个冲突分块中，4 个本次不再出现冲突，4 个仍存在冲突，另产生 15 个新的冲突分块。单次采样未显示对话声明带来的别名质量改善。最短的单轮发言分块仍将同一昵称错误赋予两位参与者。此次声明仅用于已知对话格式的评测请求，产品默认提示继续使用简短别名定义。

```powershell
python -m bench.locomo.extraction_probe bench/locomo/outputs/native-extraction-dialogue-format --baseline bench/locomo/outputs/native-official-pilot-speaker --profiles dialogue-format --known-alias Melanie=Mel,Mell --workers 12 --cap-per-profile 2000000
```
