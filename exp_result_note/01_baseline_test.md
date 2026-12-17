# 实验 01：无记忆 baseline · django test 集

| 项目 | 取值 |
|---|---|
| run_id | `baseline_test_r1` |
| 数据 | SWE-bench Verified · django 清洗后 test 集，43 题（2022-05 ~ 2023-07），见 `data_prep/splits/test_ids.txt` |
| 模型 | `deepseek-flash`，思考模式开启 |
| 配置 | `max_iterations=50`，单题超时 30 分钟，禁用 WebFetch / WebSearch，不提供 `hints_text` |
| 隔离 | 每题新进程 + 从 `base_commit` 导出的全新工作区（只有 1 个提交，看不到修复之后的历史） |
| 判分 | swebench 5.0.2 官方 harness，本地 Docker（amd64 镜像，Apple Silicon 上模拟运行） |
| 运行次数 | 1 次（波动范围未测） |

## 1. 判分结果

**解决率：34 / 43 = 79.1%**（判分阶段无基础设施错误、无空补丁）

| 难度（数据集自带标注） | 解决 / 总数 |
|---|---|
| <15 分钟 | 16 / 16 |
| 15 分钟 - 1 小时 | 17 / 23 |
| 1 - 4 小时 | 1 / 4 |
| **合计** | **34 / 43** |

### 未解决的 9 题

| 题号（django__django-） | 难度 | FAIL_TO_PASS 通过 | PASS_TO_PASS 通过 | 轮数 | 失败类型 |
|---|---|---|---|---|---|
| 15732 | 15 分钟-1 小时 | 0/1 | 125/125 | 17 | 没修好 |
| 16256 | 15 分钟-1 小时 | 6/9 | 53/53 | 9 | 修了一部分 |
| 16263 | 1-4 小时 | 2/3 | 99/100 | 50 | 修了一部分，还改坏 1 个 |
| 16454 | 15 分钟-1 小时 | 1/1 | 44/45 | 5 | 修好了，但改坏 1 个 |
| 16502 | 15 分钟-1 小时 | 0/1 | 4/4 | 11 | 没修好 |
| 16560 | 1-4 小时 | 8/8 | 65/66 | 8 | 修好了，但改坏 1 个 |
| 16631 | 1-4 小时 | 0/1 | 12/12 | 7 | 没修好 |
| 16667 | 15 分钟-1 小时 | 1/2 | 24/24 | 4 | 修了一部分 |
| 16950 | 15 分钟-1 小时 | 1/1 | 2/3 | 22 | 修好了，但改坏 1 个 |

可以看到两类失败：**没修好或只修了一部分**（6 题），以及**修好了但改坏了原有功能**（3 题）。后一类在本地跑测试就能发现，但本地没有 django 的依赖环境，Agent 跑不了测试。

## 2. 判分是怎么算的

每道题在官方 Docker 镜像里独立判分，镜像里已经装好了该题对应 django 版本的全部依赖。

1. 用该题的镜像启动一个容器，里面是 `base_commit` 时刻的 django 代码（修复前）。
2. 把 Agent 生成的补丁（`preds.jsonl` 里的 `model_patch`）打进代码。依次尝试 `git apply`、`git apply --3way`、`patch --fuzz=5`，都失败就判为未解决。
3. 打入官方的测试补丁 `test_patch`。它新增了专门检验这个 issue 的测试，Agent 全程看不到。
4. 运行两组测试：
   - **FAIL_TO_PASS**：修复前失败、正确修复后应该通过的测试，检验 issue 有没有被修好。
   - **PASS_TO_PASS**：修复前就通过、修复后也必须继续通过的测试，检验有没有改坏原有功能。
5. 判定规则（`swebench/harness/grading.py` 的 `get_resolution_status`）：

| FAIL_TO_PASS 通过比例 | PASS_TO_PASS 通过比例 | 状态 |
|---|---|---|
| 100% | 100% | **resolved（计为解决）** |
| 介于 0 和 100% 之间 | 100% | partial（不算解决） |
| 其他 | | 未解决 |

**解决率 = resolved 题数 / 总题数**。只有两组测试全部通过才算解决，修好一部分不算分。

上面 FAIL_TO_PASS / PASS_TO_PASS 的通过数，取自每题的判分报告：
`benchmark/eval/logs/run_evaluation/baseline_test_r1/coding-agent-baseline/<题号>/report.json`。
同一个目录下还有 `eval.sh`（容器里实际执行的判分脚本）和 `test_output.txt`（测试的完整输出）。

## 3. 过程指标

| | 平均轮数 | 平均工具调用 | 平均输入 token | 平均耗时 |
|---|---|---|---|---|
| 全部 43 题 | 12.1 | 18.1 | 507k | 82 秒 |
| 已解决 34 题 | 11.4 | 16.6 | 451k | 75 秒 |
| 未解决 9 题 | 14.8 | 24.0 | 716k | 108 秒 |

- **平均值被少数长任务拉高，中位数更能代表一般情况**：中位数为 7 轮、9 次工具调用、11.8 万输入 token、26 秒。最长的一题用了 87 次工具调用、414.6 万输入 token、409 秒。
- 平均输出 token 约 8.4k（含思考过程）。
- 跑到 50 轮的有 2 题：`15957` 跑满上限被强制停止（最终判分为解决）；`16263` 在第 50 轮恰好结束（未解决）。另外 `15973` 用了 43 轮。
- 前缀缓存命中率 92.7%。
- 43 题总费用：闲时约 **0.51 美元**，高峰时段约 1.03 美元。

## 4. 过程指标是怎么得到的

全部由 `benchmark/agent_worker.py` 在答题过程中记录，每题写入 `benchmark/runs/baseline_test_r1/instances/<题号>/stats.json`，汇总在 `benchmark/runs/baseline_test_r1/stats.jsonl`。

| 指标 | 来源 |
|---|---|
| 轮数 `iterations` | 统计 `agent.run()` 产出的 `iteration_start` 事件，取最后一个的轮次编号 |
| 工具调用 `tool_calls` | 统计 `tool_call` 事件的个数 |
| 结束方式 `finish` | 收到 `done` 事件为 done（模型主动结束），收到 `max_iterations_reached` 为 max_iterations |
| 耗时 `seconds` | worker 里开始调用 `agent.run()` 到结束的时间（不含准备工作区和导出补丁） |
| token 用量 | 见下文 |
| 费用 | 用 token 数乘以 DeepSeek 官方价格估算，不是账单金额 |

**token 用量的来源**：DeepSeek 在流式返回中默认不带用量统计。`agent_worker.py` 给每次请求加上 `stream_options={"include_usage": true}`，API 就会在流的最后一块附带本次请求的 `usage`：

```json
{"prompt_tokens": 14184, "completion_tokens": 312,
 "prompt_cache_hit_tokens": 13056, "prompt_cache_miss_tokens": 1128}
```

worker 把每轮的 `usage` 记下来，任务结束后求和，得到 `prompt_tokens`、`completion_tokens`、`cache_hit_tokens`、`cache_miss_tokens`。缓存命中率 = 命中 / (命中 + 未命中)。

**费用估算公式**（`deepseek-flash`，每百万 token，美元）：

```
闲时 = 缓存命中 × 0.003 + 缓存未命中 × 0.15 + 输出 × 0.6
高峰 = 缓存命中 × 0.006 + 缓存未命中 × 0.3  + 输出 × 1.2
```

## 5. 运行中的问题

- 第一次运行时，43 题中有 40 题报 `Connection error`。原因：启动命令设置了代理变量 `HTTPS_PROXY`（给 git clone 用），答题子进程继承了它，openai SDK 读取后让 DeepSeek 请求也走了代理，代理中途不稳定。
- 修复：答题子进程不再继承代理变量；API 重试次数从 2 次提高到 6 次；基础设施故障不计入结果，记到 `infra_failures.jsonl`，重跑同一 run_id 时自动补做。
- 删掉 40 条失败记录后重跑（原始文件备份在 `runs/baseline_test_r1/backup/`）。重跑中 `16819` 又遇到 1 次连接错误，补做后正常。最终 43 题都是正常答题的结果。

## 6. 结论与局限

- baseline 已经达到 79.1%，留给记忆的提升空间只有 9 题。<15 分钟的题已经全部解决。
- 这些是 2022～2023 年的公开 issue，模型训练时可能见过它们的修复，绝对分数可能偏高。这一点对 baseline 和记忆组影响相同。
- 只跑了 1 次。每多解决或少解决一题，解决率就变化 2.3 个百分点，需要重复运行才能知道随机波动有多大。
- 后续对比时，除了解决率，还要比较轮数、工具调用次数和 token 用量，并单独统计 15 分钟以上的 27 道题（baseline 解决了 18 道）。

## 7. 复现

```bash
# 1. 清洗与切分（code-agent 环境）
HTTPS_PROXY=http://127.0.0.1:3213 python data_prep/clean_django.py
# 2. 生成补丁（code-agent 环境）
HTTPS_PROXY=http://127.0.0.1:3213 python benchmark/run_baseline.py --split test --run-id baseline_test_r1
# 3. 判分（swebench-eval 环境）
HTTPS_PROXY=http://127.0.0.1:3213 python benchmark/evaluate.py --run-id baseline_test_r1
```
