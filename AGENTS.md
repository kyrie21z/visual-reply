# visual-reply Agent & Engineering Governance

## Mandatory Delivery Workflow

All changes to `visual-reply` MUST follow the strict **1 Issue -> 1 Worktree/Branch -> 1 PR -> CI Green -> Merge** workflow:

1. **Issue First**: Create or reference a dedicated GitHub Issue in `kyrie21z/visual-reply` before making code or documentation changes.
2. **Isolated Worktree & Branch**: Create a dedicated git worktree and feature/fix/chore branch from the latest `origin/main` (e.g., `feat/issue-<N>-<slug>`, `fix/issue-<N>-<slug>`, `chore/issue-<N>-<slug>`).
3. **No Dirty Root Checkout**:
   - **NEVER** leave uncommitted edits, stashed hotfixes, or unmerged feature branches on the root checkout when closing out a task.
   - **NEVER** hot-restart the local `18765` service (`visual-reply.service`) from a dirty working tree or unmerged branch as final delivery.
   - **NEVER** push directly to `main` (enforced alongside GitHub `main` branch protection).
4. **Verification Before PR**:
   - Run the full regression suite locally (`python3 scripts/test_visual_reply.py`) and verify 0 failures.
   - For multi-file UI, state-machine, security/sandbox, or protocol changes, run an independent blank-context review (e.g. Codex) before merge.
5. **Ready PR & Auto-Merge on Green CI**:
   - Open a **Ready for review (non-Draft)** PR targeting `main` and link the Issue (`Closes #<N>`).
   - Once GitHub Actions CI is fully green, merge directly into `main` without leaving stale open PRs.
6. **Clean Closeout**:
   - Remove the temporary worktree and delete the merged local branch.
   - Fast-forward the root checkout on a clean `main` (`git pull --ff-only origin main`), confirm `git status -sb` is clean, and then perform a lossless restart of `visual-reply.service` if runtime code changed.

## Repository Quality & Privacy Guardrails

- Keep `visual-reply` open-source safe: no hardcoded personal paths, credentials, internal tokens, or private data in code, tests, or docs.
- Keep `SKILL.md` frontmatter concise (`<= 200` chars) without `MANDATORY`/`MUST` keywords.
- Maintain zero external runtime dependencies beyond Python 3 stdlib (Node.js is used in test harnesses for JS syntax/unit checks).
