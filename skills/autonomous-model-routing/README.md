# autonomous-model-routing

An agent skill for [T3 Code](https://github.com/pingdotgg/t3code). It tells the main agent how to choose a model for each kind of task (architecture, debugging, implementation, tests, review, scouting, docs, DevOps, video), what to fall back to when a quota runs out, and what to put in the worker's brief.

It is my own setup, shared as a starting point. The approved models in `policy.json` reflect my subscriptions and my budget, so expect to edit them. Scores, costs and new versions are read live.

## Install

```sh
npx skills add iledesma08/istack --skill autonomous-model-routing
```

Or clone `iledesma08/istack` and copy or link `skills/autonomous-model-routing` into `~/.agents/skills/autonomous-model-routing` (or `~/.claude/skills/` for Claude Code).

## What it needs

- T3 Code, for the `delegate_task` and `orchestrator_capabilities` tools.
- Node 20 or later, and a free [Artificial Analysis API key](https://artificialanalysis.ai/api-key-management-redirect), saved in `~/.t3/secrets/artificial-analysis-key` or `ARTIFICIAL_ANALYSIS_API_KEY`.
- At least two of the providers `policy.json` uses: `claudeAgent`, `codex`, `antigravity`, `opencode`.
- The skills named in the tables. Most come from [obra/superpowers](https://github.com/obra/superpowers) and [mattpocock/skills](https://github.com/mattpocock/skills). `pr-reviewer` and `papercraft` are not included here: replace them with your own or remove them.

## Adapt it

1. In `policy.json`, edit the `families` of each lane. These are the models the agent may use. Versions are left out on purpose: `claude-opus` means the newest Opus that T3 Code lists.
2. Set `floor` for each role. It is the lowest Artificial Analysis Intelligence Index you accept for that work.
3. Set `costFactor` for a lane when you know what your plan charges per dollar of list-price usage. OpenCode Go is 0.1, because 10 USD cover 100 USD of DeepSeek. `agentrouter/*` and `ccad/*` are custom providers from my OpenCode config and will not exist in yours; `ccad` is a university service for non-commercial work only.
4. Set `effortByFamily` in a lane to pin one effort for a family. Otherwise the script takes the cheapest effort that reaches the floor.
5. To have the agent use it without being asked, add a line to your `AGENTS.md` or `CLAUDE.md`:

   > For non-trivial work, route per the `autonomous-model-routing` skill and dispatch with `delegate_task`.

## How a model is picked

`node route.mjs implement` keeps the approved models this machine can reach, drops the ones without quota, and keeps those at or above the role's floor. It puts the families in the role's `prefer` list first and sorts the rest by cost per task. A free model goes right after its paid OpenCode Go version. Cost per task beats price per token because a model with expensive tokens can finish with fewer of them.

A new version of an approved family is used as soon as T3 Code lists it. Until it has a score, it borrows the numbers of the version it replaces. A new family is only listed by `route.mjs --proposals`.

Reach and quota come from T3 Code's local caches. Scores and cost per task come from [Artificial Analysis](https://artificialanalysis.ai), and input types from OpenRouter. Both are cached for 12 hours.

## Files

- `SKILL.md`: rules, task table, fallbacks and worker brief.
- `policy.json`: approved families, role floors and plan discounts.
- `route.mjs`: picks the model and effort. `route.test.mjs`: its tests (`node --test route.test.mjs`).
- `references/video.md`: the video production rows, read only for video tasks.

## License

[MIT](../../LICENSE)
