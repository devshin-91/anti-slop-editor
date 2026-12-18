# Optional Lifecycle Hooks & Cross-Environment Consent Protocol

`anti-slop-editor` separates **prose editing** (invoked explicitly via `SKILL.md` and `slop_engine.py`)
from **hard safety/hygiene guards** that benefit from lifecycle hooks. Hooks are **strictly opt-in**
and must never be installed or activated without explicit user approval.

---

## 1. What Belongs in Hooks vs. On-Demand CLI

| Layer | Hook Event | Responsibility | Why Hook / Why Not |
| :--- | :--- | :--- | :--- |
| **Dirty prose tracker** | `PostToolUse` (`write_file\|edit_file`) | Records edited `.md`/`.txt`/`.html`/`.tex`/`.rst` paths in per-conversation state (`<50 ms`). | Fast tracking without modifying user files or blocking the loop. |
| **Commit / push leak gate** | `PreToolUse` (`run_command`) | Runs `slop_engine.py guard` **only** when `git commit` or `git push` is detected; blocks (`decision: "deny"`) on confirmed PII/local paths, `<invoke>` tags, `U+FFFD`, or invisible Unicode. | Prevents accidental leaks even if the agent skips manual `guard` checks. |
| **Hard-defect safety net** | `Stop` (`NO_TOOL_CALL` only) | Checks dirty prose files for **hard defects only** (leaked tool syntax, `U+FFFD`, BiDi/Tag/zero-width invisible Unicode). Requests at most 1 continuation (`continuationActive` guard). | Catches invisible corruption without false-blocking on style opinions. |
| **Prose style & rewrites** | *Not hooked* | Run `slop_engine.py scan` / `verify` / `diff-report` on demand. | Style heuristics (`FP-EMDASH`, `KO-TR-01`, rhythm) need editorial judgment and genre context; auto-blocking or auto-rewriting breaks valid technical, creative, or bilingual prose. |

---

## 2. User-Approved Installation Protocol (Required Across All Environments)

When installing `anti-slop-editor` in a new workspace, machine, or agent runtime (Antigravity, Claude Code, Codex, or custom CLI):

1. **Never install or merge `hooks.json` silently.** Copying `skill/anti-slop-editor/` installs only the skill and CLI scripts; `hooks/hooks.template.json` defaults to `"enabled": false` and is not auto-loaded.
2. **Preview first (`--dry-run`):**
   ```bash
   python skill/anti-slop-editor/scripts/install_hooks.py --target .agents/hooks.json --dry-run
   ```
3. **Request explicit user confirmation:** Show the user the target `hooks.json` path (project-local `.agents/hooks.json` preferred over global `~/.gemini/config/hooks.json`), the 3 hook triggers (`PostToolUse`, `PreToolUse` on `git commit`/`git push`, `Stop`), and what is excluded.
4. **Install only after approval:**
   - Interactive terminal: run without `--approve` and confirm `[y/N]`.
   - Agent / non-interactive shell: pass `--approve` **only after** the user explicitly approves in chat.
   ```bash
   python skill/anti-slop-editor/scripts/install_hooks.py --target .agents/hooks.json --approve
   ```
   Existing `hooks.json` entries are preserved intact and backed up to `hooks.json.bak`.
5. **Clean removal at any time:**
   ```bash
   python skill/anti-slop-editor/scripts/install_hooks.py --target .agents/hooks.json --uninstall --approve
   ```

---

## 3. Exclusions (`.antislopignore`) & Other Runtimes

- **`.antislopignore`:** Place glob patterns (one per line, `#` for comments) at the project root to skip intentional fixtures (e.g., `docs/dogfood_diff_report.md`, `fixtures/*.md`). Common test files (`*test_*.py`, `*_test.py`, `*/tests/*`, `*/evals/*`) are excluded by default unless `ANTI_SLOP_STRICT_TESTS=1` is set.
- **Optional `Stop` language enforcement (`ANTI_SLOP_EXPECTED_LANG`):** Set `ANTI_SLOP_EXPECTED_LANG=ko` (or `en`, `ja`, `zh-cn`, `zh-tw`, etc.) in the hook environment to also have `Stop` catch wrong-language prose lines in edited documents; leave unset in multilingual workspaces.
- **Non-Antigravity environments:** If the host tool uses another hook config (for example, a Git `.git/hooks/pre-commit` script or another agent's settings JSON), follow the exact same opt-in consent step before writing any hook file: preview the exact command (`python <skill_dir>/scripts/slop_engine.py guard <staged_files>`), ask the user for approval, and keep prose rewriting manual.
