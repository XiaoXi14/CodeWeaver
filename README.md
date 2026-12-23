<div align="center">

# 🧵 CodeWeaver

**An Experience-Driven Autonomous Coding Agent**

*越做越熟练的编码 Agent：把解决过的问题织进记忆，下一次少走弯路*

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-4D6BFE)
![FAISS](https://img.shields.io/badge/Vector%20Search-FAISS-00ADD8)
![SWE-bench](https://img.shields.io/badge/Benchmark-SWE--bench%20Verified-orange)
![No Framework](https://img.shields.io/badge/Agent%20Framework-None-lightgrey)
![Tests](https://img.shields.io/badge/tests-165%20passed-brightgreen)

[📊 实验结果](#results) · [🧠 记忆模块](#memory) · [🛠️ 工具体系](#tools) · [🚀 快速开始](#quickstart) · [🔬 复现实验](#reproduce)

</div>

---

## ✨ 简介

一个**不依赖 LangChain 等 Agent 框架**的终端编码 Agent，接入 DeepSeek（OpenAI 兼容接口，支持思考模式）。

在此基础上实现了**编码经验记忆** 🧠：任务结束后把「问题 - 方案 - 上下文」归结成记忆写入向量库，新任务开始前检索相似经验注入上下文。在 **SWE-bench Verified 的 django 子集**上做了对照实验。

### 🎯 亮点

- 🔁 **从零实现的 Agent 循环**：流式输出、多轮 Function Calling、工具报错回传自我纠错
- 🤔 **适配 DeepSeek 思考模式**：持久化并回传 `reasoning_content`，避免多轮工具调用时的 400
- 🧠 **经验记忆**：LLM 归结 + 查询改写 + FAISS 检索，余弦阈值 τ 与 Top-K 联合约束
- 📈 **test 集解决率 79.1% → 86.0%**，平均输入 token **−42%**
- 🧪 **严格隔离的评测**：按时间切分防穿越、每题独立进程与工作区、官方 harness 判分

---

<a id="results"></a>

## 📊 实验结果

> 📦 **数据**：SWE-bench Verified 中 django 的 231 题，清洗后 213 题，按 issue 时间 **7 : 1 : 2** 切分（train 149 / val 21 / test 43）
>
> 🗂️ train 构建记忆库 · 🎛️ val 选 (τ, k) · 🏁 test 只做最终评测
>
> ⚙️ 模型 `deepseek-flash`（思考模式开），最多 50 轮，禁用联网工具，swebench 官方 harness 判分

### 🏁 test 集（43 题）

| | ✅ 解决率 | 🔄 平均轮数 | 🔧 平均工具调用 | 📥 平均输入 token | 💰 费用（闲时） |
|---|:---:|:---:|:---:|:---:|:---:|
| 无记忆 baseline | 34/43（79.1%） | 12.1 | 18.1 | 507k | $0.51 |
| 🥇 **记忆 τ=0.55, k=3**（val 选出） | **37/43（86.0%）** | **9.9** | **13.6** | **293k** | **$0.38** |
| 记忆 τ=0.60, k=3（补充） | 35/43（81.4%） | 10.7 | 15.5 | 356k | $0.44 |

- ✅ 新做对的 3 题**都注入了记忆**；没有任何一题因为加入记忆而做错
- 📉 平均输入 token 下降主要来自少数长任务变短，中位数并未下降（118k → 138k）
- ⚠️ **每组只运行 1 次**。val 上观察到同样输入的题目两次运行可能一对一错，差距需重复运行确认

### 🎛️ val 集（21 题，dense 检索）

| τ / k | 0.55 / 3 | 0.60 / 2 | 0.60 / 3 | 0.60 / 4 | 0.65 / 2 | 0.65 / 3 |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| 解决 | 🥇 **19** | 17 | 18 | 18 | 17 | 15 |

📝 详细记录见 [`exp_result_note/`](exp_result_note/)

---

<a id="memory"></a>

## 🧠 记忆模块

```
 ✅ 任务结束（仅判分通过的题）
        │  LLM 归结
        ▼
 {"problem", "solution", "context": [...]}
        │  Retrieval Text = problem + context
        ▼
 all-MiniLM-L6-v2 ──▶ 🗄️ FAISS
                          ▲
 🆕 新任务 issue ──LLM 改写成同格式查询──┘
        │  余弦 Top-K，再过滤 < τ
        ▼
 💉 Memory Payload 注入 prompt
```

| | 设计 | 原因 |
|---|---|---|
| 📑 | **两个层次**：Retrieval Text（problem + context）只用于检索；Memory Payload（problem + solution + context）完整交给 Agent | 检索看"问题像不像"，使用时要"怎么解决" |
| ✍️ | **查询改写**：先把 issue 改写成同样的 problem + context 格式再检索，结果缓存 | issue 很长、记忆很短，直接比较不对称；缓存保证不同参数组用同一个查询 |
| 🎚️ | **Top-K + 余弦阈值联合约束**：命中 0～K 条 | 相似度不够时宁可不注入 |
| 📍 | **注入位置**：第一条 user 消息末尾；相似度最高的一条放最后 | 不动 system prompt，跨题保持前缀缓存；离结尾越近越受关注 |
| ⏳ | **防穿越**：按时间切分，且只使用比当前题更早的记忆 | 避免用"未来"的修复解"过去"的题 |
| 🔀 | **混合检索（hybrid，已实现）**：problem 向量召回 + context 标识符拆词后 BM25 重排 | 尚未在评测中对比 |

---

<a id="tools"></a>

## 🛠️ 工具体系

- 🧩 **三层解耦**：`tools.json`（JSON Schema 声明，模型可见）→ `tool_registry.py`（名称 → 类）→ `tools/base.py` 的 `BaseTool`（统一计数、计时、异常处理）及各工具子类。新增工具不改主循环
- ✏️ **Edit**：唯一字符串替换，编辑后自动做语法检查并把错误回传模型
- 🔍 **Grep / Glob**：纯 Python 实现，不依赖 `rg`、`find`
- 🐚 **持久化 Shell**：单个长驻 bash 进程，以随机标记解析退出码和工作目录，跨调用保留目录与环境变量，支持后台任务
- 📋 **System Hint**：每轮在请求末尾注入时间、目录、工具调用计数、TODO，只写入请求副本、不进历史

---

## 📁 目录结构

```
📦 coding-agent
├── 🤖 agent.py            Agent 主循环（流式、工具调用、reasoning_content 回传）
├── 💻 main.py             命令行入口（交互模式 / -p 单任务）
├── ⚙️ config.py           provider / 模型 / API key 配置
├── 📋 system_state.py     运行状态与 system hint
├── 🗂️ tool_registry.py    工具名 → 工具类
├── 📜 tools.json          工具声明（JSON Schema）
├── 📝 system-prompt.md    system prompt 模板
├── 🛠️ tools/              各工具实现
├── 🧠 memory/             extract.py 归结与改写 · store.py FAISS · lexical.py BM25
│                          build_memory.py 构建记忆库 · bank/ 已构建的记忆库
├── 🧹 data_prep/          django 子集清洗与 7:1:2 切分，splits/ 为题目 ID 列表
├── 🧪 benchmark/          run_baseline.py 生成补丁 · agent_worker.py 单题子进程
│                          evaluate.py Docker 判分 · grid_search.py val 网格 · runs/ 运行结果
├── 📊 exp_result_note/    实验记录
├── 📚 notes/              学习笔记
├── ✅ tests/              工具单元测试
└── 🎬 examples/           quickstart.py · example_with_system_hints.py · example_complex_task.py
```

---

<a id="quickstart"></a>

## 🚀 快速开始

### 📋 前置条件

- 🖥️ macOS / Linux
- 🐍 conda
- 🐳 Docker Desktop（仅判分需要）
- 🔑 DeepSeek API key

### 📦 安装

```bash
# 🤖 Agent 与记忆（Python 3.12）
conda create -n code-agent python=3.12 -y && conda activate code-agent
pip install -r requirements.txt
cp .env.example .env        # 填入 DEEPSEEK_API_KEY

# 🧪 判分（Python 3.11，单独环境，避免依赖冲突）
conda create -n swebench-eval python=3.11 -y
conda run -n swebench-eval pip install -r requirements-eval.txt
```

### ▶️ 运行

```bash
conda activate code-agent
python main.py --list-tools        # 🔌 离线查看工具
python main.py                     # 💬 交互模式
python main.py -p "读取 config.py 并解释 resolve()"   # ⚡ 单任务
pytest tests -q                    # ✅ 165 个工具测试
```

---

<a id="reproduce"></a>

## 🔬 复现实验

> 🌐 国内访问 GitHub / HuggingFace / Docker Hub 可能需要代理，按需添加 `HTTPS_PROXY`。Agent 子进程会自动去掉代理变量，直连 DeepSeek。

```bash
# 1️⃣ 清洗与切分（code-agent）
python data_prep/clean_django.py

# 2️⃣ 无记忆 baseline：train 用于构建记忆，test 用于对比（code-agent）
python benchmark/run_baseline.py --split train --run-id baseline_train_r1
python benchmark/run_baseline.py --split test  --run-id baseline_test_r1

# 3️⃣ 判分（swebench-eval；train 题多，分批判并删除用过的镜像）
conda run -n swebench-eval python benchmark/evaluate.py --run-id baseline_train_r1 --batch-size 20
conda run -n swebench-eval python benchmark/evaluate.py --run-id baseline_test_r1

# 4️⃣ 用 train 中判分通过的题构建记忆库（code-agent）
python memory/build_memory.py --run-id baseline_train_r1

# 5️⃣ val 上选参数：先预演各组命中情况，再正式运行
python benchmark/grid_search.py --bank memory/bank/baseline_train_r1 --taus 0.55 0.60 0.65 --ks 2 3 --dry-run
python benchmark/grid_search.py --bank memory/bank/baseline_train_r1 --taus 0.55 0.60 0.65 --ks 2 3 --repeats 1 --no-baseline

# 6️⃣ test 上用选出的参数评测
python benchmark/run_baseline.py --split test --run-id memory_test_dense_t0.55_k3_r1 \
    --model-name coding-agent-memory --memory-bank memory/bank/baseline_train_r1 --tau 0.55 --k 3
conda run -n swebench-eval python benchmark/evaluate.py --run-id memory_test_dense_t0.55_k3_r1
```

### 🔒 隔离措施

- 🧵 每题一个新进程
- 📂 工作区从 `base_commit` 导出后重新 `git init`，看不到修复之后的提交
- 🙈 只给 `problem_statement`，不给 `hints_text`
- 🚫 禁用 WebFetch / WebSearch
