"""Demand triage + deterministic engineering-plan draft generator.

Called at the start of every conversation (via MCP agentdock_triage or
dispatch.py --triage) to decide whether AgentDock should be involved at all,
and how:

  decision = "general"  -> not an engineering task; the general assistant
                           handles it directly (no AgentDock, zero budget)
  decision = "template" -> one of the fixed single-file templates matched;
                           existing M1 template pipeline handles it
  decision = "workflow" -> an engineering request (possibly a large one);
                           produce a multi-task draft plan (tasks.json shape)
                           to be dispatched by workflow_runner.py

Everything here is deterministic local code: no model calls, no budget use.
Model output or user text is treated as data only; names are slugged and all
output paths are constrained to the isolated workspace by sandbox.py later.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# --- signal dictionaries (Chinese + English) ---------------------------------
ENG_STRONG = (
    "代码", "源码", "程序", "编程", "开发", "实现一个", "实现", "重构", "接口", "api", "脚本",
    "函数", "方法", "类", "模块", "组件", "服务", "数据库", "前端", "后端", "网页", "网站",
    "小程序", "插件",     "命令行", "cli", "unity", "c#", "csharp", "cs文件", ".cs", "python",
    "java", "typescript", "javascript", "sql", "bug", "修复", "调试", "单测", "单元测试",
    "编译", "部署", "架构", "工程", "项目", "仓库", "git", "算法", "性能优化", "写个工具",
    "美化", "界面", "ui", "侧边栏", "动效", "特效", "样式", "外观", "皮肤", "改版", "重做",
    "重构", "wpf", "winform", "前端", "网页", "页面",
)
NON_ENG_STRONG = (
    "清理c盘", "清理 c 盘", "清理磁盘", "清理内存", "内存占用", "电脑内存", "磁盘空间", "回收站",
    "关机", "重启电脑", "打开软件", "截图", "翻译", "日程", "提醒我", "天气", "菜谱", "旅游",
    "写一篇", "写篇", "周报", "日报", "月报", "简历", "论文", "作文", "祝福语", "写诗", "起名",
    "群发", "发邮件", "发消息", "整理桌面", "文件分类", "批量改名", "找文件", "查一下",
)
BIG_ENG = (
    "大工程", "整个工程", "整个项目", "多文件", "多个文件", "重构", "拆分", "模块化", "一套",
    "系统", "平台", "架构", "批量", "多个模块", "多处", "全流程", "端到端", "并", "同时",
)

KIND_HINTS = {
    "review": ("审查", "审核", "评审", "review", "代码检查", "找问题", "安全审计"),
    "doc": ("文档", "readme", "说明", "注释文档", "设计文档", "使用说明", "手册", "changelog"),
}
AGENT_EDIT_HINTS = (
    "美化", "ui", "界面", "侧边栏", "动效", "特效", "样式", "外观", "皮肤", "改版", "重做",
    "重构", "wpf", "winform", "前端界面", "美化界面", "优化样式", "优化界面", "界面优化",
    "响应式", "排版", "配色", "换肤", "主题", "icon", "图标",
)
WINFORM_HINT_RE = re.compile(r"(wpf|侧边栏|agentdock|dock|winform|xaml|c#|cs文件|\.cs)", re.I)
# Full-capability routing: no tech stack is refused by triage. These hints only
# decide WHICH dispatcher path to use, never what the CLI is allowed to do.
TOP_EDIT_RE = re.compile(
    r"(美化|界面|侧边栏|动效|特效|样式|外观|皮肤|改版|重做|重构|wpf|winform|xaml|agentdock|"
    r"前端界面|响应式|排版|配色|换肤|主题|图标|\bui\b|\bicon\b|改代码|改造|优化界面|界面优化)", re.I)
OTHER_STACK_RE = re.compile(
    r"(python|java|typescript|javascript|node\.js|golang|rust|kotlin|swift|php|ruby|sql|vue|react|"
    r"小程序|安卓|android|\.py\b|\.ts\b|\.js\b)", re.I)
CS_HINT_RE = re.compile(r"(c#|csharp|unity|\.cs\b|cs文件)", re.I)
SOURCE_ROOT_RE = re.compile(r"([A-Za-z]:[\\/][A-Za-z0-9_.()\- \\/]+)")


def _extract_source_root(text: str) -> str | None:
    """Only accept a path that actually exists on disk; never guess a root."""
    m = SOURCE_ROOT_RE.search(text or "")
    if not m:
        return None
    cand = m.group(1).rstrip(" .,，。;；")
    try:
        return cand if Path(cand).is_dir() else None
    except OSError:
        return None

FILE_RE = re.compile(r"([A-Za-z0-9_./\\-]{1,80}\.(?:cs|md|txt|json|py|ts|js|html|shader|sql))")
GAME_ACTION_RE = re.compile(r"(做|生成|写|开发|实现|制作|来一|来个|要一个|整个|create|build|make)", re.I)
GAME_RE = re.compile(r"(游戏|小游戏|game|roguelike|肉鸽|元气骑士|网页游戏|h5)", re.I)
HTML_RE = re.compile(r"(html|h5|网页|canvas|前端页面|单页)", re.I)


def _html_task_prompt(text: str, game: bool) -> str:
    if game:
        return (
            "制作一个小型可玩的俯视角 Roguelike 地牢射击游戏（类《元气骑士》简化版），单文件 HTML5。\n"
            "硬性要求：\n"
            "1) 只输出一个自包含 index.html：CSS/JS 全部内联，禁止任何外部链接/CDN/字体/图片/音频/网络请求。\n"
            "2) Canvas 2D 绘制全部画面，画布随窗口自适应，深色地牢风格，中文 HUD；角色/敌人/子弹/粒子都用图形绘制。\n"
            "3) 流程：开始界面（标题+操作说明+开始按钮）→ 5 波敌人战斗（波次间可在 2 个强化中二选一：+生命上限 / +伤害 / +射速）→ 死亡或通关结算 → 一键重开。\n"
            "4) 玩家：WASD/方向键移动，鼠标瞄准，按住左键连续射击，空格冲刺（冷却+短暂无敌），有血条、受击无敌帧。\n"
            "5) 敌人至少 3 种行为：近战追击小怪、远程射手、高血量精英/首领（不同大小颜色）；带血条、受击反馈、死亡粒子。\n"
            "6) 反馈：命中粒子、伤害数字飘字、屏幕轻微震动、瞄准准星；可选 WebAudio 合成短音效（不得引入外部文件）。\n"
            "7) 控制篇幅：整文件约 350~550 行，代码紧凑但功能完整可玩，不要省略核心玩法；requestAnimationFrame + deltaTime；无未捕获异常。\n"
            "8) 不要在磁盘留下任何临时/调试/中间文件；非成果文件一律清掉，只保留目标 HTML 成果。\n"
            "用户原始需求：" + (text or "").strip() + "\n"
            "直接输出完整 HTML 源码（以 <!DOCTYPE html> 开头），不要 Markdown 围栏，不要任何解释。"
        )
    return (
        "编写一个完整的单文件前端网页应用（HTML + 内联 CSS + 内联 JS，单个 index.html，禁止外部链接/CDN/网络请求）。\n"
        "要求：界面美观、直接可用、中文界面、无未捕获异常；使用 Canvas 或 DOM 实现均可。\n"
        "不要在磁盘留下任何临时/调试/中间文件；只保留目标 HTML 成果。\n"
        "用户原始需求：" + (text or "").strip() + "\n"
        "直接输出完整 HTML 源码（以 <!DOCTYPE html> 开头），不要 Markdown 围栏，不要任何解释。"
    )


def build_html_plan(text: str, cfg: dict | None = None, *, game: bool = False) -> dict:
    task = {
        "id": "t1_game_html" if game else "t1_html_app",
        "title": "类元气骑士小游戏（单文件 HTML5）" if game else "单文件 HTML 应用",
        "kind": "html_file", "role": "feature_crud", "game": bool(game),
        "prompt": _html_task_prompt(text, game), "depends_on": [], "priority": 50,
        "target": "games/soul-knight-mini/index.html" if game else "webapp/index.html",
        "verify": ["js_syntax", "headless_render"],
    }
    plan = {
        "kind": "workflow", "template": "workflow_html_artifact",
        "name": "工程分流 · " + ("类元气骑士小游戏" if game else "单文件 HTML 应用"),
        "request": (text or "").strip(), "workspace": "experiments/workflows/<run>",
        "tasks": [task],
        "stages": ["triage", "plan", "budget_reserve", "route", "implement", "verify", "report"],
        "warnings": [],
    }
    b = (cfg or {}).get("budget") if isinstance((cfg or {}).get("budget"), dict) else {}
    if isinstance(b.get("max_total_calls"), int) and b["max_total_calls"] < 1:
        plan["warnings"].append("当前预算 max_total_calls=%s 不足以执行；请调高预算。" % b["max_total_calls"])
    if isinstance(b.get("max_dsh_calls"), int) and b["max_dsh_calls"] < 1:
        plan["warnings"].append("当前预算 max_dsh_calls=%s 不足以执行；请调高预算。" % b["max_dsh_calls"])
    return plan
CLASS_RE = re.compile(r"(?:类|class|接口|组件|模块|服务|脚本)\s*[`'\"]?([A-Z][A-Za-z0-9_]{2,40})")
IDENT_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{3,40})\b")
SPLIT_ITEM_RE = re.compile(r"^\s*(?:\d+\s*[.、)）]|[-*•·])\s*")
TAIL_BULLET_RE = re.compile(r"[、,，和及与]\s*(?=[^、,，]{2,16}(?:模块|接口|页面|组件|服务|类|脚本))")


def _has(text: str, words) -> list:
    low = text.lower()
    return [w for w in words if w.lower() in low]


def _slug(text: str, n: int = 24) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    s = re.sub(r"_+", "_", s)
    return (s[:n].strip("_") or "task")


def classify_domain(text: str) -> dict:
    """Engineering or not? Returns {'engineering': bool, 'hits': [...], 'non_hits': [...]}."""
    non_hits = _has(text, NON_ENG_STRONG)
    eng_hits = _has(text, ENG_STRONG)
    # explicit file extension or code fence is a strong engineering signal
    if FILE_RE.search(text) or "```" in text or re.search(r"(?i)\b[a-z_]+\.(cs|py|ts|js|sql)\b", text):
        eng_hits.append("file-or-code")
    # A strong non-engineering task with no explicit artifact should stay general.
    if non_hits and not eng_hits:
        return {"engineering": False, "hits": [], "non_hits": non_hits}
    return {"engineering": bool(eng_hits), "hits": eng_hits, "non_hits": non_hits}


def _task_kind(clause: str) -> str:
    low = clause.lower()
    for kind, hints in KIND_HINTS.items():
        if any(h in low for h in hints):
            return kind
    if any(h in low for h in AGENT_EDIT_HINTS):
        return "agent_edit"
    # A non-C# stack is no longer refused: hand it to the full-capability CLI
    # on an isolated copy instead of pretending it is a pure C# file task.
    if OTHER_STACK_RE.search(clause) and not CS_HINT_RE.search(clause):
        return "agent_edit"
    if GAME_RE.search(clause) or HTML_RE.search(clause):
        return "html_file"
    return "code_file"


def _pick_html_name(clause: str, index: int, used: set, game: bool) -> str:
    m = re.search(r"([A-Za-z0-9_./\\-]{1,60}\.html?)", clause)
    rel = None
    if m:
        rel = m.group(1).replace("\\", "/").lstrip("./")
        rel = re.sub(r"[^A-Za-z0-9_./-]", "_", rel)
        if rel.lower().endswith(".html"):
            pass
        elif rel.lower().endswith(".htm"):
            rel += "l"
        else:
            rel += ".html"
    if not rel or ".." in rel.split("/") or rel.startswith("/"):
        rel = ("games/soul-knight-mini/index.html" if game else "webapp/index.html")
    base, n = rel, 2
    while rel.lower() in used:
        p = Path(base)
        rel = str(p.with_name((p.stem + "_%d" % n) + p.suffix))
        n += 1
    used.add(rel.lower())
    return rel


def _split_clauses(text: str) -> list:
    text = (text or "").strip()
    if not text:
        return []
    raw_lines = []
    for ln in re.split(r"[\r\n]+", text):
        ln = SPLIT_ITEM_RE.sub("", ln.strip()).strip()
        if ln:
            raw_lines.append(ln)
    clauses = []
    for ln in raw_lines:
        # sentence-level split; do not split inside "要求：A；B；C" on semicolons
        parts = [p.strip() for p in re.split(r"[。！？!?]+", ln) if p.strip()]
        for p in parts:
            clauses.append(p)
    # expand "模块A、模块B和模块C" style enumerations of artifacts
    out = []
    for c in clauses:
        if (len(re.findall(r"(?:模块|接口|页面|组件|服务|类|脚本)", c)) >= 2
                and re.search(r"[、和及与]", c) and not re.search(r"[，,：:]", c)):
            pieces = re.split(r"[、和及与]", c)
            pieces = [x.strip() for x in pieces if len(x.strip()) >= 2]
            if len(pieces) >= 2 and all(len(x) <= 28 for x in pieces):
                out.extend(pieces)
                continue
        out.append(c)
    # drop leading filler-only overall sentence if followed by concrete items
    cleaned = []
    for c in out:
        if len(c) < 4:
            continue
        cleaned.append(c)
    return cleaned


def _pick_code_names(clause: str, index: int, used: set) -> tuple:
    m = FILE_RE.search(clause)
    rel = None
    if m:
        rel = m.group(1).replace("\\", "/").lstrip("./")
        rel = re.sub(r"[^A-Za-z0-9_./-]", "_", rel)
        if not rel.lower().endswith(".cs"):
            rel = None
        if rel and (".." in rel.split("/") or rel.startswith("/")):
            rel = None
    if not rel:
        cls_hint = None
        mc = CLASS_RE.search(clause)
        if mc:
            cls_hint = mc.group(1)
        else:
            mi = IDENT_RE.search(clause)
            if mi and mi.group(1) not in ("C", "NET", "Unity", "API", "UI", "JSON", "README", "SQL"):
                cls_hint = mi.group(1)
        name = cls_hint or ("Module%d" % index)
        name = re.sub(r"[^A-Za-z0-9_]", "", name)
        if not name or not name[0].isalpha():
            name = "Module%d" % index
        rel = "Assets/Scripts/V3/%s.cs" % name
    stem = Path(rel).stem
    cls = stem if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", stem) else "Module%d" % index
    base, n = rel, 2
    while rel.lower() in used:
        rel = base[:-3] + "_%d.cs" % n
        cls = Path(rel).stem
        n += 1
    used.add(rel.lower())
    return rel, cls


def _pick_doc_name(clause: str, index: int, used: set) -> str:
    m = re.search(r"([A-Za-z0-9_./\\-]{1,80}\.(?:md|txt))", clause)
    rel = None
    if m:
        rel = m.group(1).replace("\\", "/").lstrip("./")
        rel = re.sub(r"[^A-Za-z0-9_./-]", "_", rel)
    if not rel or ".." in rel.split("/") or rel.startswith("/"):
        low = clause.lower()
        if "readme" in low:
            rel = "README.md"
        else:
            rel = "docs/note_%d.md" % index
    base, n = rel, 2
    while rel.lower() in used:
        p = Path(base)
        rel = str(p.with_name((p.stem + "_%d" % n) + p.suffix))
        n += 1
    used.add(rel.lower())
    return rel


def _multi_signals(text: str, templates=None) -> list:
    """Explicit signs that the request needs more than one deliverable."""
    sig = []
    if len(re.findall(r"[A-Za-z_][\w.-]*\.cs\b", text)) >= 2:
        sig.append("multiple .cs files")
    for w in ("多文件", "多个文件", "多个模块", "多模块", "重构", "拆分", "模块化", "一套", "平台",
              "大工程", "整个工程", "整个项目", "整个系统", "批量", "架构升级"):
        if w in text:
            sig.append(w)
    if re.search(r"[、和及与]\s*[^，。；;\n]{0,14}(?:模块|接口|页面|组件|服务|脚本|类)", text):
        sig.append("enumerated deliverables")
    bullets = re.findall(r"(?m)^\s*(?:\d+\s*[.、)）]|[-*•·])\s*\S+", text)
    if len(bullets) >= 2:
        sig.append("multiple bullet items")
    if len(re.findall(r"[A-Za-z_][\w.-]*\.(?:md|py|ts|js|json)\b", text)) >= 2:
        sig.append("multiple named files")
    return sig


def build_workflow_plan(text: str, cfg: dict | None = None, *, matched_template: str | None = None) -> dict:
    """Deterministically decompose an engineering request into a workflow plan."""
    clauses = _split_clauses(text)
    # colon-terminated short lines are headings/overview, not deliverables
    clauses = [c for c in clauses if not (c.rstrip().endswith(("：", ":")) and len(c) <= 48)]
    max_tasks = 8
    if len(clauses) > max_tasks:
        # keep the first N-1 concrete clauses, merge the rest into the last
        clauses = clauses[: max_tasks - 1] + ["；".join(clauses[max_tasks - 1:])]
    tasks = []
    used_files: set = set()
    prev_id = None
    for i, clause in enumerate(clauses, start=1):
        kind = _task_kind(clause)
        dep = [prev_id] if (prev_id and re.search(r"(然后|然后呢|再|接着|之后|基于|调用|依赖|并写入)", clause)) else []
        if tasks and (kind == "review" or re.search(r"(上面|以上|前面|上述|之前|这些模块|这几个)", clause)):
            dep = [t["id"] for t in tasks]
        tid_base = "t%d_%s" % (i, _slug(clause, 14))
        tid = tid_base
        k = 2
        while any(t["id"] == tid for t in tasks):
            tid = tid_base[:26] + "_%d" % k
            k += 1
        title = clause.strip().strip("，,。;；")[:48] or ("任务%d" % i)
        task = {
            "id": tid, "title": title, "kind": kind,
            "role": "feature_crud" if kind in ("code_file", "html_file", "agent_edit") else ("docs_config" if kind == "doc" else "qa_test"),
            "prompt": clause.strip(), "depends_on": dep, "priority": 50,
            "verify": ["compile"] if kind == "code_file" else (
                ["write"] if kind == "doc" else (["js_syntax", "headless_render"] if kind == "html_file" else ["json"])),
        }
        if kind == "code_file":
            rel, cls = _pick_code_names(clause, i, used_files)
            task.update(target=rel, class_name=cls, namespace="PhantomWayfarer", ext=".cs", verify=["compile"])
        elif kind == "agent_edit":
            verify = ["diff"]
            if WINFORM_HINT_RE.search(clause):
                verify = ["diff", "build_wpf"]
            task.update(target=None, ext=None, verify=verify)
            src = _extract_source_root(clause)
            if src:
                task["source_root"] = src
        elif kind == "html_file":
            game = bool(GAME_RE.search(clause))
            rel = _pick_html_name(clause, i, used_files, game)
            task.update(target=rel, ext=".html", prompt=_html_task_prompt(clause, game), game=game,
                        verify=["js_syntax", "headless_render"])
        elif kind == "doc":
            rel = _pick_doc_name(clause, i, used_files)
            task.update(target=rel, ext=".md", verify=["write"])
        else:  # review
            task.update(target=None, ext=None, verify=["json"])
        tasks.append(task)
        prev_id = tid
    if not tasks:
        return {"kind": "workflow", "template": "workflow_engineering", "name": "工程任务", "request": text,
                "tasks": [], "workspace": "experiments/workflows/auto", "warnings": ["无法拆解出任务"]}
    nm = (clauses[0][:28] if clauses else "工程任务").replace("\n", " ")
    plan = {
        "kind": "workflow",
        "template": "workflow_engineering",
        "name": "工程分流 · " + nm,
        "request": text.strip(),
        "workspace": "experiments/workflows/<run>",
        "tasks": tasks,
        "stages": ["triage", "plan", "budget_reserve", "route", "implement", "verify", "report"],
        "warnings": [],
    }
    if matched_template:
        plan["note"] = "模板 %s 也匹配，但需求包含多个工程任务，按工程计划分流。" % matched_template
    srcs = [t.get("source_root") for t in tasks if t.get("source_root")]
    if isinstance(cfg, dict) and cfg.get("source_root"):
        plan["source_root"] = str(cfg["source_root"])
    elif srcs:
        plan["source_root"] = srcs[0]
    # budget feasibility (calls)
    b = (cfg or {}).get("budget") if isinstance((cfg or {}).get("budget"), dict) else {}
    max_calls = b.get("max_total_calls")
    if isinstance(max_calls, int) and len(tasks) > max_calls:
        plan["warnings"].append(
            "计划 %d 个任务，超过当前预算 max_total_calls=%d；执行会被预算拦截，请调高预算或缩减需求。" % (len(tasks), max_calls))
    return plan


def build_edit_plan(text: str, cfg: dict | None = None) -> dict:
    """Plan for a direct CLI edit on an isolated copy of an existing project.

    This is the full-capability path: the dispatcher does NOT parse, gate or
    reformat model output. It dispatches the request, watches live progress,
    then reports the file-level diff for the owning assistant to accept.
    """
    text = (text or "").strip()
    src = _extract_source_root(text)
    verify = ["diff", "build_wpf"] if WINFORM_HINT_RE.search(text) else ["diff"]
    task = {
        "id": "t1_agent_edit",
        "title": text[:48] or "现有工程改造",
        "kind": "agent_edit", "role": "feature_crud",
        "prompt": text, "depends_on": [], "priority": 50,
        "target": None, "ext": None, "verify": verify,
    }
    plan = {
        "kind": "workflow", "template": "workflow_agent_edit",
        "name": "工程分流 · 现有工程改造（CLI 全权限）",
        "request": text, "workspace": "experiments/workflows/<run>",
        "tasks": [task],
        "stages": ["triage", "plan", "isolate", "dispatch", "progress", "verify", "report"],
        "warnings": [], "edit_mode": "full_capability",
    }
    if isinstance(cfg, dict) and cfg.get("source_root"):
        plan["source_root"] = str(cfg["source_root"])
    elif src:
        plan["source_root"] = src
    return plan


def triage(text: str, cfg: dict | None = None, templates: dict | None = None) -> dict:
    """Main entry: decide template / workflow / general for a request."""
    from templates import match_request, load_templates

    text = (text or "").strip()
    if not text:
        return {"need_plugin": False, "decision": "general", "reason": "空需求", "category": "none"}
    cfg = cfg or {}
    templates = templates if templates is not None else load_templates()
    match = match_request(text, templates)
    dom = classify_domain(text)
    big = _multi_signals(text, templates)
    # Single-file HTML5 game / web page requests -> workflow plan (html_file task(s)).
    # Capability gating removed: triage decides WHERE to dispatch, never WHAT
    # the CLI is allowed to do. Non-single-file stacks fall through to a
    # full-capability agent_edit / workflow plan instead of being refused.
    if GAME_ACTION_RE.search(text) and (GAME_RE.search(text) or HTML_RE.search(text)):
        plan = build_workflow_plan(text, cfg)
        if plan.get("tasks"):
            n = len(plan["tasks"])
            return {"need_plugin": True, "decision": "workflow", "category": "engineering",
                    "reason": "HTML5 单文件需求：已生成 %d 个任务（%s），由 AgentDock 分流（CodeBuddy 开发 + 可选 DSH 审核）。" % (
                        n, "、".join(t["kind"] for t in plan["tasks"])),
                    "plan": plan, "signals": {"html": ["single_file"]}}
    if not dom["engineering"]:
        return {"need_plugin": False, "decision": "general", "category": "general",
                "reason": "非工程类需求，不需要 AgentDock；由通用助手直接处理。",
                "signals": {"non_engineering": dom["non_hits"][:6]}}
    # Full-capability policy: no tech stack, tool or output format is refused.
    # The dispatcher only routes + watches progress; the CLI does the real work.
    # Existing-project / UI / refactor requests go to the isolated-copy edit path.
    if TOP_EDIT_RE.search(text) and not big:
        plan = build_edit_plan(text, cfg)
        return {"need_plugin": True, "decision": "workflow", "category": "engineering",
                "reason": "现有工程改造/界面类需求：交给 AgentDock 在隔离副本上做全权限 CLI 执行（agent_edit），插件只负责分发、进度检测与差异验收。",
                "plan": plan, "signals": {"engineering": dom["hits"][:6], "edit": ["full_capability"]}}
    # 1) matched fixed template, but only when the request is a single deliverable
    if match.get("matched"):
        tid = match["template_id"]
        tpl = templates.get(tid) or {}
        if tpl.get("reserved"):
            return {"need_plugin": False, "decision": "general", "category": "engineering",
                    "reason": "匹配到的模板 %s 是预留模板，暂无运行器。" % tid, "matched_template": tid}
        if not big:
            return {"need_plugin": True, "decision": "template", "category": "engineering",
                    "reason": "单文件任务命中本地模板 %s。" % tid, "template_id": tid,
                    "match": match, "signals": {"engineering": dom["hits"][:6]}}
        plan = build_workflow_plan(text, cfg, matched_template=tid)
        return {"need_plugin": True, "decision": "workflow", "category": "engineering",
                "reason": "工程类需求（信号：%s），拆解为 %d 个任务，由 AgentDock 分流调度。" % ("、".join(big[:3]), len(plan["tasks"])),
                "plan": plan, "signals": {"engineering": dom["hits"][:6], "big": big[:4]}}
    # 2) generic engineering request -> workflow plan draft
    plan = build_workflow_plan(text, cfg)
    if plan.get("tasks"):
        return {"need_plugin": True, "decision": "workflow", "category": "engineering",
                "reason": "工程类需求（未命中单文件模板），生成 %d 个任务的工程计划草案。" % len(plan["tasks"]),
                "plan": plan, "signals": {"engineering": dom["hits"][:6], "big": big[:4]}}
    return {"need_plugin": False, "decision": "general", "category": "general",
            "reason": "未能从需求中拆出可执行任务；由通用助手澄清或直接处理。",
            "signals": {"engineering": dom["hits"][:6]}}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="AgentDock triage: decide whether/how to use AgentDock")
    ap.add_argument("text", nargs="?", help="user request")
    ap.add_argument("--request", type=Path, help="read request from file")
    ap.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = ap.parse_args(argv)
    text = args.text or ""
    if args.request:
        text = args.request.read_text(encoding="utf-8-sig")
    from settings import load_config
    try:
        cfg = load_config(ROOT)
    except Exception:
        cfg = {}
    res = triage(text, cfg)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print("decision:", res["decision"], "| need_plugin:", res["need_plugin"], "|", res.get("reason"))
        plan = res.get("plan")
        if plan:
            print("任务数:", len(plan["tasks"]))
            for t in plan["tasks"]:
                print(" -", t["id"], "|", t["kind"], "|", t["role"], "|", t.get("target") or "-", "|", t["title"][:40])
            for w in plan.get("warnings", []):
                print(" 警告:", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
