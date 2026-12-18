#!/usr/bin/env python3
"""User-approved opt-in lifecycle hook installer for anti-slop-editor (stdlib only).

Safety guarantees:
  1. Never installs or modifies hooks silently.
  2. In interactive terminals, prompts `[y/N]` after displaying exact hook scope, target path,
     and resolved command lines.
  3. In non-interactive shells (including AI agent tool calls), refuses to write unless
     `--approve` is passed explicitly AFTER obtaining user confirmation (or `--dry-run` is used).
  4. Merges only the `"anti-slop-guard"` entry into an existing `hooks.json`, creates a `.bak`
     backup before modifying existing files, and supports clean `--uninstall`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
from typing import Any

HOOK_KEY = "anti-slop-guard"
SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPTS_DIR.parent
RUNNER_PATH = (SKILL_DIR / "hooks" / "hook_runner.py").resolve()


def _quote_path(p: str) -> str:
    return f'"{p}"'


def build_hook_entry(
    python_exe: str,
    runner_path: Path,
    enabled: bool = True,
) -> dict[str, Any]:
    """Build a valid Antigravity `hooks.json` entry for `anti-slop-guard`."""
    py_cmd = _quote_path(python_exe) if (" " in python_exe or "\\" in python_exe or "/" in python_exe) else python_exe
    runner_posix = runner_path.resolve().as_posix()
    base = f'{py_cmd} "{runner_posix}"'
    return {
        "enabled": enabled,
        "PostToolUse": [
            {
                "matcher": "write_file|edit_file",
                "hooks": [
                    {
                        "type": "command",
                        "command": f"{base} PostToolUse",
                        "timeout": 10,
                    }
                ],
            }
        ],
        "PreToolUse": [
            {
                "matcher": "run_command",
                "hooks": [
                    {
                        "type": "command",
                        "command": f"{base} PreToolUse",
                        "timeout": 15,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": f"{base} Stop",
                "timeout": 15,
            }
        ],
    }


def _load_existing(target: Path) -> dict[str, Any]:
    if not target.exists():
        return {}
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Existing {target} must contain a JSON object at top level.")
    return data


def _format_consent_summary(
    action: str,
    target: Path,
    entry: dict[str, Any] | None,
    exists: bool,
) -> str:
    lines = [
        f"=== anti-slop-editor Hook {action.upper()} Preview ===",
        f"Target file : {target} ({'merge into existing + .bak backup' if exists else 'create new file'})",
        f"Hook key    : {HOOK_KEY}",
    ]
    if action == "install" and entry is not None:
        lines.extend([
            f"Enabled     : {entry['enabled']}",
            "Scope       :",
            "  1. PostToolUse (write_file|edit_file): tracks edited prose/doc files only (never edits files).",
            "  2. PreToolUse  (run_command): checks staged/dirty files ONLY on `git commit`/`git push` for PII/leaks.",
            "  3. Stop        : checks dirty prose/doc files for hard defects (tool syntax, U+FFFD, invisible Unicode) only.",
            "Exclusions  : respects `.antislopignore` and skips test fixtures by default; never blocks on style rules.",
            "",
            json.dumps({HOOK_KEY: entry}, ensure_ascii=False, indent=2),
        ])
    else:
        lines.append("Action      : Remove only the `anti-slop-guard` key; preserve all other hook entries.")
    return "\n".join(lines)


def _require_consent(prompt: str, approved: bool) -> bool:
    if approved:
        return True
    if not sys.stdin.isatty():
        print(
            "ERROR: Explicit user approval required before modifying hooks.json.\n"
            "Run with `--dry-run` to show the exact preview to the user, then re-run with `--approve` "
            "only after the user confirms.",
            file=sys.stderr,
        )
        return False
    try:
        answer = input(f"{prompt} [y/N]: ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="install_hooks.py",
        description="User-approved opt-in lifecycle hook installer for anti-slop-editor.",
    )
    p.add_argument(
        "--target",
        default=".agents/hooks.json",
        help="Destination hooks.json path (default: project-local .agents/hooks.json).",
    )
    p.add_argument(
        "--python",
        default=sys.executable,
        help="Python executable to embed in hook commands (default: current Python interpreter).",
    )
    p.add_argument(
        "--disabled",
        action="store_true",
        help="Write the hook configuration with `enabled: false` so it stays inactive until enabled.",
    )
    p.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove only `anti-slop-guard` from the target hooks.json.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview exact changes without writing any files.",
    )
    p.add_argument(
        "--approve",
        action="store_true",
        help="Confirm installation/uninstallation after explicit user approval in non-interactive shells.",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON result.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    target = Path(args.target).expanduser().resolve()
    action = "uninstall" if args.uninstall else "install"

    if action == "install" and not RUNNER_PATH.is_file():
        print(f"ERROR: Hook runner not found at {RUNNER_PATH}", file=sys.stderr)
        return 1

    try:
        existing = _load_existing(target)
    except Exception as exc:
        print(f"ERROR: Could not parse existing {target}: {exc}", file=sys.stderr)
        return 1

    entry = None if action == "uninstall" else build_hook_entry(
        python_exe=args.python,
        runner_path=RUNNER_PATH,
        enabled=not args.disabled,
    )

    if args.dry_run:
        if args.json:
            payload = {
                "status": "dry_run",
                "action": action,
                "target": str(target),
                "hook_key": HOOK_KEY,
                "exists": target.exists(),
                "entry": entry,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(_format_consent_summary(action, target, entry, target.exists()))
        return 0

    if not args.json:
        print(_format_consent_summary(action, target, entry, target.exists()))

    prompt = (
        f"Remove '{HOOK_KEY}' from {target}?"
        if action == "uninstall"
        else f"Install '{HOOK_KEY}' hooks into {target}?"
    )
    if not _require_consent(prompt, approved=args.approve):
        if args.json:
            print(json.dumps({"status": "aborted", "reason": "user_approval_required", "target": str(target)}))
        else:
            print("Aborted — no files were modified.")
        return 2

    backup_path: str | None = None
    if target.exists():
        bak = target.with_suffix(target.suffix + ".bak")
        shutil.copy2(target, bak)
        backup_path = str(bak)

    updated = dict(existing)
    if action == "uninstall":
        existed_key = HOOK_KEY in updated
        updated.pop(HOOK_KEY, None)
        if not target.exists() or not existed_key:
            result = {
                "status": "noop",
                "action": action,
                "target": str(target),
                "message": f"'{HOOK_KEY}' was not present in {target}.",
            }
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result["message"])
            return 0
    else:
        updated[HOOK_KEY] = entry

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    result = {
        "status": "ok",
        "action": action,
        "target": str(target),
        "hook_key": HOOK_KEY,
        "backup": backup_path,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        msg = f"Successfully completed hook {action} -> {target}"
        if backup_path:
            msg += f" (backup: {backup_path})"
        print(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
