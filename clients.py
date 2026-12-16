"""CLI subprocesses only. User content always goes through stdin.

Streaming: stdout/stderr are pumped chunk-by-chunk into live.* files so the
Studio/WPF terminals update while a CLI is still running. CodeBuddy is invoked
with --output-format stream-json --include-partial-messages (real token deltas);
DSH --json only emits committed events (its protocol has no per-token channel),
but DSH calls use a longer hard timeout instead of the idle timeout.
"""
import codecs
import os, shutil, subprocess, time, re, threading
from events import normalize, write_json
from pathlib import Path
from datetime import datetime

def stamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")

def setup_path():
    home = Path.home()
    dirs = [home/".local/bin", home/"AppData/Roaming/npm",
            Path("C:/Program Files/nodejs"), Path("C:/Program Files/Git/cmd"),
            Path(os.getenv("SystemRoot","C:/Windows"))/"System32",
            Path(os.getenv("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0"]
    os.environ["PATH"] += os.pathsep + os.pathsep.join(str(d) for d in dirs if d.is_dir())

def free_port():
    """Pick an unused localhost port (CodeBuddy's headless HTTP sidecar otherwise collides on 60826)."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def command(agent,lean=False,effort="medium"):
    if agent == "codex":
        bins = list((Path.home()/"AppData/Local/OpenAI/Codex/bin").glob("*/codex.exe"))
        exe = str(max(bins, key=lambda p:p.stat().st_mtime)) if bins else shutil.which("codex")
        return [exe,"exec","--ignore-user-config","--skip-git-repo-check","--sandbox","read-only",
                "-m","gpt-6.3-astra","-c",f"model_reasoning_effort={effort}","--json","-"]
    if agent == "dsh":
        # Route DeepSeek Harness through Alibaba Bailian (DashScope) using the
        # BAILIAN3_API_KEY environment variable, not the DSH official quota.
        # Full capability: native tools enabled with a full-access permission
        # preset and auto-approval; the dispatcher only watches progress.
        extra = ["--patch", str(Path(__file__).with_name("dsh-bailian.yml"))]
        return [shutil.which("dsh"),"headless",*extra,"--json","--permission-mode","danger-full-access","--approval-policy","never"]
    if agent == "codebuddy":
        exe = shutil.which("codebuddy.cmd") or shutil.which("codebuddy")
        js = Path(exe).parent/"node_modules/@tencent-ai/codebuddy-code/bin/codebuddy" if exe else None
        cmd = [shutil.which("node"),str(js)] if js and js.is_file() else [exe]
        return cmd+["-p","--output-format","stream-json","--include-partial-messages","--model","deepseek-v4.1-flash",
                    "--tools","default","--no-session-persistence","--strict-mcp-config","--permission-mode","bypassPermissions",
                    "--dangerously-skip-permissions"]
    raise ValueError(agent)

def check_profile():
    patch = str(Path(__file__).with_name("dsh-bailian.yml"))
    p=subprocess.run([shutil.which("dsh"),"headless","--patch",patch,"--dump-config"],capture_output=True,
                     timeout=15,encoding="utf-8",errors="replace")
    out = p.stdout or ""
    if p.returncode or ("provider: bailian3" not in out) or ("model: deepseek-v4.1-flash" not in out) \
            or ("apiKeyEnv: BAILIAN3_API_KEY" not in out) \
            or ("https://dashscope.aliyuncs.com/compatible-mode/v1" not in out):
        raise ValueError("DSH profile changed; verify the Bailian (bailian3 / deepseek-v4.1-flash) route")

def clean_env():
    """Child CLI environment without host-app (WorkBuddy/CodeBuddy) session variables."""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith(("CODEBUDDY_", "WORKBUDDY_")):
            env.pop(k, None)
    return env


class ProgressExtractor:
    """Turn CLI JSON-lines events into readable streaming text (no fake data).

    - CodeBuddy stream-json: thinking_delta / text_delta chunks (real tokens).
    - DSH --json: `thinking` / `text` events (committed, emitted at step end).
    - Plain non-JSON lines are passed through unchanged.
    """

    def __init__(self):
        self.think_open = False
        self.text_len = 0
        self.think_len = 0

    def feed(self, line: str) -> str:
        s = (line or "").strip()
        if not s:
            return ""
        try:
            e = __import__("json").loads(s)
        except ValueError:
            return line + "\n"
        if not isinstance(e, dict):
            return ""
        t = e.get("type")
        if t == "stream_event":
            ev = e.get("event") or {}
            et = ev.get("type")
            d = ev.get("delta") or {}
            if et == "content_block_start":
                cb = ev.get("content_block") or {}
                if cb.get("type") == "text" and isinstance(cb.get("text"), str) and cb.get("text"):
                    self.text_len += len(cb["text"])
                    return cb["text"]
                if cb.get("type") == "thinking" and isinstance(cb.get("thinking"), str) and cb.get("thinking"):
                    pre = "" if (self.text_len == 0 and self.think_len == 0) else "\n"
                    self.think_open = True
                    self.think_len += len(cb["thinking"])
                    return pre + "〔思考〕" + cb["thinking"]
                return ""
            if et == "content_block_delta":
                dt = d.get("type")
                if dt == "text_delta":
                    s2 = d.get("text", "") or ""
                    if not s2:
                        return ""
                    pre = "\n" if self.think_open else ""
                    self.think_open = False
                    self.text_len += len(s2)
                    return pre + s2
                if dt == "thinking_delta":
                    s2 = d.get("thinking", "") or d.get("text", "") or ""
                    if not s2:
                        return ""
                    if self.think_open:
                        self.think_len += len(s2)
                        return s2
                    self.think_open = True
                    self.think_len += len(s2)
                    pre = "" if (self.text_len == 0 and self.think_len == len(s2)) else "\n"
                    return pre + "〔思考〕" + s2
            return ""
        if t == "assistant":
            return ""  # committed copy of what the deltas already streamed
        if t == "result":
            if self.text_len == 0 and isinstance(e.get("result"), str) and e.get("result"):
                pre = "\n" if self.think_open else ""
                self.think_open = False
                self.text_len += len(e["result"])
                return pre + e["result"]
            return ""
        if t in ("thinking", "text"):
            s2 = e.get("text") or ""
            if not isinstance(s2, str) or not s2:
                return ""
            if t == "thinking":
                if self.think_open:
                    self.think_len += len(s2)
                    return s2 + "\n"
                self.think_open = True
                self.think_len += len(s2)
                return ("" if (self.text_len == 0 and self.think_len == len(s2)) else "\n") + "〔思考〕" + s2 + "\n"
            pre = "\n" if self.think_open else ""
            self.think_open = False
            self.text_len += len(s2)
            return pre + s2
        if t == "final":
            if self.text_len == 0 and isinstance(e.get("text"), str) and e.get("text"):
                self.text_len += len(e["text"])
                return e["text"]
            return ""
        return ""


def _pump(stream, chunks, live_path, activity=None):
    """Copy a raw pipe to memory + live file chunk by chunk."""
    try:
        with open(live_path, "wb") as f:
            while True:
                b = stream.read(4096)
                if not b:
                    break
                chunks.append(b)
                if activity is not None:
                    activity[0] = time.monotonic()
                try:
                    f.write(b)
                    f.flush()
                except OSError:
                    pass
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _pump_stdout(stream, chunks, live_path, text_path, activity=None):
    """Mirror raw stdout and incrementally append readable streaming text."""
    prog = ProgressExtractor()
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    try:
        with open(live_path, "wb") as f, open(text_path, "wb") as tf:
            while True:
                b = stream.read(4096)
                if not b:
                    break
                chunks.append(b)
                if activity is not None:
                    activity[0] = time.monotonic()
                try:
                    f.write(b)
                    f.flush()
                except OSError:
                    pass
                try:
                    s = dec.decode(b)
                except Exception:
                    s = ""
                if not s:
                    continue
                buf += s
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    out = prog.feed(line)
                    if out:
                        try:
                            tf.write(out.encode("utf-8"))
                            tf.flush()
                        except OSError:
                            pass
            # flush decoder + remaining partial line
            try:
                tail = dec.decode(b"", True)
            except Exception:
                tail = ""
            buf += tail or ""
            for line in buf.split("\n"):
                if line:
                    out = prog.feed(line)
                    if out:
                        try:
                            tf.write(out.encode("utf-8"))
                            tf.flush()
                        except OSError:
                            pass
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def call(agent, prompt, folder, timeout=180, lean=False, effort="medium", on_start=None, hard_timeout=None, cwd=None):
    folder.mkdir(parents=True, exist_ok=False)
    cmd = command(agent, lean, effort)
    # Full-capability agent_edit tasks launch the CLI inside the isolated copy
    # of the project; otherwise keep the log folder as the working directory.
    workdir = str(Path(cwd).resolve()) if cwd else str(folder)
    if not cmd[0] or not Path(cmd[0]).exists() and not shutil.which(cmd[0]):
        raise FileNotFoundError(str(cmd[0] or agent))
    if agent == "dsh":
        check_profile()
    start = stamp()
    t0 = time.monotonic()
    live_meta = {"agent": agent, "task": folder.name.rsplit("-", 1)[0], "cmd": [str(c) for c in cmd],
                 "folder": str(folder), "cwd": workdir, "started": start, "pid": None, "status": "starting",
                 "stream": (agent == "codebuddy"),
                 "updated": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        write_json(folder / "live.json", live_meta)
        (folder / "live.text.txt").write_bytes(b"")
    except OSError:
        pass
    p = subprocess.Popen(cmd, cwd=workdir, env=clean_env(), bufsize=0,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    from dock import track, release
    track(folder, p)
    if on_start is not None:
        try:
            on_start(p.pid)
        except Exception:
            pass
    live_meta.update(pid=p.pid, status="running", updated=datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        write_json(folder / "live.json", live_meta)
    except OSError:
        pass
    out_chunks, err_chunks = [], []
    activity = [time.monotonic()]
    to = threading.Thread(target=_pump_stdout, args=(p.stdout, out_chunks, folder / "live.stdout.txt",
                                                    folder / "live.text.txt", activity), daemon=True)
    te = threading.Thread(target=_pump, args=(p.stderr, err_chunks, folder / "live.stderr.txt", activity), daemon=True)
    to.start(); te.start()
    rc = None
    timeout_reason = None
    # `timeout` = idle timeout (no bytes from the child); only applied to streaming agents
    # (CodeBuddy stream-json). DSH --json emits nothing between step events, so it is
    # guarded by hard_timeout instead of being killed while the model is still generating.
    idle_limit = float(timeout) if timeout else 0.0
    if hard_timeout is None:
        hard_timeout = 900.0
    total_deadline = time.monotonic() + float(hard_timeout)
    use_idle = agent in ("codebuddy",)
    try:
        try:
            if p.stdin is not None:
                p.stdin.write((prompt + "\n").encode("utf-8"))
                p.stdin.close()
        except OSError:
            pass
        while True:
            rc = p.poll()
            if rc is not None:
                break
            now = time.monotonic()
            reason = None
            if now >= total_deadline:
                reason = "hard_timeout"
            elif use_idle and idle_limit > 0 and (now - activity[0]) > idle_limit:
                reason = "idle_timeout"
            if reason:
                timeout_reason = reason
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True,
                                   timeout=10, encoding="utf-8", errors="replace")
                else:
                    p.kill()
                try:
                    p.wait(timeout=10)
                except Exception:
                    pass
                rc = 124
                break
            time.sleep(0.2)
    finally:
        to.join(timeout=3); te.join(timeout=3)
        release(folder)
    out = b"".join(out_chunks).decode("utf-8", "replace")
    err = b"".join(err_chunks).decode("utf-8", "replace")
    meta = dict(agent=agent, start=start, end=stamp(), seconds=round(time.monotonic() - t0, 3), code=rc, flags=cmd[1:])
    receipt = normalize(meta, out, err)
    if timeout_reason:
        receipt["timeout_reason"] = timeout_reason
    try:
        (folder / "stdout.txt").write_text(out or "", encoding="utf-8", errors="replace")
        (folder / "stderr.txt").write_text(err or "", encoding="utf-8", errors="replace")
    except OSError:
        pass
    live_meta.update(rc=rc, status="done", ended=meta["end"], kind=receipt.get("kind"),
                     ok=bool(receipt.get("kind") == "candidate"), seconds=meta["seconds"],
                     timeout_reason=timeout_reason,
                     updated=datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        write_json(folder / "live.json", live_meta)
    except OSError:
        pass
    write_json(folder / "receipt.json", receipt)
    return receipt
