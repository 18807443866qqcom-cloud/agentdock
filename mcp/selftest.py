"""Stdio self-test for agentdock_mcp.py (no model calls, preview/status only)."""
import json, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = ROOT / ".venv-ag2" / "Scripts" / "python.exe"
if not PY.is_file():
    PY = Path(sys.executable)

p = subprocess.Popen([str(PY), "-X", "utf8", str(HERE / "agentdock_mcp.py")],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     text=True, encoding="utf-8", errors="replace", bufsize=1)
_id = 0

def call(method, params=None):
    global _id
    _id += 1
    frame = {"jsonrpc": "2.0", "id": _id, "method": method}
    if params is not None:
        frame["params"] = params
    p.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
    p.stdin.flush()
    line = p.stdout.readline()
    return json.loads(line)

r = call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "selftest", "version": "1"}})
print("initialize:", r["result"]["serverInfo"], r["result"]["protocolVersion"])
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"); p.stdin.flush()

r = call("tools/list")
print("tools:", [t["name"] for t in r["result"]["tools"]])

r = call("tools/call", {"name": "agentdock_list_templates", "arguments": {}})
data = json.loads(r["result"]["content"][0]["text"])
print("templates:", [(t["id"], t["reserved"]) for t in data["templates"]])

r = call("tools/call", {"name": "agentdock_preview", "arguments": {"request": "给酆都大帝增加一个独立的技能冷却计算模块：新增独立 C# 文件，支持普通与震怒冷却、暂停恢复、状态切换保留进度、边界处理"}})
data = json.loads(r["result"]["content"][0]["text"])
print("preview:", data.get("decision"), data.get("matched"), (data.get("match") or {}).get("template_id"), (data.get("plan") or {}).get("target_file"))

r = call("tools/call", {"name": "agentdock_preview", "arguments": {"request": "检查一下我的电脑内存，给我一份清理C盘的方案"}})
data = json.loads(r["result"]["content"][0]["text"])
print("preview-general:", data.get("decision"), data.get("matched"), (data.get("triage") or {}).get("reason"))

r = call("tools/call", {"name": "agentdock_triage", "arguments": {"request": "检查一下我的电脑内存，给我一份清理C盘的方案"}})
data = json.loads(r["result"]["content"][0]["text"])
print("triage-general:", data.get("decision"), data.get("need_plugin"))

big = ("给项目做一次模块化重构：\n1. 新增 UserService.cs 用户服务类，提供注册和查询接口\n"
       "2. 新增 OrderService.cs 订单服务类，提供下单和查询接口\n"
       "3. 为上面两个模块写一份 README.md 使用文档\n4. 对以上代码做一次独立代码审查")
r = call("tools/call", {"name": "agentdock_triage", "arguments": {"request": big}})
data = json.loads(r["result"]["content"][0]["text"])
print("triage-workflow:", data.get("decision"), data.get("need_plugin"), [(t["id"], t["kind"], t["role"]) for t in data.get("plan", {}).get("tasks", [])])

r = call("tools/call", {"name": "agentdock_preview", "arguments": {"request": big}})
data = json.loads(r["result"]["content"][0]["text"])
print("preview-workflow:", data.get("decision"), len(data.get("plan", {}).get("tasks", [])), data.get("task_routes"))

r = call("tools/call", {"name": "agentdock_run", "arguments": {"request": "检查一下我的电脑内存，给我一份清理C盘的方案"}})
data = json.loads(r["result"]["content"][0]["text"])
print("run-general-refused:", data.get("started"), data.get("decision"), data.get("note"))

r = call("tools/call", {"name": "agentdock_status", "arguments": {}})
data = json.loads(r["result"]["content"][0]["text"])
print("status:", data.get("run_id"), data.get("final"), data.get("report_ok"), (data.get("review") or {}).get("verdict"), data.get("budget"))

r = call("tools/call", {"name": "agentdock_get_artifact", "arguments": {"run_id": data.get("run_id"), "name": "review.json"}})
data = json.loads(r["result"]["content"][0]["text"])
print("artifact:", data.get("name"), data.get("size"), data.get("text", "")[:40].replace("\n", " "))

p.stdin.close()
try:
    p.wait(timeout=5)
except Exception:
    p.kill()
print("stderr:", (p.stderr.read() or "").strip()[:300])
