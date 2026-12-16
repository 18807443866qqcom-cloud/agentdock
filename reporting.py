"""Small Markdown reports with separate accounting for historical replay."""
from pathlib import Path

def report(folder,s):
    def n(v):
        return f"{v:,}" if isinstance(v,int) else "—"
    rows=s["attempts"]
    parts=["# 运行报告","",
           "离线回放没有调用模型。下表引用原始实测数据。" if s["replay"] else "本次通过本机 CLI 在线执行。",
           "",f"本次调度及验收用时 {s['elapsed']:.3f} 秒。","",
           "| 子任务 | 客户端 | 次数序号 | 结果 | CLI 秒 | 输入 | 含缓存读取 | 输出 | 含推理 | 总计 |",
           "|---|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    known=0
    missing=0
    for r in rows:
        total=None if None in (r.get("input"),r.get("output")) else r['input']+r['output']
        if total is None:
            missing+=1
        else:
            known+=total
        parts.append("| "+" | ".join([r["task"],r["agent"],str(r["attempt"]),r["kind"],f"{r['seconds']:.3f}",
                     *(n(r.get(k)) for k in ("input","cached","output","reasoning")),n(total)])+" |")
    parts.extend(["",f"已知合计 {known:,} Token，另有 {missing} 次未返回完整用量。破折号表示未报告。缓存和推理列已包含在输入和输出中。各平台用量不能直接换算为费用或订阅额度。","",
                  "## 任务状态",""])
    for k,v in s["jobs"].items():
        parts.append(f"- {k} · {v['status']} · {v['tries']} 次 CLI 尝试")
    (folder/"report.md").write_text("\n".join(parts)+"\n",encoding="utf8")
