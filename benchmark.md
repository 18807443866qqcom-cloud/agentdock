# 多代理分工与用量实测

2026 年 12 月 15 日，Windows 本机，时间以日本时间记录。此次采用自研 Python 调度器，借鉴 [AG2 Workflow](https://docs.ag2.ai/docs/user-guide/network/workflow/) 的条件转移和上限控制。没有与安装 AG2 的环境做对跑。

## 三路同时执行

22:28:12.375 开始，22:28:51.482 完成。三路首次输出全部通过，没有重试。下表的输入含缓存读取，输出含已报告的推理量。

| 实际任务 | 执行者 | CLI 秒 | 输入 | 其中缓存 | 输出 | 总 Token |
|---|---|---:|---:|---:|---:|---:|
| 6 档预算的最优装备 | [Codex xhigh](runs/demo/logs/best-1/receipt.json) | 39.066 | 13,258 | 9,600 | 467 | 13,725 |
| 9 件装备配置 | [DSH 精简](runs/demo/logs/items-1/receipt.json) | 4.942 | 2,235 | 0 | 421 | 2,656 |
| 6 个稀有度边界 | [CodeBuddy Auto](runs/demo/logs/boundary-1/receipt.json) | 17.308 | 7,072 | 0 | 505 | 7,577 |
| 合计 | | 61.316 | 22,565 | 9,600 | 1,393 | **23,958** |

三条 CLI 执行时间重叠。整轮含启动、验收、打包用时 **39.107 秒**。61.316 秒是各进程时间之和，未单独跑串行基线。Codex 会话确认 xhigh，467 个输出中 360 个为推理 Token。CodeBuddy 返回 Auto 结果，具体底层模型未知。任务不同，表中数字不可用于给模型性价比排名。

本地程序枚举每个槽位的装备或空位，独立计算分数、成本和并列次序，再使用 DSH 实际生成的数据重算，并验证 CodeBuddy 的边界期望值。打开 [验收结果](runs/demo/outputs/accept.json)、[全部搭配](runs/demo/outputs/best.json) 或 [完整状态](runs/demo/tasks.json)。

## 同题对照

题目见 [contracts.py](contracts.py) 的 CASES 和 BATCH。为并发选单算法生成五组 JSON 用例。三组结果分别通过组合枚举和选单函数的双重校验。

| 同一测试题 | 秒 | 输入 | 其中缓存 | 输出 | 总 Token |
|---|---:|---:|---:|---:|---:|
| [DSH 默认](runs/live/logs/cases-2/receipt.json) | 10.130 | 12,051 | 6,144 | 1,769 | 13,820 |
| [DSH 精简](runs/lean/logs/cases-1/receipt.json) | 12.084 | 2,306 | 0 | 1,834 | 4,140 |
| [CodeBuddy Auto](runs/buddy/logs/cases-3/receipt.json) | 24.751 | 7,134 | 0 | 2,611 | 9,745 |

同一 DSH 配置模型、同一提示词，精简版通过 [lean.yml](lean.yml) 禁用本题不需要的工具。输入减少 80.9%，总 Token 减少 **70.0%**，耗时增加 1.954 秒。各版本仅测一次，缓存和负载条件不同，不能推断长期速度或账单降幅。两个 DSH 结果对同代理并列的样例都用了并发上限 1，CodeBuddy 用了上限 2，后者能更直接暴露同一代理被重复派单的错误。因此另外补了随机对照测试。

## 开发阶段和总账

- Codex 生成 [选单算法](batch.py)，46.642 秒，14,069 Token，含缓存读取 9,600 和推理 665。[回执](runs/live/logs/batch-1/receipt.json)
- DSH 生成 [统计模块](metrics.py)，9.175 秒，13,568 Token，含缓存读取 6,144。[回执](runs/live/logs/usage-1/receipt.json)
- 首次 CodeBuddy 返回 401，开发时单独转给 DSH。重新登录后一轮没有解析到结果，另一次确认该账号不能手动指定 hy3。改用 Auto 后成功。前面三个未成功的调用用时 4.267、8.942、5.736 秒，均未得到完整用量。未把它们记成零消耗。真实演示中没有触发转派，自动转派逻辑另有离线注入测试。
- 以上成功请求对应开发与对照 55,342 Token、正式三路演示 23,958 Token，合计 **79,300 个已报告 Token**。不含当前对话、未报告用量或此前其他实验。各供应商计数及缓存计费口径有差异。
- 离线回归共 10 组，含 500 次固定种子的随机组合对照、12 任务上界、三方用量解析、缺失用量、循环依赖、熔断转派、预算阻塞、交付完整性及断点续跑。执行 `python -m unittest -v test_lab` 可复核。

