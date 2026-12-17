"""
Comprehensive Coding Agent - Modular implementation with pure Python tools
All tools implemented without command-line dependencies
"""

# ============================================================================
# 【阅读指南】
# 整个文件可以概括成一句话：
#   一个 for 循环，每轮把对话发给模型；模型要调用工具就执行工具，再把结果放回对话；
#   模型不再调用工具，循环就结束。
#
# 建议阅读顺序：
#   1. __init__            准备对话历史、工具声明、system prompt、API 客户端
#   2. run()               外层循环：反复问模型"下一步做什么"，直到模型说"做完了"
#   3. _run_iteration()    其中一轮：发请求 → 边收边拼回复 → 存历史 → 执行工具
#   4. _convert_*()        把内部数据转成 API 要求的格式
#
# 配套笔记：notes/01_stream_chunk_delta.md（stream / chunk / delta 的真实数据讲解）
# ============================================================================

import os
import json
from typing import List, Dict, Any, Optional, Iterator
from pathlib import Path
from datetime import datetime
import openai

# 读取 .env 文件里的配置（例如 DEEPSEEK_THINKING）。
# 注意：load_dotenv() 默认不覆盖已经存在的系统环境变量。
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from system_state import SystemState     # 运行状态：目录、工具调用次数、TODO，用来生成 system hint
from tool_registry import ToolRegistry   # 工具名字符串 → Python 工具类 的对照表


class CodingAgent:
    """Main coding agent with streaming support and modular tool system"""
    
    def __init__(self, api_key: str, model: str = "deepseek-flash", base_url: Optional[str] = None, provider: str = "deepseek"):
        """
        Initialize coding agent
        
        Args:
            api_key: API key for the provider
            model: Model identifier
            base_url: Optional base URL (DeepSeek / OpenRouter / other OpenAI-compatible services)
            provider: Provider name (deepseek, openai, openrouter)
        """
        self.model = model
        self.base_url = base_url
        self.provider = provider.lower()
        self.system_state = SystemState()
        self.tool_registry = ToolRegistry()
        # 完整的对话历史，也就是 Agent 的"记忆"。
        # 只增不减：用户消息、模型回复、工具结果都会追加进来（system hint 不会）。
        # 同一个 CodingAgent 对象多次调用 run()，历史会接着累积，所以支持多轮对话。
        self.messages: List[Dict[str, Any]] = []
        # 工具声明（tools.json），每轮请求都随消息发给模型，告诉它有哪些工具、怎么用
        self.tools = self._load_tools()
        self.system_prompt = self._load_system_prompt()
        
        # DeepSeek, OpenAI and OpenRouter all expose an OpenAI-compatible
        # Chat Completions API, so a single OpenAI SDK client covers them all.
        # 三家接口格式一样，区别只在 base_url：DeepSeek 是 https://api.deepseek.com
        if self.provider not in ["deepseek", "openai", "openrouter"]:
            raise ValueError(f"Unsupported provider: {provider}")
        if self.provider == "deepseek" and not base_url:
            base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
            self.base_url = base_url
        if base_url:
            self.client = openai.OpenAI(api_key=api_key, base_url=base_url)
        else:
            self.client = openai.OpenAI(api_key=api_key)
    
    def _load_tools(self) -> List[Dict[str, Any]]:
        """Load tool definitions from tools.json"""
        # 模型看不到 tools/*.py 的代码，它对工具的全部了解都来自这里的 name / description / input_schema
        tools_file = Path(__file__).parent / "tools.json"
        with open(tools_file, 'r') as f:
            data = json.load(f)
        return data["tools"]
    
    def _load_system_prompt(self) -> str:
        """Load system prompt from system-prompt.md"""
        prompt_file = Path(__file__).parent / "system-prompt.md"
        with open(prompt_file, 'r') as f:
            content = f.read()
        
        # Inject current environment information
        # 把模板里的占位符替换成真实值。只在创建 Agent 时执行一次，
        # 所以整个会话里 system prompt 保持不变，有利于命中前缀缓存（KV Cache）。
        content = content.replace("${Working directory}", self.system_state.current_directory)
        content = content.replace("${current_branch}", self._get_git_branch())
        content = content.replace("${main_branch}", self._get_main_branch())
        content = content.replace("${git status}", self._get_git_status())
        content = content.replace("${Last 5 Recent commits}", self._get_recent_commits())
        
        return content
    
    def _get_git_branch(self) -> str:
        """Get current git branch"""
        try:
            import subprocess
            return subprocess.getoutput("git branch --show-current") or "unknown"
        except Exception:
            return "unknown"
    
    def _get_main_branch(self) -> str:
        """Get main branch name"""
        try:
            import subprocess
            branches = subprocess.getoutput("git branch -a")
            if "main" in branches:
                return "main"
            elif "master" in branches:
                return "master"
            return "main"
        except Exception:
            return "main"
    
    def _get_git_status(self) -> str:
        """Get git status"""
        try:
            import subprocess
            return subprocess.getoutput("git status --short") or "No changes"
        except Exception:
            return "Not a git repository"
    
    def _get_recent_commits(self) -> str:
        """Get recent commits"""
        try:
            import subprocess
            return subprocess.getoutput("git log --oneline -5") or "No commits"
        except Exception:
            return "Not a git repository"
    
    # ------------------------------------------------------------------------
    # run()：外层循环
    #
    # 函数里出现 yield，它就是"生成器"：每产出一个事件就暂停，
    # 调用方（main.py 的 for event in agent.run(...)）处理完再回来要下一个。
    # 这样模型每吐出一个字、每调用一个工具，屏幕都能立刻显示，不用等整个任务跑完。
    # Java 类比：一个 Iterator，或者每发生一件事就调用一次 listener.onEvent(event)。
    #
    # 一次任务的流程（例如"运行 hello_world.py"）：
    #   第 1 轮：历史 + hint → 模型："调用 Read"  → 执行，结果存入历史 → 继续
    #   第 2 轮：历史 + hint → 模型："调用 Bash"  → 执行，结果存入历史 → 继续
    #   第 3 轮：历史 + hint → 模型："输出是 ..." → 没有调用工具 → done → 结束
    # ------------------------------------------------------------------------
    def run(self, user_message: str, max_iterations: int = 50) -> Iterator[Dict[str, Any]]:
        """
        Run agent with streaming output
        
        Args:
            user_message: User's input message
            max_iterations: Maximum number of agent iterations
            
        Yields:
            Streaming events with type and content
        """
        # Add user message with timestamp
        # 用户问题加上时间戳，追加到对话历史（不会清空之前的历史）
        # f"..." 是格式化字符串，{} 里的变量会被替换，相当于 Java 的 String.format
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.messages.append({
            "role": "user",
            "content": f"[{timestamp}] {user_message}"
        })
        
        # 第一次汇报：收到用户消息了
        yield {"type": "user_message", "content": user_message, "timestamp": timestamp}
        
        # 每一轮 = 问一次模型。最多 max_iterations 轮，防止模型陷入死循环、一直花钱。
        # range(50) 产生 0..49，相当于 Java 的 for (int i = 0; i < 50; i++)
        for iteration in range(max_iterations):
            # 汇报"第 N 轮开始"，main.py 收到后打印 [Iteration N]；+1 是为了从 1 开始数
            yield {"type": "iteration_start", "iteration": iteration + 1}
            
            # Prepare messages with system hint
            # 复制一份历史。hint 只加在副本上，self.messages 里永远没有 hint：
            #   - 每轮模型只看到一张最新的"状态小纸条"，过期的不会在历史里越积越多
            #   - hint 在请求最末尾，前面的历史保持不变，仍能命中前缀缓存
            # 这是浅拷贝：只复制列表本身。这里只往副本末尾追加，不改已有消息，所以够用。
            messages_with_hint = self.messages.copy()
            
            # Add system hint as a user message at the end
            # system hint = 每轮附上的当前状态：时间、工作目录、各工具调用次数
            # （同一工具 ≥3 次会提醒"换个方法"）、TODO 进度。见 system_state.py
            system_hint = self.system_state.get_system_hint()
            messages_with_hint.append({
                "role": "user",
                "content": f"<system_hint>\n{system_hint}\n</system_hint>"
            })
            
            try:
                should_break = False
                # _run_iteration 也是生成器，产出的每个事件原样转交给 main.py
                for event in self._run_iteration(messages_with_hint, iteration):
                    yield event
                    # done = 模型这一轮没有调用任何工具，直接给出了最终回答，任务完成
                    if event.get("type") == "done":
                        should_break = True
                
                if should_break:
                    break
                # 没有 done：说明模型调用了工具，结果已存入历史，进入下一轮让模型看结果

            except Exception as e:
                # 网络断开、API 返回 400 等错误：汇报 error 事件后停止，程序不崩溃
                yield {"type": "error", "error": str(e)}
                break
        
        else:
            # Reached max iterations
            # for...else 是 Python 特有语法：只有 for 正常跑完所有轮次、中途没有 break 时才执行。
            # 这里表示 50 轮用完模型还没完成，强制停止。
            yield {"type": "max_iterations_reached", "max_iterations": max_iterations}
    
    # ------------------------------------------------------------------------
    # _run_iteration()：其中一轮，分四步
    #   ① 准备请求 → ② 边收边拼模型的回复 → ③ 存进历史，判断是否结束 → ④ 执行工具，结果存进历史
    # ------------------------------------------------------------------------
    def _run_iteration(self, messages_with_hint: List[Dict[str, Any]], iteration: int) -> Iterator[Dict[str, Any]]:
        """Run one iteration against an OpenAI-compatible Chat Completions API"""
        # ===== ① 准备请求 =====
        # Convert messages to OpenAI format
        # 转成 API 格式，并在最前面插入 system prompt
        openai_messages = self._convert_to_openai_format(messages_with_hint)
        
        # Convert tools to OpenAI format
        # 16 个工具声明每轮都要重新发一遍，因为模型不记得上一轮看过什么
        openai_tools = self._convert_tools_to_openai_format()
        
        # Stream completion
        params = {
            "model": self.model,          # 用哪个模型，例如 deepseek-flash
            "messages": openai_messages,  # 完整对话
            "tools": openai_tools,        # 可用工具清单
            "stream": True,               # 流式返回：一小块一小块地来，不等全部生成完
        }
        if self.provider == "deepseek":
            # DeepSeek thinking mode toggle (enabled by default on the API side)
            # OpenAI SDK 不认识 thinking 参数，放进 extra_body 会被原样塞进请求体
            thinking = os.getenv("DEEPSEEK_THINKING", "enabled").lower()
            params["extra_body"] = {"thinking": {"type": thinking}}
        # 真正发请求的地方。**params 把字典展开成关键字参数：create(model=..., messages=..., ...)
        # 因为 stream=True，返回的不是完整结果，而是可以逐块读取的数据流
        stream = self.client.chat.completions.create(**params)
        
        # ===== ② 边收边拼模型的回复 =====
        # 流式返回的内容是碎片，准备几个"容器"一边收一边拼
        assistant_message = {"role": "assistant", "content": ""}
        tool_calls_data = {}       # 拼工具调用，key 是 index（第几个工具调用）
        current_text = ""          # 拼正式回答
        current_reasoning = ""     # 拼思考过程
        
        # 一块 chunk 的结构：{"choices": [{"index": 0, "delta": {"content": "你好"}}], ...}
        # 取内容的路径：chunk → choices[0] → delta → content
        #   choices 是候选回答列表（API 支持 n=3 生成多个），我们永远只有 1 个，取 [0]
        #   delta 是这一块里"新增"的内容，可能装三种东西：reasoning_content / content / tool_calls
        for chunk in stream:
            # A if 条件 else B 是三元表达式，相当于 Java 的 条件 ? A : B
            delta = chunk.choices[0].delta if chunk.choices else None
            if not delta:
                continue           # 空块（例如开头那块、或只带统计信息的最后一块）直接跳过
            
            # Handle reasoning content (DeepSeek thinking mode). It must be
            # passed back to the API in later requests that carry tools.
            # —— 情况 1：思考过程，例如 '我们需要' / '回答' / ... ——
            # reasoning_content 是 DeepSeek 扩展字段，标准 OpenAI 返回里没有，直接 delta.xxx 可能报错。
            # getattr(对象, "属性名", 默认值)：有就取，没有就返回 None
            reasoning = getattr(delta, "reasoning_content", None)
            if reasoning:
                current_reasoning += reasoning
                yield {
                    "type": "reasoning_delta",   # main.py 收到后显示成灰色字
                    "delta": reasoning,
                }
            
            # Handle text content
            # —— 情况 2：正式回答，例如 '人间' + '天堂' + '，' + ... ——
            if delta.content:
                current_text += delta.content
                yield {
                    "type": "text_delta",
                    "delta": delta.content,
                    "accumulated": current_text   # 到目前为止拼好的完整正文
                }
            
            # Handle tool calls
            # —— 情况 3：工具调用（最难懂的一段）——
            # 模型说"调用 Read，参数 {"file_path": "hello_world.py"}"，在流里是拆成碎片到达的：
            #   chunk 1:  index=0, id='call_00_...', name='Read', arguments=''
            #   chunk 2:  index=0, id=None, name=None, arguments='{"'
            #   chunk 3:  index=0, id=None, name=None, arguments='file'
            #   ...
            #   chunk 12: index=0, id=None, name=None, arguments='}'
            # id 和 name 只在第 1 块出现；参数要全部拼起来才是合法 JSON。
            # 模型一次调用多个工具时，index=0 和 index=1 的块会交替到达，所以按 index 分别拼。
            if delta.tool_calls:
                for tool_call in delta.tool_calls:
                    idx = tool_call.index
                    if idx not in tool_calls_data:
                        # 第一次见到这个调用：建空容器，记下 id（后面靠它把工具结果和调用配对）
                        tool_calls_data[idx] = {
                            "id": tool_call.id or "",   # x or "" ：x 是 None 就用空字符串
                            "name": "",
                            "arguments": ""
                        }
                    
                    if tool_call.function.name:
                        tool_calls_data[idx]["name"] = tool_call.function.name
                    if tool_call.function.arguments:
                        tool_calls_data[idx]["arguments"] += tool_call.function.arguments
        # 循环结束后 tool_calls_data 形如：
        #   {0: {"id": "call_00_...", "name": "Read", "arguments": '{"file_path": "hello_world.py"}'}}
        
        # ===== ③ 存进历史，判断是否结束 =====
        # Store assistant message
        assistant_message["content"] = current_text
        if current_reasoning:
            # DeepSeek 规定：请求带 tools 时，历史里的 reasoning_content 必须原样回传，否则 API 返回 400
            assistant_message["reasoning_content"] = current_reasoning
        if tool_calls_data:
            assistant_message["tool_calls"] = list(tool_calls_data.values())
        
        # 存进真正的历史（不是副本），下一轮模型能看到自己这一轮说过什么、要调用什么
        self.messages.append(assistant_message)
        
        # Check if we have tool calls
        # 模型这一轮没有调用工具 = 它认为任务完成了 → 产出 done，run() 收到后结束循环
        if not tool_calls_data:
            yield {"type": "done", "final_message": assistant_message}
            return
        
        # ===== ④ 执行工具，结果存进历史 =====
        # Execute tool calls
        tool_results = []
        for tool_call in tool_calls_data.values():
            tool_name = tool_call["name"]
            
            # 参数字符串解析成字典（相当于 Jackson 的 readValue）。
            # 模型偶尔会生成不合法的 JSON，解析失败就用空参数，工具会报"缺少参数"，模型下一轮自己修正
            try:
                tool_input = json.loads(tool_call["arguments"])
            except (json.JSONDecodeError, TypeError):
                tool_input = {}
            
            yield {
                "type": "tool_call",              # main.py 打印工具名和参数
                "tool": tool_name,
                "input": tool_input
            }
            
            yield {
                "type": "tool_execution_start",   # 目前没有地方接收，留给日志/评测用
                "tool": tool_name,
                "input": tool_input
            }
            
            # Execute tool
            # get_tool("Read", ...)：用字符串查注册表，创建 ReadTool 对象，并传入 system_state
            # （工具执行时会更新调用次数、TODO 等状态，下一轮的 system hint 就会反映出来）
            try:
                tool = self.tool_registry.get_tool(tool_name, self.system_state)
                result = tool.execute(tool_input)
                result_dict = result.to_dict()
            except Exception as e:
                # 出任何错都不让程序崩溃，而是把错误信息当成结果交给模型。
                # 模型看到 "Unknown tool: Xxx" 之类的报错，下一轮会换个做法 —— 这是 Agent 自我纠错的关键
                result_dict = {
                    "error": str(e),
                    "tool": tool_name
                }
            
            yield {
                "type": "tool_execution_complete",   # main.py 打印结果摘要
                "tool": tool_name,
                "result": result_dict
            }
            
            tool_results.append({
                "role": "tool",
                "tool_call_id": tool_call["id"],   # 必须和步骤 ② 记下的 id 一致，模型才知道这是哪次调用的结果
                # ensure_ascii=False：中文保持原样，不转成 \u4e2d 这种编码
                "content": json.dumps(result_dict, ensure_ascii=False)
            })
        
        # Add tool results to messages
        # extend 一次加多个元素（append 加一个）。
        # 注意：如果在工具执行期间按 Ctrl+C，上面的 assistant 消息已存入历史、这里的结果却没存，
        # 历史里会留下"有调用没结果"的消息，下一次请求很可能报 400，可用 /reset 恢复。
        self.messages.extend(tool_results)
        
        # 本轮结束，回到 run() 进入下一轮，模型会看到工具结果并决定下一步
        yield {"type": "iteration_end", "iteration": iteration + 1}
    
    def _convert_to_openai_format(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Build the request message list: system prompt + conversation history"""
        openai_messages = []
        
        # Add system message
        # system prompt 永远放在最前面且整个会话不变 —— 稳定的前缀是命中 KV Cache 的前提
        openai_messages.append({
            "role": "system",
            "content": self.system_prompt
        })
        
        for msg in messages:
            role = msg["role"]
            content = msg.get("content", "")   # dict.get(key, 默认值)：没有这个 key 就返回默认值
            
            if role == "user":
                openai_messages.append({"role": "user", "content": content})
            
            elif role == "assistant":
                msg_dict = {"role": "assistant", "content": content}
                if msg.get("reasoning_content"):
                    # 回传思考过程（DeepSeek 思考模式 + tools 时必需）
                    msg_dict["reasoning_content"] = msg["reasoning_content"]
                if "tool_calls" in msg and msg["tool_calls"]:
                    # 内部存的是 {"id", "name", "arguments"}，API 要求包一层 type/function
                    # 下面是列表推导式：[表达式 for tc in 列表]，相当于 Java 的 stream().map(...).toList()
                    msg_dict["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": tc["arguments"]
                            }
                        } for tc in msg["tool_calls"]
                    ]
                openai_messages.append(msg_dict)

            elif role == "tool":
                # 保留 tool 消息
                openai_messages.append({
                    "role": "tool",
                    "tool_call_id": msg.get("tool_call_id", ""),
                    "content": content
                })
        
        return openai_messages
    
    def _convert_tools_to_openai_format(self) -> List[Dict[str, Any]]:
        """Convert tools.json definitions (input_schema) to OpenAI function format"""
        # tools.json 用的字段名是 input_schema（Anthropic 风格），OpenAI 格式要求叫 parameters，
        # 并且外面包一层 {"type": "function", "function": {...}}。内容本身都是 JSON Schema。
        openai_tools = []
        
        for tool in self.tools:
            openai_tools.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["input_schema"]
                }
            })
        
        return openai_tools
    
    def reset(self):
        """Reset agent state"""
        # main.py 的 /reset 命令调用这里：清空历史和状态，相当于开新会话
        self.messages = []
        self.system_state = SystemState()


# ----------------------------------------------------------------------------
# 只有直接运行 python agent.py 时才会执行下面的 main()，用作快速自检。
# 被 main.py import 时，__name__ 是 "agent" 而不是 "__main__"，所以不会执行。
# 日常使用请运行 python main.py。
# ----------------------------------------------------------------------------
def main():
    """Example usage"""
    # Resolve provider / key / model from .env and environment variables
    # (PROVIDER, DEEPSEEK_API_KEY, DEFAULT_MODEL, ...).
    from config import Config
    try:
        Config.validate()
        resolved = Config.resolve()
    except ValueError as e:
        print(f"Configuration error: {e}")
        return
    
    agent = CodingAgent(
        api_key=resolved["api_key"],
        model=resolved["model"],
        base_url=resolved["base_url"],
        provider=resolved["provider"],
    )
    print(f"Provider: {resolved['provider']} | Model: {resolved['model']}")
    
    user_query = "List all Python files in the current directory using the Glob tool"
    
    print(f"User: {user_query}\n")
    
    for event in agent.run(user_query):
        if event["type"] == "text_delta":
            print(event["delta"], end="", flush=True)
        elif event["type"] == "tool_call":
            print(f"\n[Calling tool: {event['tool']}]")
        elif event["type"] == "tool_execution_complete":
            print(f"[Tool completed]")
        elif event["type"] == "done":
            print("\n\nAgent completed successfully!")
        elif event["type"] == "error":
            print(f"\n\nError: {event['error']}")


if __name__ == "__main__":
    main()
