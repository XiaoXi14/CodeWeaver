# Coding Agent + 编码经验记忆

一个不依赖 LangChain 等 Agent 框架的终端编码 Agent，接入 DeepSeek（OpenAI 兼容接口，支持思考模式）。
在此基础上实现了**编码经验记忆**：任务结束后把"问题-方案-上下文"归结成记忆写入向量库，
新任务开始前检索相似经验注入上下文。在 SWE-bench Verified 的 django 子集上做了对照实验。

> Agent 主循环与工具体系基于 ai-agent-book 第 5 章的配套实验（coding-agent）改造；
> 模型接入层（DeepSeek）、经验记忆模块和整套评测流程为本项目新增。

## 实验结果

数据：SWE-bench Verified 中 django 的 231 题，清洗后 213 题，按 issue 时间 7:1:2 切分
（train 149 / val 21 / test 43）。train 用于构建记忆库，val 用于选 (tau, k)，test 只做最终评测。
模型 `deepseek-flash`（思考模式开），最多 50 轮，禁用联网工具。判分使用 swebench 官方 harness。

**test 集（43 题）**

| | 解决率 | 平均轮数 | 平均工具调用 | 平均输入 token | 费用（闲时） |
|---|---|---|---|---|---|
| 无记忆 baseline | 34/43（79.1%） | 12.1 | 18.1 | 507k | $0.51 |
| 记忆 tau=0.55, k=3（val 选出） | **37/43（86.0%）** | **9.9** | **13.6** | **293k** | **$0.38** |
| 记忆 tau=0.60, k=3（补充） | 35/43（81.4%） | 10.7 | 15.5 | 356k | $0.44 |

- 新做对的 3 题都注入了记忆；没有任何一题因为加入记忆而做错。
- 平均输入 token 下降主要来自少数长任务变短，中位数并未下降（118k → 138k）。
- **每组只运行 1 次**。val 上观察到同样输入的题目两次运行可能一对一错，差距需重复运行确认。

**val 集（21 题，dense 检索）**

| tau / k | 0.55/3 | 0.60/2 | 0.60/3 | 0.60/4 | 0.65/2 | 0.65/3 |
|---|---|---|---|---|---|---|
| 解决 | **19** | 17 | 18 | 18 | 17 | 15 |

详细记录见 `exp_result_note/`。

## 记忆模块

```
任务结束（仅判分通过的题） ──LLM 归结──▶ {"problem", "solution", "context": [...]}
                                              │
                         Retrieval Text = problem + context ──▶ all-MiniLM-L6-v2 ──▶ FAISS
新任务 issue ──LLM 改写成同格式查询──▶ 余弦相似度 Top-K，再过滤 < tau ──▶ Memory Payload 注入 prompt
```

- **两个层次**：Retrieval Text（problem + context）只用于检索；Memory Payload（problem + solution + context）完整交给 Agent。
- **查询改写**：issue 原文很长、记忆很短，直接比较不对称；先把 issue 改写成同样的 problem + context 格式再检索。改写只看 issue，结果缓存，保证不同参数组用同一个查询。
- **Top-K + 余弦阈值联合约束**：命中 0～K 条，相似度不够时宁可不注入。
- **注入位置**：放在第一条 user 消息末尾而不是 system prompt，跨题保持前缀缓存；相似度最高的一条放在最后、离 prompt 结尾最近。
- **防穿越**：按时间切分，并且只使用比当前题更早的题产生的记忆。
- **混合检索（hybrid，已实现）**：problem 向量召回 + context 标识符拆词后 BM25 重排。尚未在评测中对比。

## 工具体系

- 三层解耦：`tools.json`（JSON Schema 声明，模型可见）→ `tool_registry.py`（名称 → 类）→ `tools/base.py` 的 `BaseTool`（统一计数、计时、异常处理）及各工具子类。新增工具不改主循环。
- 主要工具：唯一字符串替换的 Edit（编辑后自动做语法检查并回传）、纯 Python Grep/Glob、持久化 Shell（单个长驻 bash 进程，以随机标记解析退出码和工作目录，跨调用保留目录与环境变量，支持后台任务）、TodoWrite 等。
- 每轮在请求末尾注入 system hint（时间、目录、工具调用计数、TODO），只写入请求副本、不进历史。

## 目录

```
agent.py              Agent 主循环（流式、工具调用、DeepSeek reasoning_content 回传）
main.py               命令行入口（交互模式 / -p 单任务）
config.py             provider / 模型 / API key 配置
system_state.py       运行状态与 system hint
tool_registry.py      工具名 → 工具类
tools.json            工具声明（JSON Schema）
tools/                各工具实现
system-prompt.md      system prompt 模板
memory/               经验记忆：extract.py（归结、改写）、store.py（FAISS）、lexical.py（BM25）、
                      build_memory.py（构建记忆库）、bank/（已构建的记忆库）
data_prep/            django 子集清洗与 7:1:2 切分，splits/ 是题目 ID 列表
benchmark/            run_baseline.py（生成补丁，可选 --memory-bank）、agent_worker.py（单题子进程）、
                      evaluate.py（本地 Docker 判分）、grid_search.py（val 网格）、runs/（运行结果）
exp_result_note/      实验记录
notes/                学习笔记
tests/                工具单元测试
examples/             演示脚本：quickstart.py、example_with_system_hints.py、example_complex_task.py
```

## 环境

需要 macOS/Linux、conda、Docker Desktop（仅判分）、DeepSeek API key。

```bash
# Agent 与记忆（Python 3.12）
conda create -n code-agent python=3.12 -y && conda activate code-agent
pip install -r requirements.txt
cp .env.example .env        # 填入 DEEPSEEK_API_KEY

# 判分（Python 3.11，单独环境）
conda create -n swebench-eval python=3.11 -y
conda run -n swebench-eval pip install -r requirements-eval.txt
```

## 使用

```bash
conda activate code-agent
python main.py --list-tools        # 离线查看工具
python main.py                     # 交互模式
python main.py -p "读取 config.py 并解释 resolve()"
pytest tests -q                    # 165 个工具测试
```

## 复现实验

国内访问 GitHub / HuggingFace / Docker Hub 可能需要代理，下面的 `HTTPS_PROXY` 按需添加。
Agent 子进程会自动去掉代理变量，直连 DeepSeek。

```bash
# 1. 清洗与切分（code-agent）
python data_prep/clean_django.py

# 2. 无记忆 baseline：train 用于构建记忆，test 用于对比（code-agent）
python benchmark/run_baseline.py --split train --run-id baseline_train_r1
python benchmark/run_baseline.py --split test  --run-id baseline_test_r1

# 3. 判分（swebench-eval；train 题多，分批判并删除用过的镜像）
conda run -n swebench-eval python benchmark/evaluate.py --run-id baseline_train_r1 --batch-size 20
conda run -n swebench-eval python benchmark/evaluate.py --run-id baseline_test_r1

# 4. 用 train 中判分通过的题构建记忆库（code-agent）
python memory/build_memory.py --run-id baseline_train_r1

# 5. val 上选参数：先预演各组命中情况，再正式运行
python benchmark/grid_search.py --bank memory/bank/baseline_train_r1 --taus 0.55 0.60 0.65 --ks 2 3 --dry-run
python benchmark/grid_search.py --bank memory/bank/baseline_train_r1 --taus 0.55 0.60 0.65 --ks 2 3 --repeats 1 --no-baseline

# 6. test 上用选出的参数评测
python benchmark/run_baseline.py --split test --run-id memory_test_dense_t0.55_k3_r1 \
    --model-name coding-agent-memory --memory-bank memory/bank/baseline_train_r1 --tau 0.55 --k 3
conda run -n swebench-eval python benchmark/evaluate.py --run-id memory_test_dense_t0.55_k3_r1
```

隔离措施：每题一个新进程；工作区从 `base_commit` 导出后重新 `git init`，看不到修复之后的提交；
只给 `problem_statement`，不给 `hints_text`；禁用 WebFetch / WebSearch。

## 局限

- 每组只跑 1 次，未测量运行间波动；val 只有 21 题，参数选择噪声大。
- 题目是 2016～2023 年的公开 issue，模型可能在训练中见过修复，绝对分数可能偏高（对各组影响相同）。
- 本地没有 django 依赖环境，Agent 无法自己运行测试。
- WebFetch、WebSearch、Task（子 Agent）工具目前是占位实现。
