# 工具体系逐行导读：三层结构、Edit、持久化 Shell

> 对应简历描述："工具体系按 JSON Schema 声明 / BaseTool 子类实现 / 名称注册表映射三层解耦……持久化 Shell……编辑后自动语法检查"。

| 简历里的说法 | 对应代码 |
|---|---|
| JSON Schema 声明 | `tools.json` |
| BaseTool 子类实现 | `tools/base.py` + `tools/*_tool.py` |
| 名称注册表映射 | `tool_registry.py` |
| 唯一性约束的字符串替换 + 编辑后语法检查 | `tools/edit_tool.py` |
| 持久化 Shell | `tools/bash_tool.py` + `tools/shell_session.py` |

## 一、三层结构

```
① tools.json        模型看到的："有个工具叫 Edit，参数是 file_path / old_string / new_string"
        ↓ 模型返回：调用 "Edit"，参数 {...}
② tool_registry.py  用字符串 "Edit" 查表，找到 Python 类 EditTool
        ↓
③ tools/base.py     BaseTool.execute()：统一计数、计时、捕获异常
        ↓
   tools/edit_tool.py  EditTool._execute_impl()：真正改文件
```

`agent.py` 没有写死任何工具名，只调用 `self.tool_registry.get_tool(tool_name, ...)`。新增工具只改上面三处，主循环不用动。

### BaseTool（`tools/base.py`）：所有工具的父类，模板方法模式

```python
11 @dataclass
12 class ToolResult:
14     success: bool                              # 成功还是失败
15     data: Dict[str, Any]                       # 工具返回的数据
16     error: Optional[str] = None                # 错误信息
17     metadata: Optional[Dict[str, Any]] = None  # 第几次调用、时间

19     def to_dict(self):                         # 合并成一个字典，agent.py 再 json.dumps 发给模型
```

```python
29 class BaseTool(ABC):                  # ABC = 抽象基类，相当于 Java abstract class
32     def __init__(self, system_state):
33         self.state = system_state      # 所有工具共用同一个 SystemState

35     @property
36     @abstractmethod
37     def name(self) -> str: pass        # 子类必须提供工具名

41     def execute(self, params):         # 公共流程，子类不重写
52         计数 +1                         # system hint 里"Bash 已调用 3 次"的数字来自这里
57         try:
59             data = self._execute_impl(params)   # 子类的业务逻辑
68             return ToolResult(success=True, ...)
70         except Exception as e:                  # 子类抛任何异常都包装成失败结果交给模型，程序不崩
84             return ToolResult(success=False, ...)

86     @abstractmethod
87     def _execute_impl(self, params): pass       # 子类必须实现
```

### 名称注册表（`tool_registry.py`）

```python
self._tools = {"Bash": BashTool, "Read": ReadTool, "Edit": EditTool, ...}   # 值是类本身

def get_tool(self, name, system_state):
    tool_class = self._tools.get(name)
    if tool_class is None:
        raise ValueError(f"Unknown tool: {name}")
    return tool_class(system_state)          # 每次调用新建一个工具对象
```

Java 类比：`Map<String, Class<? extends BaseTool>>` + 反射 `newInstance()`，或 Spring 按名称取 bean。

**模型看到的描述只来自 `tools.json`**，工具类的 docstring 不会发给模型。

## 二、Edit：唯一性约束 + 编辑后语法检查（`tools/edit_tool.py`）

```python
27  file_path = Path(params["file_path"]).expanduser().resolve()   # 展开 ~，转绝对路径
36  if old_string == "": 报错                 # 空串在每个字符之间都能匹配，直接拒绝
44  if old_string not in content: 报错 "String not found"
48  occurrences = content.count(old_string)
51  if not replace_all and occurrences > 1:   # 唯一性约束：出现多次就拒绝，让模型多带上下文
52      return {"error": "String appears N times ... provide more context to make it unique."}
57-62  replace_all ? 全部替换 : 只替换第 1 处
76  lint_result = self._check_lint_errors(file_path)   # 改完立刻检查
90  .py 文件：python3 -m py_compile             # 只查语法（括号没闭合等），不查逻辑
110 .js/.ts 文件：node --check
132-137 找不到 node / 超时 / 其他异常：静默跳过
```

为什么用"唯一字符串替换"而不是"按行号修改"：模型经常数错行号，前面的修改还会让后面的行号错位；要求唯一匹配，让模型把位置说清楚。

简历里写"语法检查"是准确的，不要写成 lint 或静态分析。

## 三、持久化 Shell

**要解决的问题**：每条命令开新进程，`cd` 和 `export` 在进程结束后就失效。持久化 Shell 只启动一个 bash 进程，所有命令写进它的 stdin，状态自然保留。

**随之而来的问题**：bash 不退出，怎么知道一条命令执行完了、退出码是多少？答案是"随机标记"。

### BashTool（`bash_tool.py`）

```python
37  shell_id = self.state.default_shell_id
38  if shell_id not in self.state.shell_sessions:      # 第一次调用 Bash 时创建会话
40      self.state.shell_sessions[shell_id] = ShellSession(...)
45  session = self.state.shell_sessions[shell_id]       # 之后一直复用
```
注册表每次都新建 BashTool 对象，但会话存在共享的 SystemState 里，所以始终是同一个 bash 进程。

```python
47  if run_in_background: session.start_background(...)
61  output, exit_code = session.execute(command, timeout)
64  self.state.current_directory = session.current_directory
67  输出超过 30000 字符就截断                           # 防止撑爆上下文
```

### ShellSession.start()（第 74-97 行）

```python
78  self.process = subprocess.Popen(["bash"], stdin=PIPE, stdout=PIPE, stderr=STDOUT, ...)
91  self._output_queue = queue.Queue()
92  reader = threading.Thread(target=self._read_stdout, daemon=True)
```
单独开读取线程：`readline()` 会阻塞，命令无输出时（如 `sleep 999`）主线程会卡死。读取线程把输出放进队列，主线程带超时地取，相当于 Java 的 `BlockingQueue.poll(timeout)`。

### execute()：随机标记协议（第 256-311 行）

```python
271  nonce = uuid.uuid4().hex                 # 每条命令一个随机串
272  done_marker = f"__CMD_DONE_{nonce}__"
273  cwd_marker  = f"__CMD_CWD_{nonce}__"
```

`_build_command_script`（172-181 行）把命令包装成：

```bash
cd '/当前目录'
{
模型的原始命令
}
__agent_exit_code=$?
printf '%s%s\n' '__CMD_DONE_3f9a__' "$__agent_exit_code"   # 回执 1：退出码
printf '%s%s\n' '__CMD_CWD_3f9a__' "$PWD"                  # 回执 2：当前目录
```

```python
276  写入 stdin
282  while True:
284      超时 → self._restart()，返回 "Command timed out"
291      line = self._output_queue.get(timeout=remaining)
296      line is None → bash 意外退出
301      读到 cwd_marker → 命令执行完了，break
```

- **为什么标记要带随机串**：固定的 `__DONE__` 可能恰好出现在命令输出里，被误判为结束。
- **超时后为什么重启 bash**：超时的命令还在跑，结束时打印的回执会混进下一条命令的输出。重启时目录和环境变量保存在 `self.current_directory`、`self.env` 里，会带到新进程。

### _parse_protocol_output()（第 183-230 行）

用正则 `done_marker + (-?\d+)` 取出退出码，`cwd_marker` 后面的内容记为新目录，这两行从输出中剔除，其余才是命令真实输出。

### 实测

```
1. bash("cd /tmp && export DEMO=hello")  → exit_code 0, working_directory '/tmp'
2. bash("pwd; echo $DEMO; false")        → output '/tmp\nhello', exit_code 1
3. Edit(" = 1" → " = 2")，文件里有两处    → String appears 2 times in file ...
4. Edit("y = 1" → "y = (1")             → has_errors True, SyntaxError: '(' was never closed
5. 调用计数 {'Bash': 2, 'Edit': 2}
6. get_tool("Foo")                       → Unknown tool: Foo
```

### 后台任务（`start_background`，第 384-406 行）

```python
394  background_command = f"( {command} ) > {日志文件} 2>&1 & echo $!"
400  pid = int(output...[-1])     # $! 是刚放到后台的进程号
```
之后用 `BashOutput` 读日志（记住上次读到的位置，只返回新增内容），用 `KillBash` 结束进程。

## 四、关于简历

- 技术描述准确，但工具代码来自原书作者。建议如实写"基于开源教学项目"，或亲手改进一处变成自己的工作。
- 可改进点：超时重启 bash 时后台任务会被一起杀掉；`tools.json` 写了"编辑前必须先 Read"，代码里没有检查。

## 五、要不要引入 LangChain

- 不建议两套工具系统并存：两套消息格式、两套调用流程、两份状态要同步，而且 LangChain 是否正确回传 DeepSeek 的 `reasoning_content` 未验证。
- 合适做法：主循环用自己的，只把 LangChain 当工具库，用适配器包成 `BaseTool`：

```python
class LangChainToolAdapter(BaseTool):
    def __init__(self, system_state, lc_tool):
        super().__init__(system_state)
        self.lc_tool = lc_tool
    @property
    def name(self): return self.lc_tool.name
    def _execute_impl(self, params):
        return {"output": self.lc_tool.invoke(params)}
# 声明：lc_tool.name / description / args_schema.model_json_schema()
```

- 适合接入：WebSearch（现在是空壳，评测时仍要禁用）。
- 不建议接入：记忆模块。"余弦阈值 + Top-K" 是简历卖点，自己用 FAISS + sentence-transformers 实现。
