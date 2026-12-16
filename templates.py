"""Local template library: keyword/synonym matching, optional DSH fallback classifier."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "templates"


def load_templates(tdir=None):
    tdir = Path(tdir or TEMPLATE_DIR)
    out = {}
    if not tdir.is_dir():
        return out
    for p in sorted(tdir.glob("*.json")):
        try:
            t = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(t, dict) or not t.get("id"):
            continue
        spec_file = t.get("spec_file")
        if spec_file:
            sp = tdir / spec_file
            if sp.is_file():
                t["spec"] = sp.read_text(encoding="utf-8")
        out[t["id"]] = t
    return out


def _expand(text, tpl):
    low = text.lower()
    for key, vals in (tpl.get("synonyms") or {}).items():
        if str(key).lower() in low:
            low += " " + " ".join(str(v).lower() for v in vals)
    return low


def score_template(text, tpl):
    low = _expand(text, tpl)
    score = 0
    hits = []
    for kw in tpl.get("keywords", []):
        k = str(kw).lower()
        if k and k in low:
            score += max(1, len(k))
            hits.append(kw)
    for kw in tpl.get("exclude_keywords", []):
        k = str(kw).lower()
        if k and k in low:
            score -= max(2, len(k))
    return score, hits


def match_request(text, templates=None, threshold=3):
    """Level 1/2: purely local keyword + synonym matching. No model calls."""
    templates = templates if templates is not None else load_templates()
    scores = {}
    hits = {}
    for tid, t in templates.items():
        scores[tid], hits[tid] = score_template(text, t)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    best, bscore = ranked[0] if ranked else (None, 0)
    second = ranked[1][1] if len(ranked) > 1 else 0
    if not best or bscore < threshold:
        return {"matched": False, "reason": "no template reached local threshold", "scores": scores}
    tied = [k for k, v in ranked if v == bscore]
    if len(tied) > 1:
        return {"matched": False, "reason": "tie: " + ", ".join(tied), "scores": scores}
    return {"matched": True, "template_id": best, "score": bscore, "second": second,
            "scores": scores, "hits": hits[best]}


def extract_json(text):
    if not isinstance(text, str):
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.S | re.I)
    if m:
        s = m.group(1).strip()
    try:
        return json.loads(s)
    except ValueError:
        pass
    a, b = s.find("{"), s.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(s[a:b + 1])
        except ValueError:
            return None
    return None


def classify_with_dsh(text, gateway, folder, templates=None, task="classify"):
    """Level 3 fallback: DSH selects a template id. Consumes gateway budget."""
    templates = templates if templates is not None else load_templates()
    catalog = "\n".join("- %s: %s" % (tid, t.get("name", "")) for tid, t in templates.items())
    prompt = ("你是任务分类器。根据用户需求，从下列模板中选择唯一匹配的模板 ID；无法确定时 template_id 返回 null。\n"
              "只返回严格 JSON，不要解释：{\"template_id\": \"<id 或 null>\", \"params\": {}}\n"
              "模板列表：\n" + catalog + "\n用户需求：" + text)
    rec = gateway.call("dsh", prompt, Path(folder), lean=True, role="docs_config", task=task)
    if rec.get("kind") != "candidate":
        return {"matched": False, "reason": "classifier returned %s" % rec.get("kind"), "receipt": rec}
    data = extract_json(rec.get("answer", ""))
    tid = data.get("template_id") if isinstance(data, dict) else None
    if tid in templates:
        return {"matched": True, "template_id": tid, "source": "dsh_classifier",
                "params": data.get("params") if isinstance(data.get("params"), dict) else {},
                "receipt": rec}
    return {"matched": False, "reason": "classifier returned invalid template id", "receipt": rec}
