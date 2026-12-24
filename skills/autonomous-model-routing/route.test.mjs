import assert from "node:assert/strict";
import test from "node:test";
import { candidates, isDeepSeekPeak, parseScores, rank } from "./route.mjs";

const now = Date.parse("2026-12-22T12:00:00Z"); // Tue 12:00 UTC (off-peak)
const peakNow = Date.parse("2026-12-22T02:00:00Z"); // Tue 02:00 UTC (peak)
const row = (name, vendor, score, cost) => ({
  name,
  model_creator: { name: vendor },
  evaluations: { artificial_analysis_intelligence_index: score },
  artificial_analysis_intelligence_index_cost: { cost_per_task: { total_cost: cost } },
});
const provider = (slugs, efforts, windows = []) => ({
  enabled: true,
  status: "ready",
  checkedAt: new Date(now).toISOString(),
  usageLimits: { windows },
  models: slugs.map((slug) => ({
    slug,
    capabilities: { optionDescriptors: [{ id: "effort", options: efforts.map((id) => ({ id })) }] },
  })),
});
const pick = (providers, lanes, scores, role, { released = {}, at = now, roleName, reserve } = {}) => {
  const roleObj = typeof role === "number" ? { floor: role } : role;
  const policy = { maxEffort: "xhigh", lanes, reserve };
  const { rows } = candidates({ policy, providers, data: { scores: parseScores(scores), inputs: {}, released }, now: at });
  return rank(rows.filter((r) => r.approved), roleObj, { now: at, roleName, reserve });
};

test("a release replaces the version before it, even before it has a score", () => {
  const lanes = [{ provider: "claude", families: ["claude-opus"] }];
  const providers = { claude: provider(["claude-opus-5-5", "claude-opus-5-6"], ["low"]) };
  const old = row("Claude Opus 5.5 (Low, Default Fallback)", "Anthropic", 50, 3);
  const [unscored] = pick(providers, lanes, [old], 40);
  assert.equal(unscored.target.model, "claude-opus-5-6");
  assert.equal(unscored.borrowed, "claude-opus-5-5");
  // Antigravity lists one slug per family, so the old one is gone when the new one arrives.
  const [alone] = pick({ claude: provider(["claude-opus-5-6"], ["low"]) }, lanes, [old], 40);
  assert.equal(alone.borrowed, "claude-opus-5-5");
  const [scored] = pick(providers, lanes, [old, row("Claude Opus 5.6 (Low, Default Fallback)", "Anthropic", 59, 1.44)], 40);
  assert.deepEqual([scored.score, scored.borrowed], [59, null]);
});

test("a dated checkpoint that clears the floor earns the role its predecessor missed", () => {
  const lanes = [{ provider: "opencode", families: ["deepseek-flash"] }];
  const old = row("DeepSeek V4.1 Flash 1017 (High)", "DeepSeek", 31, 1);
  const slugs = ["vercel/deepseek/deepseek-v4.1-flash", "vercel/deepseek/deepseek-v4.1-flash-1017"];
  assert.deepEqual(pick({ opencode: provider(slugs, ["high"]) }, lanes, [old], 34), []);
  slugs.push("vercel/deepseek/deepseek-v4.1-flash-1214");
  const [best] = pick({ opencode: provider(slugs, ["high"]) }, lanes, [old, row("DeepSeek V4.1 Flash 1214 (High)", "DeepSeek", 36, 0.96)], 34);
  assert.equal(best.target.model, "vercel/deepseek/deepseek-v4.1-flash-1214");
  // Checkpoints are month and day: 0110 of the next year is newer than 1214.
  slugs.push("vercel/deepseek/deepseek-v4.1-flash-0110");
  const january = pick({ opencode: provider(slugs, ["high"]) }, lanes, [row("DeepSeek V4.1 Flash 1214 (High)", "DeepSeek", 36, 0.96)], 34, {
    released: {
      "deepseek-v4-1-flash-1017": "2026-10-17",
      "deepseek-v4-1-flash-1214": "2026-12-14",
    },
  });
  assert.equal(january[0]?.target.model, "vercel/deepseek/deepseek-v4.1-flash-0110");
});

test("cost per task orders the picks, and quota overrides it", () => {
  const lanes = [
    { provider: "claude", families: ["claude-opus"] },
    { provider: "google", families: ["gemini-neon"] },
  ];
  const scores = [
    row("Claude Opus 5.6 (Low)", "Anthropic", 59, 1.44),
    row("Claude Opus 5.6 (Xhigh)", "Anthropic", 62, 3.48),
    row("Gemini 4 Neon (Low)", "Google", 57, 4.39),
  ];
  const order = (usedPercent) => {
    const week = [{ id: "week", usedPercent, resetsAt: "2026-12-26T12:00:00Z" }];
    const providers = { claude: provider(["claude-opus-5-6"], ["low", "xhigh"], week), google: provider(["gemini-4-neon"], ["low"]) };
    return pick(providers, lanes, scores, 56).map((r) => `${r.family} ${r.effort}`);
  };
  assert.deepEqual(order(20), ["claude-opus low", "gemini-neon low"]);
  assert.deepEqual(order(85), ["gemini-neon low", "claude-opus low"]);
  assert.deepEqual(order(100), ["gemini-neon low"]);
});

test("opencode Go quota windows do not mark the free or agentrouter lanes out", () => {
  const lanes = [
    { provider: "opencode", label: "opencode-go", models: "^opencode-go/(?!.*-free$)", windows: "^go_", families: ["deepseek-flash"], costFactor: 0.17 },
    { provider: "opencode", label: "opencode free", models: "^opencode(-go)?/.*-free$", windows: "^(?!go_)", families: ["deepseek-flash"], costFactor: 0 },
    { provider: "opencode", label: "agentrouter", models: "^agentrouter/", windows: "^(?!go_)", families: ["deepseek-flash"], maxEffort: "high", costFactor: 1 },
  ];
  const goSpent = [{ id: "go_weekly", usedPercent: 100, resetsAt: "2026-12-28T00:00:00Z" }];
  const opencode = provider(["opencode-go/deepseek-v4.1-flash", "opencode/deepseek-v4.1-flash-free", "agentrouter/deepseek-v4.1-flash"], ["high"], goSpent);
  opencode.models[0].name = "DeepSeek V4.1 Flash 1214";
  opencode.models[1].name = "DeepSeek V4.1 Flash 1214 Free";
  opencode.models[2].name = "DeepSeek V4.1 Flash 1214";
  const policy = { maxEffort: "xhigh", lanes };
  const { rows, notes } = candidates({ policy, providers: { opencode }, data: { scores: parseScores([row("DeepSeek V4.1 Flash 1214 (High)", "DeepSeek", 36, 0.96)]), inputs: {}, released: {} }, now });
  const picks = rank(rows.filter((r) => r.approved), { floor: 34 }, { now });
  assert.deepEqual(picks.map((r) => r.target.model), ["opencode/deepseek-v4.1-flash-free", "agentrouter/deepseek-v4.1-flash"]);
  assert.ok(notes.some((n) => n.startsWith("opencode-go: quota out, go_weekly 100 % used")));
  assert.ok(notes.some((n) => n.startsWith("opencode free: T3 Code does not report its quota")));
});

test("DeepSeek prefers Go off-peak and free during peak hours while keeping Muse Ember first", () => {
  assert.equal(isDeepSeekPeak(Date.parse("2026-12-22T01:30:00Z")), true); // Tue 01:30 UTC
  assert.equal(isDeepSeekPeak(Date.parse("2026-12-22T07:00:00Z")), true); // Tue 07:00 UTC
  assert.equal(isDeepSeekPeak(Date.parse("2026-12-22T05:00:00Z")), false); // Tue 05:00 UTC
  assert.equal(isDeepSeekPeak(Date.parse("2026-12-26T02:00:00Z")), false); // Sat 02:00 UTC
  const lanes = [
    { provider: "opencode", models: "^opencode-go/(?!.*-free$)", windows: "^go_", families: ["deepseek-flash"], costFactor: 0.17 },
    { provider: "opencode", models: "^opencode(-go)?/.*-free$", windows: "^(?!go_)", families: ["deepseek-flash", "muse-ember"], costFactor: 0 },
  ];
  const opencode = provider(["opencode-go/deepseek-v4.1-flash", "opencode/deepseek-v4.1-flash-free", "opencode/muse-ember-1.1-free"], ["high"]);
  opencode.models[0].name = "DeepSeek V4.1 Flash 1214";
  opencode.models[1].name = "DeepSeek V4.1 Flash 1214 Free";
  opencode.models[2].name = "Muse Ember 1.1 Free";
  const scores = [row("DeepSeek V4.1 Flash 1214 (High)", "DeepSeek", 36, 0.96), row("Muse Ember 1.1 (High)", "OpenCode", 34, 0.5)];
  assert.deepEqual(
    pick({ opencode }, lanes, scores, 33, { at: now }).map((r) => r.target.model),
    ["opencode/muse-ember-1.1-free", "opencode-go/deepseek-v4.1-flash", "opencode/deepseek-v4.1-flash-free"],
  );
  assert.deepEqual(
    pick({ opencode }, lanes, scores, 33, { at: peakNow }).map((r) => r.target.model),
    ["opencode/deepseek-v4.1-flash-free", "opencode/muse-ember-1.1-free", "opencode-go/deepseek-v4.1-flash"],
  );
});

test("reserve restricts claude-opus to complex/hardest and implement prefers gemini-helium", () => {
  const lanes = [
    { provider: "claudeAgent", families: ["claude-opus", "claude-sonnet"] },
    { provider: "antigravity", families: ["gemini-helium"] },
  ];
  const providers = {
    claudeAgent: provider(["claude-opus-5-6", "claude-sonnet-5-6"], ["low", "medium"]),
    antigravity: provider(["gemini-helium"], ["high"]),
  };
  const scores = [
    row("Claude Opus 5.6 (Low)", "Anthropic", 59, 1.44),
    row("Claude Sonnet 5.6 (Medium)", "Anthropic", 52, 1.2),
    row("Gemini Helium (High)", "Google", 50, 2.5),
  ];
  const reserve = { "claude-opus": ["complex", "hardest"] };
  const impl = pick(providers, lanes, scores, { floor: 48, prefer: ["gemini-helium"] }, { roleName: "implement", reserve });
  assert.deepEqual(impl.map((r) => r.family), ["gemini-helium", "claude-sonnet"]);
  const complex = pick(providers, lanes, scores, { floor: 56 }, { roleName: "complex", reserve });
  assert.deepEqual(complex.map((r) => r.family), ["claude-opus"]);
});

test("per-family maxEffort caps claude-sonnet at medium without capping claude-opus", () => {
  const lanes = [{ provider: "claudeAgent", families: ["claude-opus", "claude-sonnet"], maxEffortByFamily: { "claude-sonnet": "medium" } }];
  const providers = { claudeAgent: provider(["claude-opus-5-6", "claude-sonnet-5-6"], ["low", "medium", "high", "xhigh"]) };
  const scores = [
    row("Claude Opus 5.6 (Xhigh)", "Anthropic", 62, 3.48),
    row("Claude Sonnet 5.6 (Medium)", "Anthropic", 52, 1.2),
    row("Claude Sonnet 5.6 (High)", "Anthropic", 55, 0.5),
  ];
  const picks = pick(providers, lanes, scores, 48);
  const sonnet = picks.find((r) => r.family === "claude-sonnet");
  const opus = picks.find((r) => r.family === "claude-opus");
  assert.equal(sonnet.effort, "medium");
  assert.equal(opus.effort, "xhigh");
});

test("savant tie-break prefers opencode-go/ over opencode/ regardless of cache order", () => {
  const lanes = [{ provider: "opencode", models: "^opencode(-go)?/.*-free$", families: ["subq-savant"], costFactor: 0 }];
  const scores = [row("SubQ Savant 1.4 (Low)", "SubQ", 38, 0.5)];
  const first = provider(["opencode/subq-savant-1.4-free", "opencode-go/subq-savant-1.4-free"], ["low"]);
  const second = provider(["opencode-go/subq-savant-1.4-free", "opencode/subq-savant-1.4-free"], ["low"]);
  assert.equal(pick({ opencode: first }, lanes, scores, 33)[0].target.model, "opencode-go/subq-savant-1.4-free");
  assert.equal(pick({ opencode: second }, lanes, scores, 33)[0].target.model, "opencode-go/subq-savant-1.4-free");
});

test("monthly quota window is ok early in the month and scarce when behind pace", () => {
  const lanes = [{ provider: "opencode", models: "^opencode-go/", windows: "^go_", families: ["deepseek-flash"], costFactor: 0.17 }];
  const scores = [row("DeepSeek V4.1 Flash 1214 (High)", "DeepSeek", 36, 0.96)];
  const check = (usedPercent) => {
    const opencode = provider(["opencode-go/deepseek-v4.1-flash"], ["high"], [
      { id: "go_monthly", kind: "monthly", usedPercent, resetsAt: "2027-01-20T13:31:52.000Z" },
    ]);
    opencode.models[0].name = "DeepSeek V4.1 Flash 1214";
    return pick({ opencode }, lanes, scores, 34)[0].quota;
  };
  assert.equal(check(2), "ok");
  assert.equal(check(70), "scarce");
});

test("Muse Ember on Go goes before its free twin, and first even at DeepSeek peak", () => {
  const lanes = [
    { provider: "opencode", models: "^opencode-go/(?!.*-free$)", windows: "^go_", families: ["deepseek-flash", "muse-ember"], costFactor: 0.1 },
    { provider: "opencode", models: "^opencode(-go)?/.*-free$", windows: "^(?!go_)", families: ["deepseek-flash", "muse-ember"], costFactor: 0 },
  ];
  const slugs = ["opencode/muse-ember-1.1-free", "opencode-go/muse-ember-1.1", "opencode-go/deepseek-v4.1-flash", "opencode/deepseek-v4.1-flash-free"];
  const scores = parseScores([
    row("DeepSeek V4.1 Flash (High)", "DeepSeek", 37, 1.14),
    row("Muse Ember 1.1 (High)", "Meta", 34, 0.066),
    row("Muse Ember 1.1 (xHigh)", "Meta", 36, 0.08),
  ]);
  const order = (at, goUsed = 0) => {
    const opencode = provider(slugs, ["high", "xhigh"], [{ id: "go_weekly", usedPercent: goUsed, resetsAt: "2026-12-28T00:00:00Z" }]);
    const { rows } = candidates({ policy: { maxEffort: "xhigh", lanes }, providers: { opencode }, data: { scores, inputs: {}, released: {} }, now });
    return rank(rows, { floor: 33, prefer: ["muse-ember"] }, { now: at }).map((r) => r.target.model);
  };
  const [museFree, museGo, deepGo, deepFree] = slugs;
  assert.deepEqual(order(Date.parse("2026-12-22T05:00:00Z")), [museGo, museFree, deepGo, deepFree]);
  assert.deepEqual(order(Date.parse("2026-12-22T07:00:00Z")), [museGo, museFree, deepFree, deepGo]);
  assert.deepEqual(order(Date.parse("2026-12-22T05:00:00Z"), 100), [museFree, deepFree]);
});

test("effortByFamily pins an effort above the cap, and falls back to the normal rule when it is not offered", () => {
  const lanes = [{ provider: "opencode", families: ["muse-ember", "deepseek-flash"], effortByFamily: { "muse-ember": "max" } }];
  const scores = [
    row("Muse Ember 1.1 (High)", "Meta", 34, 0.066),
    row("Muse Ember 1.1 (Max)", "Meta", 37, 0.093),
    row("DeepSeek V4.1 Flash (High)", "DeepSeek", 37, 1.14),
    row("DeepSeek V4.1 Flash (Max)", "DeepSeek", 40, 1.17),
  ];
  const slugs = ["opencode-go/muse-ember-1.1", "opencode-go/deepseek-v4.1-flash"];
  const efforts = (offered) => pick({ opencode: provider(slugs, offered) }, lanes, scores, 33).map((r) => r.effort);
  assert.deepEqual(efforts(["high", "max"]), ["max", "high"]);
  assert.deepEqual(efforts(["high"]), ["high", "high"]);
});
