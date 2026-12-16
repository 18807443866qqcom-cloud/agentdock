"""Path-safe writes for generated artifacts.

Only relative targets inside a dedicated workspace under <repo>/experiments/ are
accepted. Absolute paths, '..', drive letters, symlinks/junctions and protected
source trees are rejected. The target must also match the explicit allowlist.
"""
import hashlib
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Optional extra protected trees (e.g. your own Unity project). Configure with
# AGENTDOCK_PROTECTED_ROOTS as an os.pathsep-separated list of absolute paths.
PROTECTED_ROOTS = [
    Path(p) for p in os.environ.get("AGENTDOCK_PROTECTED_ROOTS", "").split(os.pathsep) if p
]


class BoundaryError(ValueError):
    pass


def _is_under(path, root):
    try:
        p = Path(os.path.normcase(str(Path(path).resolve())))
        r = Path(os.path.normcase(str(Path(root).resolve())))
        return p == r or r in p.parents
    except OSError:
        return False


def _is_link(p):
    p = Path(p)
    try:
        if p.is_symlink():
            return True
        if hasattr(p, "is_junction") and p.is_junction():
            return True
    except OSError:
        return True
    return False


def ensure_workspace(path, root=None):
    """Validate an isolated workspace directory (may not exist yet)."""
    base = (Path(root or ROOT) / "experiments").resolve()
    ws = Path(path).resolve()
    for protected in PROTECTED_ROOTS:
        if _is_under(ws, protected) or _is_under(protected, ws):
            raise BoundaryError("workspace overlaps protected source: %s" % protected)
    if not _is_under(ws, base) or ws == base:
        raise BoundaryError("workspace must live under %s" % base)
    # reject links in the existing part of the chain between base and ws
    cur = base
    for part in ws.relative_to(base).parts:
        cur = cur / part
        if cur.exists() and _is_link(cur):
            raise BoundaryError("symlink/junction in workspace path: %s" % cur)
    return ws


def validate_target(workspace, rel, allowed_ext=(".cs",), allowlist=None):
    ws = Path(workspace).resolve()
    if not isinstance(rel, str) or not rel:
        raise BoundaryError("empty target path")
    relp = Path(rel)
    if relp.is_absolute() or rel.startswith(("/", "\\")) or ":" in rel or ".." in relp.parts:
        raise BoundaryError("target path must be relative and stay inside workspace: %r" % rel)
    cur = ws
    for part in relp.parts:
        cur = cur / part
        if cur.exists() and _is_link(cur):
            raise BoundaryError("symlink/junction in target path: %s" % cur)
    target = (ws / relp).resolve()
    if not _is_under(target, ws) or target == ws:
        raise BoundaryError("target escapes workspace: %r" % rel)
    if target.suffix.lower() not in tuple(allowed_ext):
        raise BoundaryError("extension not allowed: %s" % target.suffix)
    if allowlist is not None:
        allowed = {Path(a).as_posix() for a in allowlist}
        if relp.as_posix() not in allowed:
            raise BoundaryError("target not in allowlist: %s" % relp.as_posix())
    return target


def write_text_safe(workspace, rel, text, *, allowlist=None, allowed_ext=(".cs",),
                    max_bytes=64 * 1024, encoding="utf-8"):
    if not isinstance(text, str):
        raise BoundaryError("content must be text")
    data = text.encode(encoding)
    if len(data) > max_bytes:
        raise BoundaryError("content too large: %d bytes > %d" % (len(data), max_bytes))
    ws = Path(workspace).resolve()
    target = validate_target(ws, rel, allowed_ext=allowed_ext, allowlist=allowlist)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return {"path": Path(rel).as_posix(), "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data)}
