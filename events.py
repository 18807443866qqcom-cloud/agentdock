"""Normalize three different CLI event schemas. Unknown is not zero."""
import json, re
from pathlib import Path
from datetime import datetime, timedelta

def write_json(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)

def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def effort_for(thread, start):
    if not re.fullmatch(r"[0-9a-f-]{36}", thread or ""):
        return {}
    day=datetime.fromisoformat(start)
    for delta in (0,1,-1):
        folder=Path.home()/".codex/sessions"/(day+timedelta(days=delta)).strftime("%Y/%m/%d")
        for path in folder.glob(f"rollout-*-{thread}.jsonl"):
            try:
                with path.open(encoding="utf8") as f:
                    for line in f:
                        if '"turn_context"' in line:
                            ctx=json.loads(line)
                            if ctx.get("type")=="turn_context":
                                p=ctx["payload"]
                                return {"model":p.get("model"),"effort":p.get("effort")}
            except (OSError, ValueError):
                pass
    return {}

def normalize(meta,out,err):
    a=meta["agent"]
    row={**meta,"ok":False,"input":None,"cached":None,"output":None,"reasoning":None,
         "answer":"","kind":"empty"}
    events=[]
    try:
        data=json.loads(out)
        if isinstance(data,dict):
            events=[data]
        elif isinstance(data,list):
            events=[e for e in data if isinstance(e,dict)]
    except ValueError:
        for line in out.splitlines():
            try:
                e=json.loads(line)
                if isinstance(e,dict):
                    events.append(e)
            except ValueError:
                continue
    problems=[err]
    for e in events:
        if e.get("is_error") or e.get("type") in ("error","turn.failed") or e.get("subtype","").startswith("error"):
            problems.append(str(e))
    if not events:
        problems.append(out)
    diag="\n".join(problems)
    failure=None
    if meta["code"]==124:
        failure="timeout"
    elif re.search(r"(?i)\b401\b|authentication required|/login|unauthorized|not logged in",diag):
        failure="auth"
    elif re.search(r"(?i)\b429\b|quota exceeded|usage limit|rate limit",diag):
        failure="quota"
    elif re.search(r"(?i)model .*not allowed|model is not available|unsupported model",diag):
        failure="model"
    elif meta["code"] or (len(problems)>1 and events):
        failure="process"

    if a=="codex":
        for e in events:
            if e.get("type")=="thread.started":
                row.update(effort_for(e.get("thread_id"),meta["start"]))
            if e.get("type")=="item.completed" and e.get("item",{}).get("type")=="agent_message":
                row["answer"]=e["item"]["text"]
            if e.get("type")=="turn.completed":
                u=e.get("usage",{})
                row.update(input=u.get("input_tokens"),cached=u.get("cached_input_tokens"),
                           output=u.get("output_tokens"),reasoning=u.get("reasoning_output_tokens"))
        if not any(e.get("type")=="turn.completed" for e in events):
            failure=failure or "incomplete"
    elif a=="dsh":
        pieces=[e["usage"] for e in events if e.get("phase")=="step_end" and e.get("usage")]
        if pieces:
            # inputTokens/outputTokens are required; cache fields are optional
            # (e.g. the Bailian/DashScope pi-ai route omits cacheReadTokens).
            if all(isinstance(u.get("inputTokens"),int) and isinstance(u.get("outputTokens"),int) for u in pieces):
                cache_vals=[]
                bad=False
                for u in pieces:
                    cr=u.get("cacheReadTokens"); cw=u.get("cacheWriteTokens")
                    if (cr is not None and not isinstance(cr,int)) or (cw is not None and not isinstance(cw,int)):
                        bad=True; break
                    cache_vals.append((int(cr or 0), int(cw or 0)))
                if not bad:
                    inp=sum(u["inputTokens"]+cr+cw for u,(cr,cw) in zip(pieces,cache_vals))
                    outt=sum(u["outputTokens"] for u in pieces)
                    cached=sum(cr for cr,_ in cache_vals)
                    row.update(input=inp, output=outt, cached=cached)
                    if any(isinstance(u.get("totalTokens"),int) and
                           u["totalTokens"] != u["inputTokens"]+u["outputTokens"]+cr+cw
                           for u,(cr,cw) in zip(pieces,cache_vals)):
                        row.update(input=None,output=None,cached=None)
        for e in events:
            if e.get("type")=="final":
                row["answer"]=e.get("text","")
    elif a=="codebuddy" and events:
        e=next((i for i in reversed(events) if i.get("type")=="result"),events[-1])
        row["answer"]=e.get("result","")
        u=e.get("usage") or {}
        # Prefer an explicit total. Do not guess cache semantics if fields are absent.
        row.update(output=u.get("output_tokens"),cached=u.get("cache_read_input_tokens"))
        if isinstance(u.get("total_tokens"),int) and isinstance(row["output"],int):
            row["input"]=u["total_tokens"]-row["output"]
        elif all(isinstance(u.get(k),int) for k in ("input_tokens","cache_read_input_tokens","cache_creation_input_tokens")):
            row["input"]=u["input_tokens"]+u["cache_read_input_tokens"]+u["cache_creation_input_tokens"]
        if isinstance(e.get("model"),str):
            row["model"]=e["model"]
    ans=row["answer"]
    if not isinstance(ans,str):
        ans=""
    ans=ans.strip()
    block=re.fullmatch(r"\x60{3}(?:python|py|json)?\s*\n(.*?)\n\x60{3}",ans,re.S|re.I)
    if block:
        ans=block.group(1).strip()
    row["answer"]=ans if not failure else ""
    row["kind"]=failure or ("candidate" if ans else "empty")
    return row
