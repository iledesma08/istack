---
name: autonomous-model-routing
description: Route non-trivial coding, architecture, debugging, testing, review, scouting, docs, DevOps, or video work across providers via delegate_task.
---

# Autonomous Model Routing

- **Video production (`TASK-VIDEO-*`):** read [`references/video.md`](references/video.md) before dispatching. Video rows override generic docs/impl; pipeline bugs stay on `TASK-DEBUG`, PR reviews on `TASK-REVIEW`.

## Rules

- **Picking the model:** each task row names a role, never a model. Before each dispatch run the row's `Route` with the script next to this file:

  ```sh
  node <this skill's folder>/route.mjs <role> [--not <vendor>] [--needs image,video,audio]
  ```

  It prints `delegate_task` targets, effort included, in the order to try them. Take the first and state which model ran. Do not swap in a model from memory.
- **If the script fails:** say so, call `orchestrator_capabilities`, and use the newest Claude Sonnet or Gemini Neon it lists.
- **OpenCode limits:** T3 Code reports paid OpenCode Go quota (`go_rolling`, `go_weekly`, `go_monthly`), so the script skips paid `opencode-go/*` when Go is spent. It reports no daily free limit: on `Free usage limit reached` or `OpenCode Go is active`, skip the DeepSeek and Muse Ember `*-free` targets until reset (their paid `opencode-go/*` versions and `opencode/iceman-free` stay usable). A single transient `429` is not exhaustion.
- **DeepSeek peak** (double price; Mon-Fri 01:00-04:00 and 06:00-10:00 UTC): of the two DeepSeek targets, the script puts `opencode-go/deepseek-v4.1-flash` ahead off-peak and `opencode/deepseek-v4.1-flash-free` ahead on-peak. On inputs near the free model's 200K ctx limit, pick Go instead.
- **Claude caps & reservation:** `policy.json` caps `claude-sonnet` at `medium` (`opus` `low` beats its `high` at equal cost) and reserves `claude-opus` for `complex` and `hardest`. Prefer `claudeAgent` over `antigravity/claude-*`.
- **Claude safeguards:** add `--not anthropic` for offensive security, binary analysis, biology, LLM pretraining, and research in cryptography, number theory or complexity; Claude re-runs flagged requests on an older model. Secure coding, source-level vulnerability review and routine crypto engineering follow the row as written.
- **Allowlist:** dispatch only the script's targets and the models named in this skill. `route.mjs --proposals` lists other families that would earn a place; suggest them, never use them unasked.
- **Model limits & manual rules:**
  - Scans over 1M ctx: split the input across several `scout` workers, each within its model's limit, then merge their findings.
  - `ccad/qwen4-35b`: free UNC academic service, 512K ctx, no SLA; non-commercial work only.
  - `codex/gpt-6.3-astra`: verify its factual and external claims (AA-Omniscience 64%).
  - `agentrouter/deepseek-v4.1-flash`: fallback lane in `policy.json` (`low|medium|high` only).
- Use the effort the script prints. Raise it to `max` or `persistent` only when explicitly requested on `TASK-DEEP`.

## Task Routing & Required Skills

| Task | Trigger | Route | Coord Skills | Child Skills (inject `SKILL.md` path) |
| :--- | :--- | :--- | :--- | :--- |
| `TASK-ARCH` | Schema, API, contract, design | `complex` | `brainstorming`, `grilling`, `writing-plans` | `codebase-design` (+ `improve-codebase-architecture` / `domain-modeling` / `prototype` if needed) |
| `TASK-DEBUG` | Bug, flake, race, root cause | `complex` | Gather repro/error only | `systematic-debugging`, `verification-before-completion` (+ `test-driven-development` if fixing) |
| `TASK-IMPL-HEAVY` | Multi-file feature or refactor | `complex` | `writing-plans` / SDD, `using-git-worktrees`, `requesting-code-review` | `test-driven-development`, `codebase-design`, `verification-before-completion` |
| `TASK-IMPL-MECH` | Bounded edit or mechanical refactor | `simple` | `dispatching-parallel-agents` (if disjoint) | `test-driven-development`, `verification-before-completion` (or `resolving-merge-conflicts`) |
| `TASK-IMPL-STD` | Small CRUD/UI/handler edit | `implement` | `verification-before-completion` | `test-driven-development`, `verification-before-completion` (+ `prototype` if UI exploration) |
| `TASK-TEST-ORACLE` | Test strategy, invariants, oracle | `complex` | Supply contracts & seams | `codebase-design`, `test-driven-development` (+ `domain-modeling` if needed) |
| `TASK-TEST-GEN` | Unit tests, mocks, TDD fixtures | `simple` | `dispatching-parallel-agents` | `test-driven-development` (`writing-good-tests.md`), `verification-before-completion` |
| `TASK-REVIEW` | PR review or pre-merge audit | `complex --not <author's vendor>` | `requesting-code-review` / `receiving-code-review` | GitHub PR: `pr-reviewer`, `code-review` (inline), `verification-before-completion` \| Pre-merge: `code-review` (inline), `verification-before-completion` |
| `TASK-SCOUT` | Multi-file scan, logs, external docs | `scout` | Minimal | Repo/logs: none \| External docs/APIs: `research` |
| `TASK-DOCS` | Markdown, guides, PR body, scripts | `scout` | Assign disjoint doc paths | `verification-before-completion` (+ `writing-for-agents` / `pr` / `domain-modeling` if needed) |
| `TASK-DEVOPS-CRIT` | Prod CI/CD, IAM, migrations, deploy | `complex` | Human approval first + `finishing-a-development-branch` | `verification-before-completion` (+ `systematic-debugging` / `wizard` / `pr`) |
| `TASK-DEEP` | Security audit, formal math, long-horizon (`deep:` or explicit only) | `hardest` | `brainstorming`, `grilling` | `verification-before-completion`, `systematic-debugging` (+ `codebase-design` / `test-driven-development`) |

## Execution & Fallback

1. **Throughput:** blocking gates first -> parallelize only disjoint writes/worktrees -> serialize shared state -> fewest workers needed.
2. **Plan -> execute:** `TASK-IMPL-HEAVY` without an approved plan -> strong model writes plan only (`writing-plans`), then run `subagent-driven-development` passing an explicit model per task: complete code/single-file mechanical -> `TASK-IMPL-MECH`; prose spec or 2+ integrated files -> `TASK-IMPL-STD` (never below); design judgment/broad context -> `TASK-IMPL-HEAVY`. Final review stays on `TASK-REVIEW`; fix rounds 4-5 escalate one tier.
3. **Fallbacks (`429` / >90s timeout / >10-file batch / billing, auth, `Model unavailable`):** advance autonomously down the script's list. List exhausted: `ccad/qwen4-35b` -> `opencode/iceman-free`.
4. **Escalation:** after 2 failures of the same gate in `TASK-DEBUG`/`TASK-TEST-ORACLE`, or fix rounds 4-5, dispatch a fresh `hardest` target from a different vendor with failed-attempt evidence.
5. **Fresh reviews:** new `delegate_task` (`mode: "async"`) per `TASK-REVIEW` round, never `t3_thread_send`.

## Worker Brief (`delegate_task`)

Send only (never transcripts):
1. **Goal & base:** 1-2 paragraphs, branch/head SHA, dirty state.
2. **Read first (`SKILL.md`):** the absolute path on this machine of each `Child Skills` entry, resolved before dispatch (usually `~/.agents/skills/<id>/SKILL.md`). Leave out the ones that are not installed and say so.
3. **Scope:** paths, lines, full/incremental diff, test/CI logs (never base SHA alone when uncommitted edits exist).
4. **Constraints:** non-goals, *"no commits"*, *"no nested subagents"*, *"simulate if hardware missing"*.
5. **Done & return:** verification command, exit-0 proof, surface (`build` | `simulator` | `hardware`).
