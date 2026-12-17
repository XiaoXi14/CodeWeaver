import os, openai
from dotenv import load_dotenv; load_dotenv()
c = openai.OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com")

def show(title, **kw):
    print(f"\n===== {title} =====")
    s = c.chat.completions.create(model="deepseek-flash", stream=True, **kw)
    for i, chunk in enumerate(s):
        if not chunk.choices:
            print(f"chunk {i}: choices=[]  (空块)"); continue
        d = chunk.choices[0].delta
        parts = []
        if getattr(d, "reasoning_content", None): parts.append(f"reasoning_content={d.reasoning_content!r}")
        if d.content: parts.append(f"content={d.content!r}")
        if d.tool_calls:
            for t in d.tool_calls:
                parts.append(f"tool_calls[index={t.index}, id={t.id!r}, name={t.function.name!r}, arguments={t.function.arguments!r}]")
        fr = chunk.choices[0].finish_reason
        if fr: parts.append(f"finish_reason={fr!r}")
        print(f"chunk {i}: " + (", ".join(parts) or "(delta 为空)"))

show("例1：普通回答（关闭思考）",
     messages=[{"role":"user","content":"用一句话介绍杭州，不超过15个字"}],
     extra_body={"thinking":{"type":"disabled"}})

tools=[{"type":"function","function":{"name":"Read","description":"读取文件",
        "parameters":{"type":"object","properties":{"file_path":{"type":"string"}},"required":["file_path"]}}}]
show("例2：工具调用（关闭思考）",
     messages=[{"role":"user","content":"读取 hello_world.py"}], tools=tools,
     extra_body={"thinking":{"type":"disabled"}})

show("例3：思考模式",
     messages=[{"role":"user","content":"1+1等于几？只回答数字"}],
     extra_body={"thinking":{"type":"enabled"}})

print("\n===== 一个 chunk 的完整结构 =====")
s = c.chat.completions.create(model="deepseek-flash", stream=True,
     messages=[{"role":"user","content":"说'你好'"}], extra_body={"thinking":{"type":"disabled"}})
for chunk in s:
    if chunk.choices and chunk.choices[0].delta.content:
        print(chunk.model_dump_json(indent=2, exclude_none=True)); break
