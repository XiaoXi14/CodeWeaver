"""
编码经验记忆模块。

记忆格式（一条）：
    {"problem": "...", "solution": "...", "context": ["...", "..."]}

两个层次：
    Retrieval Text  = problem + context            → 生成 embedding，做语义检索
    Memory Payload  = problem + solution + context → 命中后完整返回给 Agent

    extract.py       任务结束后，用 LLM 把轨迹归结成记忆；检索时把 issue 改写成同格式的查询
    store.py         FAISS 向量库：构建、保存、加载、检索（余弦相似度阈值 tau + Top-K）
    build_memory.py  命令行：从 train 集已解决题目的轨迹批量构建记忆库
"""
