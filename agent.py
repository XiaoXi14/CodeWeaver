"""
Comprehensive Coding Agent - Modular implementation with pure Python tools
All tools implemented without command-line dependencies
"""

import os
import json
from typing import List, Dict, Any, Optional, Iterator
from pathlib import Path
from datetime import datetime
import openai

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from system_state import SystemState
from tool_registry import ToolRegistry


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
        self.messages: List[Dict[str, Any]] = []
        self.tools = self._load_tools()
        self.system_prompt = self._load_system_prompt()
        
        # DeepSeek, OpenAI and OpenRouter all expose an OpenAI-compatible
        # Chat Completions API, so a single OpenAI SDK client covers them all.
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
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.messages.append({
            "role": "user",
            "content": f"[{timestamp}] {user_message}"
        })
        
        yield {"type": "user_message", "content": user_message, "timestamp": timestamp}
        
        for iteration in range(max_iterations):
            yield {"type": "iteration_start", "iteration": iteration + 1}
            
            # Prepare messages with system hint
            messages_with_hint = self.messages.copy()
            
            # Add system hint as a user message at the end
            system_hint = self.system_state.get_system_hint()
            messages_with_hint.append({
                "role": "user",
                "content": f"<system_hint>\n{system_hint}\n</system_hint>"
            })
            
            try:
                should_break = False
                for event in self._run_iteration(messages_with_hint, iteration):
                    yield event
                    if event.get("type") == "done":
                        should_break = True
                
                if should_break:
                    break

            except Exception as e:
                yield {"type": "error", "error": str(e)}
                break
        
        else:
            # Reached max iterations
            yield {"type": "max_iterations_reached", "max_iterations": max_iterations}
    
    def _run_iteration(self, messages_with_hint: List[Dict[str, Any]], iteration: int) -> Iterator[Dict[str, Any]]:
        """Run one iteration against an OpenAI-compatible Chat Completions API"""
        # Convert messages to OpenAI format
        openai_messages = self._convert_to_openai_format(messages_with_hint)
        
        # Convert tools to OpenAI format
        openai_tools = self._convert_tools_to_openai_format()
        
        # Stream completion
        params = {
            "model": self.model,
            "messages": openai_messages,
            "tools": openai_tools,
            "stream": True,
        }
        if self.provider == "deepseek":
            # DeepSeek thinking mode toggle (enabled by default on the API side)
            thinking = os.getenv("DEEPSEEK_THINKING", "enabled").lower()
            params["extra_body"] = {"thinking": {"type": thinking}}
        stream = self.client.chat.completions.create(**params)
        
        assistant_message = {"role": "assistant", "content": ""}
        tool_calls_data = {}
        current_text = ""
        current_reasoning = ""
        
        for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if not delta:
                continue
            
            # Handle reasoning content (DeepSeek thinking mode). It must be
            # passed back to the API in later requests that carry tools.
            reasoning = getattr(delta, "reasoning_content", None)
            if reasoning:
                current_reasoning += reasoning
                yield {
                    "type": "reasoning_delta",
                    "delta": reasoning,
                }
            
            # Handle text content
            if delta.content:
                current_text += delta.content
                yield {
                    "type": "text_delta",
                    "delta": delta.content,
                    "accumulated": current_text
                }
            
            # Handle tool calls
            if delta.tool_calls:
                for tool_call in delta.tool_calls:
                    idx = tool_call.index
                    if idx not in tool_calls_data:
                        tool_calls_data[idx] = {
                            "id": tool_call.id or "",
                            "name": "",
                            "arguments": ""
                        }
                    
                    if tool_call.function.name:
                        tool_calls_data[idx]["name"] = tool_call.function.name
                    if tool_call.function.arguments:
                        tool_calls_data[idx]["arguments"] += tool_call.function.arguments
        
        # Store assistant message
        assistant_message["content"] = current_text
        if current_reasoning:
            assistant_message["reasoning_content"] = current_reasoning
        if tool_calls_data:
            assistant_message["tool_calls"] = list(tool_calls_data.values())
        
        self.messages.append(assistant_message)
        
        # Check if we have tool calls
        if not tool_calls_data:
            yield {"type": "done", "final_message": assistant_message}
            return
        
        # Execute tool calls
        tool_results = []
        for tool_call in tool_calls_data.values():
            tool_name = tool_call["name"]
            
            try:
                tool_input = json.loads(tool_call["arguments"])
            except (json.JSONDecodeError, TypeError):
                tool_input = {}
            
            yield {
                "type": "tool_call",
                "tool": tool_name,
                "input": tool_input
            }
            
            yield {
                "type": "tool_execution_start",
                "tool": tool_name,
                "input": tool_input
            }
            
            # Execute tool
            try:
                tool = self.tool_registry.get_tool(tool_name, self.system_state)
                result = tool.execute(tool_input)
                result_dict = result.to_dict()
            except Exception as e:
                result_dict = {
                    "error": str(e),
                    "tool": tool_name
                }
            
            yield {
                "type": "tool_execution_complete",
                "tool": tool_name,
                "result": result_dict
            }
            
            tool_results.append({
                "role": "tool",
                "tool_call_id": tool_call["id"],
                "content": json.dumps(result_dict, ensure_ascii=False)
            })
        
        # Add tool results to messages
        self.messages.extend(tool_results)
        
        yield {"type": "iteration_end", "iteration": iteration + 1}
    
    def _convert_to_openai_format(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Build the request message list: system prompt + conversation history"""
        openai_messages = []
        
        # Add system message
        openai_messages.append({
            "role": "system",
            "content": self.system_prompt
        })
        
        for msg in messages:
            role = msg["role"]
            content = msg.get("content", "")
            
            if role == "user":
                openai_messages.append({"role": "user", "content": content})
            
            elif role == "assistant":
                msg_dict = {"role": "assistant", "content": content}
                if msg.get("reasoning_content"):
                    msg_dict["reasoning_content"] = msg["reasoning_content"]
                if "tool_calls" in msg and msg["tool_calls"]:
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
        self.messages = []
        self.system_state = SystemState()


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
