# 工具如何接入主循环、数据结构梳理、Python 语法

## 一、三个 `__init__` 的区别

| | 是什么 | 作用 |
|---|---|---|
| `tools/__init__.py`（文件） | 包的初始化文件 | 把 16 个工具类和 `BaseTool`、`ToolResult` 导入进来，别处可写 `from tools import BashTool`。`__all__` 是对外公开的名字清单 |
| `tests/__init__.py`（文件） | 包的初始化文件 | 只有一行说明，告诉 Python "tests 是一个包"，方便 pytest 导入 |
| `BaseTool.__init__`（方法） | 构造函数 | `BashTool(state)` 时自动调用，把 state 存成 `self.state`。子类没写自己的 `__init__`，都继承这一个 |

**文件 `__init__.py` 管"包"，方法 `__init__` 管"对象"。** 带 `__init__.py` 的文件夹就是 Python 包，类似 Java 的 package；`import tools` 时会先执行它。

## 二、工具和主循环的三个连接点

```
 agent.py                                     tools 一侧
 【连接点 1】初始化（第 56-63 行）
   self.system_state = SystemState()     ──── 所有工具共用的状态
   self.tool_registry = ToolRegistry()   ──── 工具名 → 工具类
   self.tools = self._load_tools()       ──── 读取 tools.json

 【连接点 2】告诉模型有哪些工具（每轮请求）
   _convert_tools_to_openai_format()           tools.json → OpenAI 格式
   params["tools"] = openai_tools

        模型返回：调用 "Read"，参数 '{"file_path": ...}'

 【连接点 3】执行工具（第 369-390 行）
   tool = self.tool_registry.get_tool(name, self.system_state)   → ReadTool(state)
   result = tool.execute(tool_input)                             → BaseTool.execute → ReadTool._execute_impl
   result_dict = result.to_dict()                                ← ToolResult
   {"role": "tool", "tool_call_id": ..., "content": json.dumps(result_dict)}   存进 self.messages
```

连接点 2 是"说明书"（只发声明），连接点 3 是"执行"。两者靠工具名字符串对应。主循环只认识 `get_tool`、`execute`、`to_dict` 三个统一入口。

### 实测：一次工具调用的每一步

```
① 模型的工具调用（拼好后）: {'id': 'call_00_abc', 'name': 'Read',
                             'arguments': '{"file_path": "hello_world.py", "limit": 2}'}   ← 参数是字符串
② 解析出的参数 dict:        {'file_path': 'hello_world.py', 'limit': 2}                     ← json.loads
③ 注册表返回的对象:         ReadTool | tool.name = Read                                     ← get_tool
④ ToolResult:               ToolResult(success=True, data={'file_path': ..., 'total_lines': 19,
                             'showing_lines': '1-2', 'content': ...}, error=None, metadata={...})
⑤ to_dict():                {'file_path': ..., 'content': ..., '_metadata': {'tool': 'Read', 'call_number': 1, ...}}
⑥ tool 消息:                role=tool, tool_call_id=call_00_abc, content='{"file_path": ...}'  ← json.dumps
⑦ state.tool_call_counts:   {'Read': 1}                                                     ← 下一轮 system hint 显示
```

## 三、工具相关的数据结构

Python 里大多数数据直接用 dict 传递；定义成类的只有 `ToolResult`、`SystemState`、`ShellSession`。

| # | 数据结构 | 定义在哪 | 字段 | 用途 |
|---|---|---|---|---|
| 1 | 工具声明 | `tools.json` 每一项（dict） | `name`、`description`、`input_schema` | 原始声明 |
| 2 | OpenAI 工具格式 | `_convert_tools_to_openai_format`（dict） | `{"type":"function","function":{name, description, parameters}}` | 发给模型 |
| 3 | 工具调用 | `tool_calls_data` 的值（dict） | `id`、`name`、`arguments`（字符串） | 从流式返回拼出来 |
| 4 | 工具参数 | `json.loads(arguments)`（dict） | 每个工具不同 | 传给 `execute(params)` |
| 5 | ToolResult | `tools/base.py` 第 11-26 行（dataclass） | `success`、`data`、`error`、`metadata` | 工具结果的统一格式 |
| 6 | tool 消息 | `agent.py` 第 386 行（dict） | `role="tool"`、`tool_call_id`、`content` | 存进历史 |
| 7 | SystemState | `system_state.py`（dataclass） | `current_directory`、`tool_call_counts`、`todos`、`shell_sessions`、`bash_output_offsets` | 所有工具共享的上下文，不是 DTO |

`ShellSession` 也是 dataclass，但它管着一个 bash 进程，是有状态的对象，存在 `SystemState.shell_sessions` 里。

### ToolResult 的两个细节

1. `to_dict()` 会丢掉 `success`，模型只能通过有没有 `error` 判断成败。
2. "失败"有两种表达：工具**抛异常** → `success=False`；工具**自己返回** `{"error": ...}`（如 Edit 找不到字符串）→ `success=True`，错误在 `data` 里。统计工具失败率时单看 `success` 会漏掉后者。

## 四、语法

### `execute` 和 `_execute_impl`：模板方法模式

```python
class BaseTool:
    def execute(self, params):              # 公共流程，子类不重写；外部只调用它
        计数 + 1
        try:
            data = self._execute_impl(params)
            return ToolResult(success=True, data=data, ...)
        except Exception as e:
            return ToolResult(success=False, ...)

class ReadTool(BaseTool):
    def _execute_impl(self, params):        # 子类只写业务逻辑
        ...
```

Java 类比：父类 `final execute()` 调用 `protected abstract doExecute()`。
方法名前的 `_` 是约定"内部方法"，Python 没有 `private`，不强制。

### `tool.name` 和 `tool.name()`

`@property` 把方法伪装成属性，调用时不加括号：

```
tool.name   → 'Read'
tool.name() → TypeError: 'str' object is not callable    # 相当于 "Read"()
```

### `pass`

空语句，什么也不做，用来占位。Python 用缩进表示代码块，代码块不能为空，相当于 Java 的 `{}`。

- 抽象方法里写 `pass`：方法永远不会被直接调用，子类必须实现。直接 `BaseTool(state)` 会报
  `TypeError: Can't instantiate abstract class BaseTool without an implementation for abstract methods '_execute_impl', 'name'`。
- `except ImportError: pass`：出了这个错就忽略，继续执行。

## 五、子工具阅读顺序

Read → Write → Edit / MultiEdit → LS / Glob → Grep → TodoWrite → Bash / BashOutput / KillBash
