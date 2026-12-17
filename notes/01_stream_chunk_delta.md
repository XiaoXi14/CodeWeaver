# 流式返回：stream、chunk、choices、delta

> 对应代码：`agent.py` 的 `_run_iteration()` 中 `for chunk in stream:` 那一段。
> 文中数据都是用 DeepSeek（`deepseek-flash`）真实请求打印出来的，演示脚本见同目录的 `stream_demo.py`。

## 一、打个比方

请模型回答问题，有两种拿结果的方式：

- **非流式（`stream=False`）**：像寄快递。模型在服务器上把整段回答写完，再一次性发给你。写完之前你什么也看不到。
- **流式（`stream=True`）**：像微信里看对方打字。模型每生成几个字就马上发过来，你一边收一边显示。

本项目用的是流式，所以屏幕上能看到字一个个蹦出来。

| 词 | 意思 | 打比方 |
|---|---|---|
| **stream** | 整个回复的数据流 | 整段对话的消息流 |
| **chunk** | 流里的一块数据 | 对方发来的一小条消息 |
| **choices** | 一块里装的候选回答列表 | 永远只有 1 个，取 `[0]` |
| **delta** | 这一块里**新增**的内容 | 这一小条消息里的那几个字 |

## 二、真实数据

### 例 1：普通回答

问题："用一句话介绍杭州，不超过 15 个字"（关闭思考模式）。返回了 13 块：

```
chunk 0: (空)
chunk 1: content='人间'
chunk 2: content='天堂'
chunk 3: content='，'
chunk 4: content='西湖'
chunk 5: content='龙'
chunk 6: content='井'
chunk 7: content='，'
chunk 8: content='千年'
chunk 9: content='古'
chunk 10: content='都'
chunk 11: content='。'
chunk 12: finish_reason='stop'      ← 结束标记：说完了
```

把所有 `content` 按顺序拼起来，才是完整回答："人间天堂，西湖龙井，千年古都。"

### 一块 chunk 的完整结构

```json
{
  "id": "2c05be33-...",
  "model": "deepseek-flash",
  "object": "chat.completion.chunk",
  "choices": [
    {
      "index": 0,
      "delta": {
        "content": "你好"
      }
    }
  ]
}
```

取出"你好"的路径：**chunk → choices 列表第 0 个 → delta → content**

```python
chunk.choices[0].delta.content          # Python
```
```java
chunk.getChoices().get(0).getDelta().getContent()   // Java 等价写法
```

**为什么 choices 是列表？** API 支持参数 `n=3`，一次生成 3 个候选回答，`choices` 里就有 3 个元素。我们不这么用，所以只取 `[0]`。

### 例 2：工具调用

给模型一个 `Read` 工具，说"读取 hello_world.py"（关闭思考模式）：

```
chunk 1:  tool_calls[index=0, id='call_00_1zs5...', name='Read', arguments='']
chunk 2:  tool_calls[index=0, id=None, name=None, arguments='{"']
chunk 3:  tool_calls[index=0, id=None, name=None, arguments='file']
chunk 4:  tool_calls[index=0, id=None, name=None, arguments='_path']
chunk 5:  tool_calls[index=0, id=None, name=None, arguments='"']
chunk 6:  tool_calls[index=0, id=None, name=None, arguments=': "']
chunk 7:  tool_calls[index=0, id=None, name=None, arguments='hello']
chunk 8:  tool_calls[index=0, id=None, name=None, arguments='_w']
chunk 9:  tool_calls[index=0, id=None, name=None, arguments='orld']
chunk 10: tool_calls[index=0, id=None, name=None, arguments='.py']
chunk 11: tool_calls[index=0, id=None, name=None, arguments='"']
chunk 12: tool_calls[index=0, id=None, name=None, arguments='}']
chunk 13: finish_reason='tool_calls'   ← 结束标记：我要调用工具
```

要点：
- `id` 和工具名只在**第 1 块**出现，之后都是 `None`（相当于 Java 的 `null`）。
- 参数被拆成 11 段，单独一段不是合法 JSON，**全部拼起来**才是 `{"file_path": "hello_world.py"}`。
- `index` 表示"第几个工具调用"。模型同时调用两个工具时，`index=0` 和 `index=1` 的块会交替到达，所以要按 index 分别拼。

### 例 3：思考模式

问题："1+1 等于几？只回答数字"（开启思考模式）：

```
chunk 1:  reasoning_content='我们需要'
chunk 2:  reasoning_content='回答'
...
chunk 19: reasoning_content='2'
chunk 20: reasoning_content='。'
chunk 21: content='2'                ← 想完了，才开始正式回答
chunk 22: finish_reason='stop'
```

模型先吐出思考过程（`reasoning_content`），再给出正式回答（`content`）。

### 小结：delta 里可能装的三样东西

| 字段 | 装的是什么 | 出现在 |
|---|---|---|
| `reasoning_content` | 思考过程的碎片（DeepSeek 扩展字段） | 例 3 |
| `content` | 正式回答的碎片 | 例 1、例 3 |
| `tool_calls` | 工具调用的碎片 | 例 2 |

每块通常只有其中一样有值，其余是 `None`。

`finish_reason` 只出现在最后一块：`stop` 表示说完了，`tool_calls` 表示要调用工具。

## 三、对照代码

### 看代码需要的 Python 基础

| Python | 含义 | Java 对应 |
|---|---|---|
| `x = ""` | 定义变量，不写类型 | `String x = "";` |
| `for chunk in stream:` | 逐个取出元素 | `for (Chunk chunk : stream)` |
| `if not x:` | x 为空 / None / 0 / False 时成立 | `if (x == null \|\| x.isEmpty())` |
| `x += "abc"` | 字符串拼接 | `x += "abc";` |
| `A if 条件 else B` | 三元表达式 | `条件 ? A : B` |
| `x or ""` | x 有值用 x，否则用 `""` | `x != null ? x : ""` |
| `{}` / `d[key]` | 字典 / 取值 | `Map` / `map.get(key)` |
| `getattr(obj, "f", None)` | 有属性 f 就取，没有返回 None | 反射取字段并兜底 |
| 缩进 | 表示代码块 | `{ }` |

### 带注释的代码

```python
# 发请求。stream=True，返回的不是完整回答，而是可逐块读取的流
stream = self.client.chat.completions.create(**params)

current_text = ""          # 拼"正式回答"
current_reasoning = ""     # 拼"思考过程"
tool_calls_data = {}       # 拼"工具调用"，key 是 index

for chunk in stream:       # 例 1 里会循环 13 次
    # 取 chunk → choices[0] → delta；choices 为空时设成 None，防止 [0] 报错
    delta = chunk.choices[0].delta if chunk.choices else None
    if not delta:          # 空块直接跳过
        continue

    # —— 情况 1：思考过程（例 3）——
    # reasoning_content 是 DeepSeek 扩展字段，可能不存在，所以用 getattr 兜底
    reasoning = getattr(delta, "reasoning_content", None)
    if reasoning:
        current_reasoning += reasoning                          # '我们需要' + '回答' + ...
        yield {"type": "reasoning_delta", "delta": reasoning}   # 实时交给屏幕显示

    # —— 情况 2：正式回答（例 1）——
    if delta.content:
        current_text += delta.content                           # '人间' + '天堂' + ...
        yield {"type": "text_delta", "delta": delta.content, "accumulated": current_text}

    # —— 情况 3：工具调用（例 2）——
    if delta.tool_calls:
        for tool_call in delta.tool_calls:
            idx = tool_call.index                   # 例 2 里一直是 0
            if idx not in tool_calls_data:          # 第一次见到这个调用（chunk 1）
                tool_calls_data[idx] = {
                    "id": tool_call.id or "",       # 记下 'call_00_1zs5...'
                    "name": "",
                    "arguments": "",
                }
            if tool_call.function.name:             # 只有 chunk 1 有 name
                tool_calls_data[idx]["name"] = tool_call.function.name
            if tool_call.function.arguments:        # chunk 2～12 每块一小截
                tool_calls_data[idx]["arguments"] += tool_call.function.arguments
```

例 2 循环结束后：

```python
tool_calls_data == {
    0: {
        "id": "call_00_1zs5ZatFI6VUQdpY2rn43431",
        "name": "Read",
        "arguments": '{"file_path": "hello_world.py"}',   # 11 段拼成的完整 JSON
    }
}
```

此时才能 `json.loads` 解析参数，交给 `ReadTool` 执行。

## 四、一句话总结

**流式返回 = 模型把回答切成很多小块陆续发来。代码逐块取出 `chunk.choices[0].delta`，判断它装的是思考、正文还是工具调用，分别拼到对应变量里，同时实时显示在屏幕上。**

## 五、自己动手

```bash
conda activate code-agent
cd ~/workForFun/coding-agent
python notes/stream_demo.py
```

可以改脚本里的问题，或者把 `thinking` 改成 `enabled`/`disabled`，观察 chunk 的变化。
