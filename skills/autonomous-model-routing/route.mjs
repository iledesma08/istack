#!/usr/bin/env node
// Which model and effort to delegate to, right now, on this machine.
//   node route.mjs <role> [--not <vendor>] [--needs image,video] [--json]
//   node route.mjs --refresh | --proposals
// Reach and quota: T3 Code's provider caches. Scores and cost per task: Artificial Analysis.
// Input modalities: OpenRouter. Operator rules: policy.json next to this file.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const EFFORT_KEYS = ["effort", "reasoningEffort", "reasoning_effort", "thought_level", "variant", "thinking"];
const DAY = 864e5;
const TTL = DAY / 2;

export const norm = (id) => id.split("/").pop().toLowerCase().replace(/[.\s]+/g, "-").replace(/-free$/, "");
const isVersion = (token) => /^v?\d+$/.test(token);
export const family = (id) => norm(id).split("-").filter((t) => !isVersion(t)).join("-");
const version = (id) => norm(id).split("-").filter(isVersion).map((t) => Number(t.replace("v", "")));
const isCheckpoint = (n) => n >= 100;
/** `released` maps normalized names to dates. Checkpoints such as 1214 are month and day, so they need it. */
export function newer(a, b, released = {}) {
  const main = (id) => version(id).filter((n) => !isCheckpoint(n));
  const [x, y] = [main(a), main(b)];
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] ?? 0) - (y[i] ?? 0);
    if (d) return d > 0;
  }
  const [p, q] = [a, b].map((id) => version(id).find(isCheckpoint) ?? 0);
  if (p === q || !p || !q) return p > q;
  const [from, to] = [released[norm(a)], released[norm(b)]];
  if (from && to) return from > to;
  // The one Artificial Analysis has not listed yet is the newer one.
  return from || to ? !from : p > q;
}

/** DeepSeek charges double Mon-Fri 01:00-04:00 and 06:00-10:00 UTC. */
export function isDeepSeekPeak(now = Date.now()) {
  const d = new Date(now);
  const day = d.getUTCDay();
  if (day === 0 || day === 6) return false;
  const h = d.getUTCHours();
  return (h >= 1 && h < 4) || (h >= 6 && h < 10);
}

/** "out": a window is spent. "scarce": under 10 % left, or under 5 % a day until it resets. */
export function quota(windows, now) {
  const live = windows.filter((w) => !w.resetsAt || Date.parse(w.resetsAt) > now);
  const spent = live.find((w) => w.usedPercent >= 100);
  if (spent) return { state: "out", window: spent };
  const scarce = live.find((w) => {
    const left = 100 - w.usedPercent;
    const days = w.resetsAt ? (Date.parse(w.resetsAt) - now) / DAY : 0;
    const periodDays = w.windowDurationMins ? w.windowDurationMins / 1440 : w.kind === "monthly" ? 30 : 7;
    return left < 10 || (days > 1 && left / days < (100 / periodDays) * 0.35);
  });
  return scarce ? { state: "scarce", window: scarce } : { state: "ok" };
}

/** Artificial Analysis names a row "Claude Opus 5.6 (Low, Default Fallback)". */
export function parseScores(rows) {
  const scores = {};
  for (const m of rows) {
    const [, name, detail = ""] = m.name.match(/^(.*?)(?:\s*\(([^()]*)\))?$/);
    const [effort, ...rest] = detail.toLowerCase().split(", ");
    const score = m.evaluations?.artificial_analysis_intelligence_index;
    const cost = m.artificial_analysis_intelligence_index_cost?.cost_per_task?.total_cost;
    if (score == null || cost == null || !EFFORTS.includes(effort)) continue;
    if (rest.some((r) => r !== "default fallback")) continue;
    (scores[norm(name)] ??= { vendor: m.model_creator?.name.toLowerCase(), efforts: {} }).efforts[effort] = { score, cost };
  }
  return scores;
}

/** Every model, effort and lane this machine can reach, newest version of each family only. */
export function candidates({ policy, providers, data, now }) {
  const rows = [];
  const notes = [];
  for (const [door, lane] of policy.lanes.entries()) {
    const p = providers[lane.provider];
    if (!p?.enabled || p.status !== "ready") {
      notes.push(`${lane.provider}: skipped, ${p ? `status ${p.status}` : "no T3 Code cache"}`);
      continue;
    }
    const usage = p.usageLimits;
    const stale = [p.checkedAt, usage?.checkedAt].find((at) => at && now - Date.parse(at) > DAY);
    if (stale) notes.push(`${lane.provider}: T3 Code last checked it ${stale}, so models and quota may be out of date`);
    const label = lane.label ?? lane.provider;
    const windows = (usage?.windows ?? []).filter((w) => new RegExp(lane.windows ?? "").test(w.id));
    if (!windows.length) notes.push(`${label}: T3 Code does not report its quota; if a target fails on quota, take the next one`);
    const { state, window } = quota(windows, now);
    if (window) {
      const resets = window.resetsAt ? `, resets ${window.resetsAt}` : "";
      notes.push(`${label}: quota ${state}, ${window.id} ${Math.round(window.usedPercent)} % used${resets}`);
    }
    const reach = p.models.filter((m) => new RegExp(lane.models ?? "").test(m.slug));
    for (const m of reach) {
      const kin = reach.filter((o) => family(o.slug) === family(m.slug));
      if (kin.some((o) => newer(o.slug, m.slug, data.released))) continue;
      // The display name can give a checkpoint that the slug hides, as in opencode-go/deepseek-v4.1-flash.
      const own = [m.slug, m.name ?? ""].map(norm).find((k) => data.scores[k]);
      // A release too new to be scored borrows the numbers of the version it replaces.
      const source =
        own ??
        Object.keys(data.scores)
          .filter((k) => family(k) === family(m.slug) && !newer(k, m.slug, data.released))
          .reduce((a, b) => (a && !newer(b, a, data.released) ? a : b), undefined);
      const option = m.capabilities?.optionDescriptors?.find((o) => EFFORT_KEYS.includes(o.id) && o.options);
      if (!source || !option) continue;
      const { vendor, efforts } = data.scores[source];
      const fam = family(m.slug);
      const cap = EFFORTS.indexOf(lane.maxEffortByFamily?.[fam] ?? lane.maxEffort ?? policy.maxEffort);
      const wanted = lane.effortByFamily?.[fam];
      const pinned = efforts[wanted] && option.options.some((o) => o.id === wanted) ? wanted : undefined;
      for (const { id: effort } of option.options) {
        if (!efforts[effort] || (pinned ? effort !== pinned : EFFORTS.indexOf(effort) > cap)) continue;
        rows.push({
          target: { providerInstanceId: lane.provider, model: m.slug, options: { [option.id]: effort } },
          door,
          family: family(m.slug),
          approved: lane.families.includes(family(m.slug)),
          vendor,
          effort,
          score: efforts[effort].score,
          cost: efforts[effort].cost * (lane.costFactor ?? 1),
          quota: state,
          inputs: data.inputs[norm(m.slug)] ?? data.inputs[source] ?? ["text"],
          borrowed: own ? null : source,
        });
      }
    }
  }
  return { rows, notes };
}

/** Best effort of each family and lane that clears the role's floor, in the order to try them. */
export function rank(rows, role, { not, needs = [], now = Date.now(), roleName, reserve = {} } = {}) {
  const eligible = rows
    .filter((r) => r.score >= role.floor && r.quota !== "out")
    .filter((r) => r.vendor !== not && needs.every((n) => r.inputs.includes(n)))
    .filter((r) => !roleName || !reserve[r.family] || reserve[r.family].includes(roleName));
  const peak = isDeepSeekPeak(now);
  // A free model goes right after its paid Go twin, except DeepSeek at peak, when Go charges double.
  const paidTwin = new Map();
  const twin = (r) => `${r.family} ${r.quota}`;
  for (const r of eligible) {
    if (!r.target.model.startsWith("opencode-go/") || !r.cost || (peak && r.family === "deepseek-flash")) continue;
    paidTwin.set(twin(r), Math.min(r.cost, paidTwin.get(twin(r)) ?? Infinity));
  }
  const sortCost = (r) => (r.cost === 0 && paidTwin.has(twin(r)) ? paidTwin.get(twin(r)) + 1e-9 : r.cost);
  const preferRank = (r) => {
    if (!role.prefer?.length) return 0;
    const i = role.prefer.indexOf(r.family);
    return i < 0 ? role.prefer.length : i;
  };
  const goPref = (r) => (r.target.model.startsWith("opencode-go/") ? 0 : 1);
  const better =
    role.pick === "score"
      ? (a, b) => b.score - a.score || sortCost(a) - sortCost(b)
      : (a, b) => sortCost(a) - sortCost(b) || b.score - a.score;
  const seen = new Set();
  return eligible
    .sort((a, b) => (a.quota === "scarce") - (b.quota === "scarce") || preferRank(a) - preferRank(b) || better(a, b) || goPref(a) - goPref(b))
    .filter((r) => {
      const key = `${r.door} ${r.family}`;
      return !seen.has(key) && seen.add(key);
    });
}

async function getJson(url, headers = {}) {
  const res = await fetch(url, { headers, signal: AbortSignal.timeout(30_000) });
  if (!res.ok) throw new Error(`${url} answered ${res.status}`);
  return res.json();
}

async function download() {
  const keyFile = path.join(os.homedir(), ".t3/secrets/artificial-analysis-key");
  const key = process.env.ARTIFICIAL_ANALYSIS_API_KEY ?? (fs.existsSync(keyFile) && fs.readFileSync(keyFile, "utf8").trim());
  if (!key) {
    throw new Error(`no Artificial Analysis key. Create a free one at https://artificialanalysis.ai/api-key-management-redirect and save it in ${keyFile} or ARTIFICIAL_ANALYSIS_API_KEY`);
  }
  const rows = [];
  let page = 0;
  let body;
  do {
    body = await getJson(`https://artificialanalysis.ai/api/v2/language/models/free?page=${++page}`, { "x-api-key": key });
    rows.push(...body.data);
  } while (body.pagination.has_more);
  const catalog = (await getJson("https://openrouter.ai/api/v1/models")).data;
  const scores = parseScores(rows);
  if (!Object.keys(scores).length) throw new Error("Artificial Analysis returned no usable scores; its response format may have changed");
  return {
    fetchedAt: Date.now(),
    indexVersion: body.intelligence_index_version,
    scores,
    released: Object.fromEntries(rows.map((m) => [norm(m.name.replace(/\s*\([^()]*\)$/, "")), m.release_date])),
    inputs: Object.fromEntries(catalog.filter((m) => !m.id.includes(":")).map((m) => [norm(m.id), m.architecture.input_modalities])),
  };
}

async function load(refresh, notes) {
  const file = path.join(os.homedir(), ".cache/model-router/benchmarks.json");
  let cached = null;
  try {
    cached = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {} // Missing or damaged: download it again.
  if (cached && !refresh && Date.now() - cached.fetchedAt < TTL) return cached;
  try {
    const data = await download();
    fs.mkdirSync(path.dirname(file), { recursive: true });
    // Several agents may refresh at once: rename keeps readers from seeing half a file.
    fs.writeFileSync(`${file}.${process.pid}`, JSON.stringify(data));
    fs.renameSync(`${file}.${process.pid}`, file);
    return data;
  } catch (error) {
    if (!cached) throw error;
    notes.push(`benchmarks from ${new Date(cached.fetchedAt).toISOString()}, refresh failed: ${error.message}`);
    return cached;
  }
}

function readProviders(policy) {
  const dir = path.join(os.homedir(), ".t3/caches");
  const names = [...new Set(policy.lanes.map((l) => l.provider))];
  const files = names.map((n) => [n, path.join(dir, `${n}.json`)]).filter(([, f]) => fs.existsSync(f));
  if (!files.length) throw new Error(`no T3 Code provider caches in ${dir}`);
  return Object.fromEntries(files.map(([n, f]) => [n, JSON.parse(fs.readFileSync(f, "utf8"))]));
}

const line = (r) =>
  `${String(r.score).padStart(3)}  ${r.cost.toFixed(2).padStart(5)}  ${JSON.stringify(r.target)}` +
  (r.quota === "scarce" ? "  quota scarce" : "") +
  (r.borrowed ? `  not scored yet, numbers from ${r.borrowed}` : "");

async function main(argv) {
  const flag = (name) => (argv.includes(name) ? argv[argv.indexOf(name) + 1] : undefined);
  const policy = JSON.parse(fs.readFileSync(new URL("./policy.json", import.meta.url), "utf8"));
  const roleName = argv[0];
  const role = policy.roles[roleName];
  if (!role && !["--refresh", "--proposals"].includes(roleName)) {
    const roles = Object.entries(policy.roles).map(([n, r]) => `  ${n.padEnd(10)} ${r.for}`);
    throw new Error(`usage: route.mjs <role> [--not <vendor>] [--needs image,video] [--json] | --proposals | --refresh\n${roles.join("\n")}`);
  }
  const notes = [];
  const data = await load(roleName === "--refresh", notes);
  if (Math.floor(data.indexVersion) !== policy.indexVersion) {
    notes.push(`Intelligence Index is now v${data.indexVersion}; the floors in policy.json were set for v${policy.indexVersion} and need a look`);
  }
  const now = Date.now();
  const found = candidates({ policy, providers: readProviders(policy), data, now });
  notes.push(...found.notes);

  if (roleName === "--proposals") {
    for (const [name, r] of Object.entries(policy.roles)) {
      // Quota comes and goes; whether a family earns approval does not depend on it.
      const all = rank(found.rows.map((x) => ({ ...x, quota: "ok" })), r, { now, roleName: name, reserve: policy.reserve });
      const best = all.findIndex((x) => x.approved);
      for (const x of best < 0 ? all : all.slice(0, best)) console.log(`${name.padEnd(10)} ${x.family.padEnd(16)} ${line(x)}`);
    }
  } else if (role) {
    const vendors = new Set(Object.values(data.scores).map((s) => s.vendor));
    const not = flag("--not")?.toLowerCase();
    if (argv.includes("--not") && !vendors.has(not)) throw new Error(`unknown vendor "${not}". Known: ${[...vendors].join(", ")}`);
    const kinds = new Set(Object.values(data.inputs).flat());
    const needs = argv.includes("--needs") ? (flag("--needs") ?? "").toLowerCase().split(",") : [];
    const bad = needs.find((n) => !kinds.has(n));
    if (bad !== undefined) throw new Error(`unknown input "${bad}". Known: ${[...kinds].join(", ")}`);
    const picks = rank(found.rows.filter((r) => r.approved), role, { not, needs, now, roleName, reserve: policy.reserve });
    if (argv.includes("--json")) return console.log(JSON.stringify({ picks, notes, lastResort: policy.lastResort }));
    console.log("score  USD/task  target (try in this order)");
    for (const r of picks) console.log(line(r));
    console.log(`last resort: ${policy.lastResort}`);
  }
  for (const n of new Set(notes)) console.log(`note: ${n}`);
  console.log(`Scores and cost: Artificial Analysis v${data.indexVersion} (https://artificialanalysis.ai), ${new Date(data.fetchedAt).toISOString()}`);
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch((error) => {
    console.error(`route: ${error.message}`);
    process.exitCode = 1;
  });
}
