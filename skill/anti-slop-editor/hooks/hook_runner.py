#!/usr/bin/env python3
"""Optional Antigravity lifecycle hook runner for anti-slop-editor (stdlib only).

Enforces strictly deterministic, low-false-positive hygiene & leak guards:
  - PostToolUse (write_file|edit_file): Tracks edited prose/doc files in per-conversation
    dirty state (<50ms). Never auto-rewrites user files.
  - PreToolUse (run_command): Inspects staged/dirty files ONLY on `git commit` / `git push`
    and denies with exit 0 + {"decision": "deny"} if confirmed PII, local paths, leaked
    tool syntax, U+FFFD corruption, or BiDi/Tag invisible Unicode are found.
  - Stop: Checks dirty prose/doc files on normal turn completion (`NO_TOOL_CALL`) for hard
    defects only (leaked tool syntax, U+FFFD, invisible/BiDi/Tag Unicode) and requests one
    continuation pass (`{"decision": "continue"}`). Respects `continuationActive` and
    never blocks on subjective style rules.

Input/Output follows the Antigravity camelCase protojson hook contract (stdin -> stdout).
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

# Ensure UTF-8 I/O on Windows consoles/pipes
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

HOOK_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = HOOK_DIR.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import slop_engine as se  # noqa: E402

PROSE_EXTENSIONS = {".md", ".markdown", ".txt", ".html", ".tex", ".rst"}
DEFAULT_TEST_EXCLUDES = (
    "*test_*.py",
    "*_test.py",
    "*/tests/*",
    "*/test/*",
    "*/evals/*",
)
GIT_SHIP_RE = re.compile(
    r'\bgit(?:\s+(?:-[Cc]\s+(?:"[^"]+"|\'[^\']+\'|\S+)|--git-dir=\S+|--work-tree=\S+|--no-pager))*\s+(?:commit|push)\b',
    re.IGNORECASE,
)


def _state_dir(payload: dict[str, Any]) -> Path:
    plugin_data = os.environ.get("PLUGIN_DATA")
    artifact_dir = payload.get("artifactDirectoryPath")
    if plugin_data:
        base = Path(plugin_data) / "anti-slop-hooks"
    elif isinstance(artifact_dir, str) and artifact_dir.strip():
        base = Path(artifact_dir.strip()) / "scratch" / "anti-slop-hooks"
    else:
        base = Path.home() / ".cache" / "anti-slop-editor" / "hooks"
    conv_id = str(payload.get("conversationId") or "default")
    conv_hash = hashlib.sha1(conv_id.encode("utf-8")).hexdigest()[:12]
    d = base / conv_hash
    d.mkdir(parents=True, exist_ok=True)
    return d


def _dirty_file_path(payload: dict[str, Any]) -> Path:
    return _state_dir(payload) / "dirty_files.json"


def _load_dirty(payload: dict[str, Any]) -> list[str]:
    fp = _dirty_file_path(payload)
    if not fp.exists():
        return []
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if isinstance(x, str)]
    except Exception:
        return []
    return []


def _save_dirty(payload: dict[str, Any], paths: list[str]) -> None:
    fp = _dirty_file_path(payload)
    deduped = list(dict.fromkeys(paths))
    fp.write_text(json.dumps(deduped, ensure_ascii=False, indent=2), encoding="utf-8")


def _resolve_base_dir(payload: dict[str, Any]) -> Path:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd.strip())
    ws = payload.get("workspacePaths") or []
    if isinstance(ws, list) and ws and isinstance(ws[0], str) and ws[0].strip():
        return Path(ws[0].strip())
    return Path.cwd()


def _extract_edited_path(tool_call: dict[str, Any], payload: dict[str, Any]) -> Path | None:
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        return None
    base_dir = _resolve_base_dir(payload)
    for key in ("Path", "TargetFile", "path", "file_path"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            p = Path(val.strip())
            if not p.is_absolute():
                p = base_dir / p
            return p.resolve()
    return None


def _extract_command_line(tool_call: dict[str, Any]) -> str:
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        return ""
    for key in ("CommandLine", "command", "cmd"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _resolve_git_dir(base_dir: Path, cmd_line: str) -> Path:
    git_dir = base_dir
    m_cd = re.search(r'\bgit\s+-C\s+(?:"([^"]+)"|\'([^\']+)\'|([^\s]+))', cmd_line)
    if m_cd:
        raw_dir = m_cd.group(1) or m_cd.group(2) or m_cd.group(3)
        cand = Path(raw_dir)
        git_dir = cand if cand.is_absolute() else (base_dir / cand)
    return git_dir


def _load_ignore_patterns(base_dir: Path, payload: dict[str, Any], extra_dir: Path | None = None) -> tuple[str, ...]:
    patterns: list[str] = []
    if os.environ.get("ANTI_SLOP_STRICT_TESTS") != "1":
        patterns.extend(DEFAULT_TEST_EXCLUDES)

    candidates = [base_dir / ".antislopignore"]
    if extra_dir is not None:
        extra_ignore = extra_dir / ".antislopignore"
        if extra_ignore not in candidates:
            candidates.append(extra_ignore)
    ws = payload.get("workspacePaths") or []
    if isinstance(ws, list) and ws and isinstance(ws[0], str):
        ws_ignore = Path(ws[0]) / ".antislopignore"
        if ws_ignore not in candidates:
            candidates.append(ws_ignore)

    for cfg in candidates:
        if cfg.is_file():
            for raw_ln in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = raw_ln.strip()
                if ln and not ln.startswith("#"):
                    patterns.append(ln)
    return tuple(dict.fromkeys(patterns))


def _is_ignored(path: Path, patterns: tuple[str, ...]) -> bool:
    posix = path.resolve().as_posix()
    return any(fnmatch.fnmatch(posix, g) or fnmatch.fnmatch(path.name, g) for g in patterns)


def _git_files_for_ship(base_dir: Path, cmd_line: str) -> list[Path]:
    """Collect staged files (on commit) or unpushed files (on push) inside git repos."""
    git_dir = _resolve_git_dir(base_dir, cmd_line)

    if not git_dir.exists():
        return []

    def _run_git(args: list[str]) -> list[Path]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(git_dir), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
            )
            if proc.returncode != 0:
                return []
            out: list[Path] = []
            for ln in proc.stdout.splitlines():
                s = ln.strip()
                if s:
                    p = (git_dir / s).resolve()
                    if p.is_file():
                        out.append(p)
            return out
        except Exception:
            return []

    files = _run_git(["diff", "--cached", "--name-only", "--diff-filter=ACMR"])
    if not files and re.search(r"\bpush\b", cmd_line, re.IGNORECASE):
        files = _run_git(["diff", "--name-only", "--diff-filter=ACMR", "@{u}..HEAD"])
    return files


def handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("error"):
        return {}
    tc = payload.get("toolCall") or {}
    target = _extract_edited_path(tc, payload)
    if target and target.suffix.lower() in PROSE_EXTENSIONS and target.is_file():
        dirty = _load_dirty(payload)
        dirty.append(str(target))
        _save_dirty(payload, dirty)
    return {}


def handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    cmd_line = _extract_command_line(tc)
    if not cmd_line or not GIT_SHIP_RE.search(cmd_line):
        return {"decision": "allow"}

    base_dir = _resolve_base_dir(payload)
    git_dir = _resolve_git_dir(base_dir, cmd_line)
    ignore_patterns = _load_ignore_patterns(base_dir, payload, extra_dir=git_dir)

    targets: list[Path] = _git_files_for_ship(base_dir, cmd_line)
    for d in _load_dirty(payload):
        p = Path(d)
        if p.is_file() and p not in targets:
            targets.append(p)

    targets = [p for p in targets if not _is_ignored(p, ignore_patterns)]
    if not targets:
        return {"decision": "allow"}

    res = se.run_guard(
        targets=targets,
        excludes=ignore_patterns,
        check_script_mix=False,
        fail_on_pii=True,
    )
    if res["overall"] != "FAIL":
        return {"decision": "allow"}

    reasons: list[str] = []
    for item in res["text_issues"][:4]:
        kinds = [k for k in ("tool_syntax", "placeholders", "replacement_chars", "invisible_unicode") if item.get(k)]
        reasons.append(f"{Path(item['file']).name} ({', '.join(kinds)})")
    for item in res["pii_findings"][:4]:
        reasons.append(f"{Path(item['file']).name} (PII: {', '.join(item['hits'].keys())})")
    for item in res["meta_findings"][:4]:
        if item.get("fail"):
            reasons.append(f"{Path(item['file']).name} (metadata PII)")

    detail = "; ".join(reasons) or "pre-delivery hygiene violation"
    return {
        "decision": "deny",
        "reason": (
            f"anti-slop-guard blocked git commit/push: {detail}. "
            "Fix the leak(s), run `slop_engine.py guard`, or add intentional fixtures to `.antislopignore`."
        ),
    }


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    term_reason = str(payload.get("terminationReason") or "")
    cont_active = bool(payload.get("continuationActive", False))
    exec_num = int(payload.get("executionNum") or 0)

    if cont_active or exec_num >= 2:
        return {"decision": "allow"}
    if term_reason and term_reason != "NO_TOOL_CALL":
        return {"decision": "allow"}

    dirty_strs = _load_dirty(payload)
    if not dirty_strs:
        return {"decision": "allow"}

    base_dir = _resolve_base_dir(payload)
    ignore_patterns = _load_ignore_patterns(base_dir, payload)

    expected_lang = os.environ.get("ANTI_SLOP_EXPECTED_LANG", "").strip() or None
    if expected_lang and expected_lang not in se.GUARD_LANGS:
        expected_lang = None

    problems: list[str] = []
    remaining_dirty: list[str] = []
    for s in dirty_strs:
        p = Path(s)
        if not p.is_file() or p.suffix.lower() not in PROSE_EXTENSIONS:
            continue
        if _is_ignored(p, ignore_patterns):
            continue
        txt = se._decode_unicode_bytes(p.read_bytes())
        hyg = se.check_delivery_hygiene(txt, check_script_mix=False, expected_lang=expected_lang)
        uni = se.detect_invisible_unicode(txt)

        # Hard defects ONLY on Stop (never block on subjective style heuristics or draft TODOs)
        hard_kinds: list[str] = []
        if hyg["tool_syntax"]:
            hard_kinds.append(f"leaked tool syntax ({len(hyg['tool_syntax'])})")
        if uni["replacement_chars"] > 0:
            hard_kinds.append(f"U+FFFD encoding corruption ({uni['replacement_chars']})")
        if uni["total"] > 0:
            codes = ", ".join(sorted(uni["counts"].keys())[:5])
            hard_kinds.append(f"invisible Unicode ({codes})")
        if expected_lang and hyg["wrong_language"]:
            hard_kinds.append(f"wrong language (expected {expected_lang}, {len(hyg['wrong_language'])} line(s))")

        if hard_kinds:
            problems.append(f"{p.name}: {', '.join(hard_kinds)}")
            remaining_dirty.append(str(p))

    _save_dirty(payload, remaining_dirty)
    if problems:
        return {
            "decision": "continue",
            "reason": (
                "anti-slop-guard detected hard hygiene defects in edited document(s): "
                + "; ".join(problems[:5])
                + ". Clean them (e.g., `slop_engine.py clean-unicode`) before concluding."
            ),
        }
    return {"decision": "allow"}


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    event = args[0] if args else "unknown"
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    if event == "PostToolUse":
        out = handle_post_tool_use(payload)
    elif event == "PreToolUse":
        out = handle_pre_tool_use(payload)
    elif event == "Stop":
        out = handle_stop(payload)
    else:
        out = {}

    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
