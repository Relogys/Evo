// Tests for the signed external hub API (/api/hub/*).
// Covers secret/header/HMAC verification, nonce replay, scoped authorization, owner-only locks,
// actor display-name logging, and round-trips across all modules.

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { handle } from "./worker.js";
import { DAY, FakeBucket, ORIGIN, check } from "./testkit.mjs";
import { DAILY } from "./statsroll.js";
import { LIBRARY_INDEX, libraryKey } from "./logos.js";
import { INDEX as LP_INDEX, STATE as LP_STATE } from "./lpsync.js";

const SECRET = "test-hub-signing-secret-at-least-32-bytes-long";

// Minimal 1x1 PNG (67 bytes)
const TINY_PNG = new Uint8Array([
  0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52,
  0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x08, 0x06, 0x00, 0x00, 0x00, 0x1f, 0x15, 0xc4,
  0x89, 0x00, 0x00, 0x00, 0x0a, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9c, 0x63, 0x00, 0x01, 0x00, 0x00,
  0x05, 0x00, 0x01, 0x0d, 0x0a, 0x2d, 0xb4, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e, 0x44, 0xae,
  0x42, 0x60, 0x82,
]);

class FakeD1 {
  constructor(...sqlFiles) {
    this.db = new DatabaseSync(":memory:");
    for (const file of sqlFiles) {
      this.db.exec(readFileSync(new URL(file, import.meta.url), "utf-8"));
    }
  }
  prepare(sql) {
    const db = this.db;
    const make = (args) => ({
      bind: (...more) => make(more),
      exec() {
        const stmt = db.prepare(sql);
        if (/^\s*(INSERT|UPDATE|DELETE)/i.test(sql)) {
          const r = stmt.run(...args);
          return { results: [], meta: { changes: Number(r.changes), last_row_id: Number(r.lastInsertRowid) } };
        }
        return { results: stmt.all(...args).map((r) => ({ ...r })), meta: {} };
      },
      async all() { return this.exec(); },
      async run() { return this.exec(); },
      async first() { return this.exec().results[0] ?? null; },
    });
    return make([]);
  }
  async batch(list) { return list.map((s) => s.exec()); }
  run(sql, ...args) { this.db.prepare(sql).run(...args); }
}

class FakePool {
  constructor() {
    this.evo = 500;
    this.campaigns = [];
  }
  async overview() {
    return { totals: { items: 10, images: 8, clips: 2, contributors: 3 }, campaigns: this.campaigns.map((c) => ({ ...c })), evo: this.evo };
  }
  async saveCampaign(c) {
    const title = String(c?.title ?? "").trim();
    if (!title) return null;
    const row = { title, note: c.note ?? "", kind: c.kind ?? "", aspect: c.aspect ?? "", lang: c.lang ?? "", event: c.event ?? "", active: c.active === false ? 0 : 1, sort: c.sort ?? 0 };
    if (Number.isInteger(c.id)) {
      const target = this.campaigns.find((x) => x.id === c.id);
      if (!target) return null;
      Object.assign(target, row);
      return c.id;
    }
    const id = this.campaigns.length + 1;
    this.campaigns.push({ id, ...row });
    return id;
  }
  async deleteCampaign(id) {
    const before = this.campaigns.length;
    this.campaigns = this.campaigns.filter((c) => c.id !== id);
    return this.campaigns.length < before;
  }
  async purgeEvo() {
    const deleted = Math.min(this.evo, 200);
    this.evo -= deleted;
    return { deleted, left: this.evo };
  }
}

const statsDb = new FakeD1("../stats/feedback.sql", "../stats/recommend.sql");
const communityDb = new FakeD1("../community/schema.sql");
const logsBucket = new FakeBucket();
await logsBucket.put("K7Q2F9.zip", new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2, 3]));
const poolStub = new FakePool();
const env = {
  DATA: new FakeBucket(),
  PUBLIC: new FakeBucket(),
  STATS: statsDb,
  LOGS: logsBucket,
  COMMUNITY: communityDb,
  POOL: poolStub,
  HUB_SIGNING_SECRET: SECRET,
};

let now = Date.UTC(2026, 11, 9, 6, 0); // 2026-12-09 14:00 BJT
let nonceSeq = 1;

function b64url(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function hexOf(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function signHub({ method = "GET", path, actor, body = undefined, ts = Math.floor(now / 1000), nonce = `nonce-val-${String(nonceSeq++).padStart(8, "0")}`, secret = SECRET, headers: extraHeaders = {} }) {
  const url = new URL(ORIGIN + path);
  const actorB64 = typeof actor === "string" ? actor : b64url(JSON.stringify(actor));
  let rawBody = new ArrayBuffer(0);
  const reqHeaders = {
    "X-Hub-Ts": String(ts),
    "X-Hub-Nonce": nonce,
    "X-Hub-Actor": actorB64,
    ...extraHeaders,
  };
  let fetchBody;
  if (method !== "GET" && method !== "HEAD" && body !== undefined) {
    if (body instanceof FormData) {
      const tmp = new Request(url.toString(), { method, body });
      rawBody = await tmp.arrayBuffer();
      reqHeaders["Content-Type"] = tmp.headers.get("Content-Type");
      fetchBody = rawBody;
    } else if (typeof body === "string") {
      rawBody = new TextEncoder().encode(body).buffer;
      fetchBody = body;
    } else {
      const str = JSON.stringify(body);
      rawBody = new TextEncoder().encode(str).buffer;
      reqHeaders["Content-Type"] = "application/json";
      fetchBody = str;
    }
  }
  const bodyHash = hexOf(await crypto.subtle.digest("SHA-256", rawBody));
  const payload = `${method}\n${url.pathname}${url.search}\n${ts}\n${nonce}\n${actorB64}\n${bodyHash}`;
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = hexOf(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(payload)));
  reqHeaders["X-Hub-Sig"] = sig;
  return new Request(url.toString(), { method, headers: reqHeaders, body: fetchBody });
}

async function callHub(opts, customEnv = env, ctx = undefined) {
  const req = await signHub(opts);
  const res = await handle(req, customEnv, now, ctx);
  const buf = await res.arrayBuffer();
  let json = null;
  try { json = JSON.parse(new TextDecoder().decode(buf)); } catch { /* binary */ }
  return { status: res.status, headers: res.headers, json, bytes: new Uint8Array(buf) };
}

const OWNER = { login: "alice-owner", name: "Alice Owner", role: "owner", scopes: [] };
const FULL_MAINTAINER = { login: "bob-maint", name: "Bob Maintainer", role: "maintainer", scopes: ["*"] };

// ---------- 1. Security & Auth Gates ----------
{
  const r503a = await callHub({ path: "/api/hub/overview", actor: OWNER }, { ...env, HUB_SIGNING_SECRET: undefined });
  check("503 when HUB_SIGNING_SECRET missing", r503a.status === 503 && r503a.json?.error === "hub_not_configured");
  const r503b = await callHub({ path: "/api/hub/overview", actor: OWNER }, { ...env, HUB_SIGNING_SECRET: "too-short" });
  check("503 when HUB_SIGNING_SECRET < 32 chars", r503b.status === 503 && r503b.json?.error === "hub_not_configured");

  const rExp = await callHub({ path: "/api/hub/overview", actor: OWNER, ts: Math.floor(now / 1000) - 61 });
  check("401 when X-Hub-Ts expired", rExp.status === 401 && rExp.json?.error === "timestamp_expired");

  const rBadNonce = await callHub({ path: "/api/hub/overview", actor: OWNER, nonce: "short" });
  check("401 when X-Hub-Nonce invalid", rBadNonce.status === 401 && rBadNonce.json?.error === "bad_nonce");

  const replayNonce = "replay-nonce-00000001";
  const rReplay1 = await callHub({ path: "/api/hub/overview", actor: OWNER, nonce: replayNonce });
  const rReplay2 = await callHub({ path: "/api/hub/overview", actor: OWNER, nonce: replayNonce });
  check("200 on first nonce use, 401 nonce_replayed on second", rReplay1.status === 200 && rReplay2.status === 401 && rReplay2.json?.error === "nonce_replayed");

  now += 121 * 1000;
  const rReplayAfterTtl = await callHub({ path: "/api/hub/overview", actor: OWNER, nonce: replayNonce });
  check("nonce accepted again after 120s TTL", rReplayAfterTtl.status === 200);

  // Cross-isolate replay protection: fresh module instance (empty in-memory Map) sharing the same R2 bucket
  const { hubApi: isolate2Handle } = await import("./hub_api.js?isolate=2");
  const crossNonce = "cross-isolate-nonce-0001";
  const rIso1 = await callHub({ method: "POST", path: "/api/hub/pool/purge-evo", actor: OWNER, body: {}, nonce: crossNonce });
  const evoAfterIso1 = poolStub.evo;
  const reqIso2 = await signHub({ method: "POST", path: "/api/hub/pool/purge-evo", actor: OWNER, body: {}, nonce: crossNonce });
  const resIso2 = await isolate2Handle(reqIso2, env, new URL(reqIso2.url), now);
  const bodyIso2 = await resIso2.json();
  check("cross-isolate replay blocked via R2 atomic put (pool/purge-evo runs once)",
    rIso1.status === 200 && resIso2.status === 401 && bodyIso2?.error === "nonce_replayed" && poolStub.evo === evoAfterIso1);
  // Restore poolStub.evo so downstream pool tests see original count
  poolStub.evo = 500;

  // Lazy cleanup sweeps expired _hub_nonces/* entries from R2 after cleanup interval
  now += 6 * 60 * 1000;
  await callHub({ path: "/api/hub/overview", actor: OWNER, nonce: "cleanup-trigger-nonce-01" });
  check("expired R2 nonces cleaned up lazily",
    !env.DATA.objects.has(`_hub_nonces/${crossNonce}`) && !env.DATA.objects.has(`_hub_nonces/${replayNonce}`));

  const rBadActor1 = await callHub({ path: "/api/hub/overview", actor: "not-valid-b64!" });
  const rBadActor2 = await callHub({ path: "/api/hub/overview", actor: { login: "", name: "X", role: "owner", scopes: [] } });
  const rBadActor3 = await callHub({ path: "/api/hub/overview", actor: { login: "u", name: "U", role: "superuser", scopes: [] } });
  const rBadActor4 = await callHub({ path: "/api/hub/overview", actor: { login: "u", name: "U", role: "viewer", scopes: Array(51).fill("x") } });
  check("401 bad_actor on invalid actor variants",
    rBadActor1.status === 401 && rBadActor1.json?.error === "bad_actor"
    && rBadActor2.status === 401 && rBadActor2.json?.error === "bad_actor"
    && rBadActor3.status === 401 && rBadActor3.json?.error === "bad_actor"
    && rBadActor4.status === 401 && rBadActor4.json?.error === "bad_actor");

  const rBadSig = await callHub({ path: "/api/hub/overview", actor: OWNER, secret: "wrong-secret-at-least-32-bytes-long-xxxx" });
  check("401 bad_signature on wrong HMAC", rBadSig.status === 401 && rBadSig.json?.error === "bad_signature");

  const rNotFound = await callHub({ path: "/api/hub/does-not-exist", actor: OWNER });
  check("404 not_found on unknown route", rNotFound.status === 404 && rNotFound.json?.error === "not_found");
  check("security headers present on JSON responses",
    rNotFound.headers.get("Cache-Control") === "no-store"
    && rNotFound.headers.get("X-Content-Type-Options") === "nosniff"
    && rNotFound.headers.get("X-Robots-Tag") === "noindex, nofollow");
}

// ---------- 2. Stats & Overview ----------
{
  const yDay = "2026-12-08";
  await env.DATA.put(DAILY, JSON.stringify({
    version: 3,
    first: "2026-12-07",
    computedAt: now - 60000,
    tiers: { season: 27, ranges: { season: { players: 10, counts: { "钻石": 10 } } } },
    days: {
      "2026-12-07": { dau: 100, fresh: 20, games: 200, players: 80, ranked: 120, pubs: 80, review: 2, edited: 1, versions: { "0.8.2": 100 }, usage: {} },
      [yDay]: { dau: 120, fresh: 25, games: 260, players: 95, ranked: 160, pubs: 100, review: 3, edited: 2, versions: { "0.8.2": 120 }, usage: { "0.8.2": { n: 10, cpu: 50, mem: 1500, peak: 210 } } },
    },
  }));
  const viewerNoScope = { login: "v", name: "Viewer", role: "viewer", scopes: [] };
  const rForbiddenStats = await callHub({ path: "/api/hub/stats?range=30", actor: viewerNoScope });
  check("403 on stats without stats:read", rForbiddenStats.status === 403 && rForbiddenStats.json?.error === "forbidden");

  const rStats = await callHub({ path: "/api/hub/stats?range=30", actor: { login: "s", name: "Stats", role: "viewer", scopes: ["stats:read"] } });
  check("200 stats with stats:read", rStats.status === 200 && rStats.json?.kpis?.yesterday_dau === 120 && rStats.json?.versions?.length === 1);

  const rOvLimited = await callHub({ path: "/api/hub/overview", actor: { login: "s", name: "Stats", role: "viewer", scopes: ["stats:read"] } });
  check("overview scoped to stats:read only", rOvLimited.status === 200 && rOvLimited.json?.yesterday_dau === 120 && rOvLimited.json?.players === undefined);
}

// ---------- 3. Feedback (log masking + download + save/hide/delete) ----------
{
  const iso = (ms) => new Date(ms).toISOString();
  statsDb.run("INSERT INTO feedback (id, kind, title, body, version, author, created_at, status, votes, reports, hidden, log_code) VALUES (1, 'bug', 'Crash', 'desc', '0.8.2', 'u1', ?, 'open', 5, 2, 0, 'K7Q2F9')", iso(now - DAY));
  const fbReader = { login: "fbr", name: "FB Reader", role: "viewer", scopes: ["feedback:read"] };
  const fbWriter = { login: "fbw", name: "FB Writer", role: "writer", scopes: ["feedback:read", "feedback:write"] };
  const fbLogger = { login: "fbl", name: "FB Logger", role: "writer", scopes: ["feedback:read", "feedback:log"] };

  const rMasked = await callHub({ path: "/api/hub/feedback?view=open", actor: fbReader });
  check("feedback masks log_code without feedback:log but sets has_log & log_expired",
    rMasked.status === 200 && rMasked.json.items[0].has_log === true && rMasked.json.items[0].log_expired === false
    && rMasked.json.items[0].log_code === null && rMasked.json.can_write === false);

  const rUnmasked = await callHub({ path: "/api/hub/feedback?view=open", actor: fbLogger });
  check("feedback exposes log_code with feedback:log", rUnmasked.status === 200 && rUnmasked.json.items[0].log_code === "K7Q2F9" && rUnmasked.json.can_log === true);

  const rLogDenied = await callHub({ path: "/api/hub/feedback/1/log", actor: fbWriter });
  check("403 on feedback log download without feedback:log", rLogDenied.status === 403);

  const rLogOk = await callHub({ path: "/api/hub/feedback/1/log", actor: fbLogger });
  check("200 zip stream on feedback log download", rLogOk.status === 200 && rLogOk.headers.get("Content-Type") === "application/zip" && rLogOk.bytes[0] === 0x50);

  const rSave = await callHub({ method: "POST", path: "/api/hub/feedback/1/save", actor: fbWriter, body: { status: "doing", reply: "Looking into it", clear_report: true } });
  check("feedback save + clear_report succeeds", rSave.status === 200 && rSave.json?.changed === true);

  const rAfterSave = await callHub({ path: "/api/hub/feedback?view=open", actor: fbLogger });
  check("feedback reply_by records actor display name", rAfterSave.json.items[0].reply_by === "FB Writer" && rAfterSave.json.items[0].kept === 1);

  const rPartialSave = await callHub({ method: "POST", path: "/api/hub/feedback/1/save", actor: fbWriter, body: { status: "done" } });
  const rAfterPartial = await callHub({ path: "/api/hub/feedback?view=closed", actor: fbLogger });
  check("feedback partial save preserves existing reply",
    rPartialSave.status === 200 && rAfterPartial.json.items[0].status === "done" && rAfterPartial.json.items[0].reply === "Looking into it");

  const rHide = await callHub({ method: "POST", path: "/api/hub/feedback/1/hide", actor: fbWriter, body: { hide: true } });
  const rDel = await callHub({ method: "POST", path: "/api/hub/feedback/1/delete", actor: fbWriter, body: {} });
  check("feedback hide and delete succeed", rHide.status === 200 && rDel.status === 200);
}

// ---------- 4. Presets & Tips ----------
{
  const acc = "a".repeat(32);
  communityDb.run("INSERT INTO authors (account_id, nickname, name_block, first_at, last_at) VALUES (?, 'Tester', '', 1, 1)", acc);
  communityDb.run("INSERT INTO presets (id, account_id, signed, name, name_state, items, command, up, down, evo_version, created_at, updated_at) VALUES (1, ?, 1, 'FPS Boost', 'pending', '[]', '-novid', 2, 0, '0.8.2', 1, 1)", acc);
  communityDb.run("INSERT INTO tips (id, account_id, args, effect, review, up, down, evo_version, created_at, updated_at) VALUES (1, ?, '-high', 'boost fps', 'pending', 1, 0, '0.8.2', 1, 1)", acc);

  const comActor = { login: "com", name: "Mod", role: "writer", scopes: ["community:presets"] };
  const rPresets = await callHub({ path: "/api/hub/presets?view=pending", actor: comActor });
  const rPresetAct = await callHub({ method: "POST", path: "/api/hub/presets/1/action", actor: comActor, body: { action: "approve" } });
  const rAuthorAct = await callHub({ method: "POST", path: "/api/hub/presets/author", actor: comActor, body: { account_id: acc, action: "hidename" } });
  const rTips = await callHub({ path: "/api/hub/tips?view=pending", actor: comActor });
  const rTipAct = await callHub({ method: "POST", path: "/api/hub/tips/1/action", actor: comActor, body: { action: "approve" } });
  check("presets and tips round-trip", rPresets.status === 200 && rPresetAct.status === 200 && rAuthorAct.status === 200 && rTips.status === 200 && rTipAct.status === 200);
}

// ---------- 5. Notices ----------
{
  const noticeActor = { login: "noticer", name: "Notice Admin", role: "writer", scopes: ["notices:write"] };
  const rPrevBad = await callHub({ method: "POST", path: "/api/hub/notices/preview", actor: noticeActor, body: { level: "info", text: "" } });
  const rPrevOk = await callHub({ method: "POST", path: "/api/hub/notices/preview", actor: noticeActor, body: { level: "info", text: "Preview text" } });
  check("notices preview validates and returns structured result",
    rPrevBad.status === 200 && rPrevBad.json?.ok === false && Boolean(rPrevBad.json?.errors?.text)
    && rPrevOk.status === 200 && rPrevOk.json?.ok === true && rPrevOk.json?.notice?.text === "Preview text");
  const rPub = await callHub({ method: "POST", path: "/api/hub/notices/publish", actor: noticeActor, body: { level: "info", text: "Scheduled maintenance tonight" } });
  const rList = await callHub({ path: "/api/hub/notices", actor: noticeActor });
  const noticeId = rPub.json?.notice?.id;
  const rWithdraw = await callHub({ method: "POST", path: `/api/hub/notices/${noticeId}/withdraw`, actor: noticeActor, body: {} });
  check("notices publish, list, withdraw round-trip", rPub.status === 200 && rList.json?.notices?.length === 1 && rWithdraw.status === 200);
}

// ---------- 6. Players, Teams, Logos, Streamers, Recommend, Events, Publish ----------
{
  const rosterActor = { login: "roster", name: "Roster Ed", role: "writer", scopes: ["esports:roster"] };
  const schedActor = { login: "sched", name: "Sched Ed", role: "writer", scopes: ["esports:schedule"] };
  const streamActor = { login: "strm", name: "Stream Ed", role: "writer", scopes: ["esports:streamers"] };
  const pubActor = { login: "pub", name: "Publisher", role: "writer", scopes: ["esports:publish"] };

  const rAddP = await callHub({ method: "POST", path: "/api/hub/players/add", actor: rosterActor, body: { name: "P1", team: "TeamA", platform: "douyu", room: "10001" } });
  const p1Id = rAddP.json?.item?.id;
  check("add player via hub", rAddP.status === 200 && Boolean(p1Id));

  const rImpP = await callHub({ method: "POST", path: "/api/hub/players/import", actor: rosterActor, body: { table: "P2\tTeamB\thuya\t20002" } });
  check("import players via hub", rImpP.status === 200 && rImpP.json?.added === 1);

  const rRooms = await callHub({ method: "POST", path: "/api/hub/players/rooms", actor: rosterActor, body: { items: [{ id: p1Id, platform: "douyu", room: "10002" }] } });
  check("bulk save player rooms via hub", rRooms.status === 200 && rRooms.json?.updated === 1);

  const rSaveP = await callHub({ method: "POST", path: `/api/hub/players/${p1Id}/save`, actor: rosterActor, body: { name: "P1", team: "TeamA", platform: "douyu", room: "10003" } });
  const rMoveP = await callHub({ method: "POST", path: `/api/hub/players/${p1Id}/move`, actor: rosterActor, body: { team: "TeamC" } });
  const rRenameT = await callHub({ method: "POST", path: "/api/hub/teams/rename", actor: rosterActor, body: { from: "TeamC", to: "TeamA" } });
  const rRegions = await callHub({ method: "POST", path: "/api/hub/teams/regions", actor: rosterActor, body: { regions: { TeamA: "apac_s" } } });
  check("player save/move and team rename/regions", rSaveP.status === 200 && rMoveP.status === 200 && rRenameT.status === 200 && rRegions.status === 200);

  // Logos (library + JSON base64 upload + multipart upload + pick + remove)
  await env.DATA.put(LIBRARY_INDEX, JSON.stringify({ version: 1, items: [{ page: "TeamA", name: "TeamA", file: "abcd1234.png", w: 1, h: 1 }] }));
  await env.DATA.put(libraryKey("abcd1234.png"), TINY_PNG);
  const rLogos = await callHub({ path: "/api/hub/logos?team=TeamA&q=TeamA", actor: rosterActor });
  const rLibImg = await callHub({ path: "/api/hub/logo-library/abcd1234.png", actor: rosterActor });
  const rPickLogo = await callHub({ method: "POST", path: "/api/hub/logo/pick", actor: rosterActor, body: { team: "TeamA", file: "abcd1234.png" } });
  const rRemLogo = await callHub({ method: "POST", path: "/api/hub/logo/remove", actor: rosterActor, body: { team: "TeamA" } });
  const rBulkLogo = await callHub({ method: "POST", path: "/api/hub/logos/bulk", actor: rosterActor, body: { picks: [{ team: "TeamA", file: "abcd1234.png" }] } });
  const pngB64 = btoa(String.fromCharCode(...TINY_PNG));
  const rUploadJson = await callHub({ method: "POST", path: "/api/hub/logo/upload", actor: rosterActor, body: { team: "TeamB", filename: "b.png", content_type: "image/png", data_base64: pngB64 } });
  const fd = new FormData();
  fd.set("team", "TeamB");
  fd.set("file", new File([TINY_PNG], "b.png", { type: "image/png" }));
  const rUploadMp = await callHub({ method: "POST", path: "/api/hub/logo/upload", actor: rosterActor, body: fd });
  check("logos library, pick, remove, bulk, json & multipart upload",
    rLogos.status === 200 && rLibImg.status === 200 && rPickLogo.status === 200 && rRemLogo.status === 200
    && rBulkLogo.status === 200 && rUploadJson.status === 200 && rUploadMp.status === 200);

  // Streamers & Recommend
  const rAddS = await callHub({ method: "POST", path: "/api/hub/streamers/add", actor: streamActor, body: { name: "S1", platform: "bilibili", room: "55555" } });
  const sId = rAddS.json?.item?.id;
  const rSaveS = await callHub({ method: "POST", path: `/api/hub/streamers/${sId}/save`, actor: streamActor, body: { name: "S1-edit", platform: "bilibili", room: "55555" } });
  const rListS = await callHub({ path: "/api/hub/streamers", actor: streamActor });
  statsDb.run("INSERT INTO streamer_recommend (id, kind, url, platform, room, reason, author, status, created_at) VALUES (1, 'streamer', 'https://live.bilibili.com/77777', 'bilibili', '77777', 'good', 'u1', 'pending', '2026-12-09T00:00:00Z')");
  const rRecList = await callHub({ path: "/api/hub/recommend?view=pending", actor: streamActor });
  const rRecApprove = await callHub({ method: "POST", path: "/api/hub/recommend/1", actor: streamActor, body: { action: "approve", target: "streamer", name: "S2", platform: "bilibili", room: "77777" } });
  const rDelS = await callHub({ method: "POST", path: `/api/hub/streamers/${sId}/delete`, actor: streamActor, body: {} });
  check("streamers & recommend round-trip",
    rAddS.status === 200 && rSaveS.status === 200 && rListS.json?.items?.length === 1
    && rRecList.status === 200 && rRecApprove.status === 200 && rDelS.status === 200);

  // Events
  const rAddE = await callHub({ method: "POST", path: "/api/hub/events/add", actor: schedActor, body: { type: "联赛", name: "Split 1", stage: "Finals", start: "2026-12-10 18:00", end: "2026-12-10 22:00", teams: ["TeamA", "TeamB"] } });
  const eId = rAddE.json?.item?.id;
  const rListE = await callHub({ path: "/api/hub/events", actor: schedActor });
  const rSaveE = await callHub({ method: "POST", path: `/api/hub/events/${eId}/save`, actor: schedActor, body: { type: "联赛", name: "Split 1", stage: "Finals 2", start: "2026-12-10 18:00", end: "2026-12-10 22:00", teams: ["TeamA", "TeamB"] } });
  check("events add/list/save", rAddE.status === 200 && rListE.json?.events?.length === 1 && rSaveE.status === 200);

  // Publish
  const rPubPreview = await callHub({ path: "/api/hub/publish", actor: rosterActor });
  check("roster can read publish preview with can_publish=false", rPubPreview.status === 200 && rPubPreview.json?.can_publish === false);
  const rPubDenied = await callHub({ method: "POST", path: "/api/hub/publish/official", actor: rosterActor, body: {} });
  check("403 on publish/official without esports:publish", rPubDenied.status === 403);
  const rPubTest = await callHub({ method: "POST", path: "/api/hub/publish/test", actor: pubActor, body: {} });
  const rPubOff = await callHub({ method: "POST", path: "/api/hub/publish/official", actor: pubActor, body: {} });
  const rPubPlat = await callHub({ method: "POST", path: "/api/hub/publish/platform", actor: pubActor, body: { target: "official", platform: "twitch", on: false } });
  check("publish test, official, and platform switch", rPubTest.status === 200 && rPubOff.status === 200 && rPubPlat.status === 200);

  // Audit log checks actor display name
  const rLog = await callHub({ path: "/api/hub/log?limit=10", actor: pubActor });
  check("audit log records actor display names", rLog.status === 200 && rLog.json.items.some((x) => x.by === "Publisher"));

  // Cleanup event & players
  const rDelE = await callHub({ method: "POST", path: `/api/hub/events/${eId}/delete`, actor: schedActor, body: {} });
  const rDelP = await callHub({ method: "POST", path: `/api/hub/players/${p1Id}/delete`, actor: rosterActor, body: {} });
  check("event & player delete", rDelE.status === 200 && rDelP.status === 200);
}

// ---------- 7. Liquipedia & Pros ----------
{
  const lpActor = { login: "lped", name: "LP Editor", role: "writer", scopes: ["esports:lp"] };
  await env.DATA.put(LP_INDEX, JSON.stringify({ players: {}, teams: {} }));
  await env.DATA.put(LP_STATE, JSON.stringify({ queue: [], cursor: 0 }));

  const rLp = await callHub({ path: "/api/hub/liquipedia", actor: lpActor });
  const rTrack = await callHub({ method: "POST", path: "/api/hub/liquipedia/track", actor: lpActor, body: { page: "ALGS/2026/Split_1" } });
  const rUntrack = await callHub({ method: "POST", path: "/api/hub/liquipedia/untrack", actor: lpActor, body: { page: "ALGS/2026/Split_1" } });
  const rRefresh = await callHub({ method: "POST", path: "/api/hub/liquipedia/refresh", actor: lpActor, body: {} });
  const rPros = await callHub({ path: "/api/hub/pros", actor: lpActor });
  const rNewPro = await callHub({ method: "POST", path: "/api/hub/pros/new", actor: lpActor, body: { id: "ProX", name: "Real X", team: "TeamX", nats: "China", status: "active" } });
  const proPage = rNewPro.json?.page;
  const rGetPro = await callHub({ path: `/api/hub/pros/${encodeURIComponent(proPage)}`, actor: lpActor });
  const rSavePro = await callHub({ method: "POST", path: `/api/hub/pros/${encodeURIComponent(proPage)}/save`, actor: lpActor, body: { id: "ProX", name: "Real X2", team: "TeamX", nats: "China", status: "active" } });
  const rDelPro = await callHub({ method: "POST", path: `/api/hub/pros/${encodeURIComponent(proPage)}/delete`, actor: lpActor, body: {} });
  check("liquipedia & pros round-trip",
    rLp.status === 200 && rTrack.status === 200 && rUntrack.status === 200 && rRefresh.status === 200
    && rPros.status === 200 && rNewPro.status === 200 && rGetPro.status === 200 && rSavePro.status === 200 && rDelPro.status === 200);
}

// ---------- 8. Pool & Strict Owner-Only Lock ----------
{
  const poolMgr = { login: "pmgr", name: "Pool Mgr", role: "maintainer", scopes: ["pool:manage", "*"] };
  const rPool = await callHub({ path: "/api/hub/pool", actor: poolMgr });
  check("maintainer with pool:manage can view pool with can_purge=false", rPool.status === 200 && rPool.json?.can_purge === false);

  const rKeyCreate = await callHub({ method: "POST", path: "/api/hub/pool/keys", actor: poolMgr, body: { name: "Trainer1" } });
  const keyId = rKeyCreate.json?.key?.id;
  const rKeyRevoke = await callHub({ method: "POST", path: `/api/hub/pool/keys/${keyId}/revoke`, actor: poolMgr, body: {} });
  const rCampAdd = await callHub({ method: "POST", path: "/api/hub/pool/campaigns", actor: poolMgr, body: { action: "add", title: "Need 16:11", aspect: "16:11" } });
  const campId = rCampAdd.json?.id;
  const rCampEdit = await callHub({ method: "POST", path: "/api/hub/pool/campaigns", actor: poolMgr, body: { action: "edit", id: campId, title: "Need 16:11 v2" } });
  const rCampOff = await callHub({ method: "POST", path: "/api/hub/pool/campaigns", actor: poolMgr, body: { action: "off", id: campId } });
  const rCampDel = await callHub({ method: "POST", path: "/api/hub/pool/campaigns", actor: poolMgr, body: { action: "delete", id: campId } });
  check("pool keys and campaigns CRUD", rKeyCreate.status === 200 && rKeyRevoke.status === 200 && rCampAdd.status === 200 && rCampEdit.status === 200 && rCampOff.status === 200 && rCampDel.status === 200);

  // STRICT OWNER-ONLY LOCK on /api/hub/pool/purge-evo
  const rPurgeNonOwner = await callHub({ method: "POST", path: "/api/hub/pool/purge-evo", actor: FULL_MAINTAINER, body: {} });
  check("403 on pool/purge-evo for non-owner even with * scope", rPurgeNonOwner.status === 403 && rPurgeNonOwner.json?.error === "forbidden");

  const rPurgeOwner = await callHub({ method: "POST", path: "/api/hub/pool/purge-evo", actor: OWNER, body: {} });
  check("200 on pool/purge-evo for owner", rPurgeOwner.status === 200 && rPurgeOwner.json?.deleted === 200 && rPurgeOwner.json?.left === 300);
}

// ---------- 9. Nonce Cleanup Pagination & waitUntil ----------
{
  now += 6 * 60 * 1000;
  const activeKeys = [];
  for (let i = 0; i < 220; i++) {
    const key = `_hub_nonces/0000-active-${String(i).padStart(3, "0")}`;
    activeKeys.push(key);
    await env.DATA.put(key, String(now + 60 * 1000), { customMetadata: { exp: String(now + 60 * 1000) } });
  }
  const expiredKeys = [
    "_hub_nonces/zzz-expired-001",
    "_hub_nonces/zzz-expired-002",
    "_hub_nonces/zzz-expired-003",
  ];
  for (const key of expiredKeys) {
    await env.DATA.put(key, String(now - 1000), { customMetadata: { exp: String(now - 1000) } });
  }

  const rPaginated = await callHub({ path: "/api/hub/overview", actor: OWNER, nonce: "paginated-cleanup-nonce-01" });
  const remainingExpired = expiredKeys.filter((k) => env.DATA.objects.has(k));
  const keptActive = env.DATA.objects.has(activeKeys[0]) && env.DATA.objects.has(activeKeys[219]);
  check(
    `paginated nonce cleanup removes expired keys past page 1 (status=${rPaginated.status}, remainingExpired=${remainingExpired.length}, keptActive=${keptActive})`,
    rPaginated.status === 200 && remainingExpired.length === 0 && keptActive,
  );
  await env.DATA.delete(activeKeys);

  now += 6 * 60 * 1000;
  const wuExpiredKey = "_hub_nonces/waituntil-expired-001";
  await env.DATA.put(wuExpiredKey, String(now - 1000), { customMetadata: { exp: String(now - 1000) } });
  const waitUntilPromises = [];
  const delayedBucket = {
    get: (...args) => env.DATA.get(...args),
    put: (...args) => env.DATA.put(...args),
    delete: (...args) => env.DATA.delete(...args),
    async list(opts) {
      await new Promise((resolve) => setTimeout(resolve, 20));
      return env.DATA.list(opts);
    },
  };
  const rWaitUntil = await callHub(
    { path: "/api/hub/overview", actor: OWNER, nonce: "waituntil-cleanup-nonce-01" },
    { ...env, DATA: delayedBucket },
    { waitUntil(p) { waitUntilPromises.push(p); } },
  );
  const stillPresentOnReturn = env.DATA.objects.has(wuExpiredKey);
  await Promise.all(waitUntilPromises);
  const deletedAfterWaitUntil = !env.DATA.objects.has(wuExpiredKey);
  check(
    `nonce cleanup offloaded to ctx.waitUntil without blocking response (status=${rWaitUntil.status}, registered=${waitUntilPromises.length}, stillPresentOnReturn=${stillPresentOnReturn}, deletedAfterWaitUntil=${deletedAfterWaitUntil})`,
    rWaitUntil.status === 200 && waitUntilPromises.length === 1 && stillPresentOnReturn && deletedAfterWaitUntil,
  );
}

// ---------- 10. Streaming Body Size Cap ----------
{
  const makeOversizedStreamRequest = (extraHeaders = {}) => {
    let chunksPulled = 0;
    let bytesPulled = 0;
    let cancelled = false;
    const stream = new ReadableStream({
      pull(controller) {
        if (chunksPulled >= 16) {
          controller.close();
          return;
        }
        chunksPulled += 1;
        bytesPulled += 65536;
        controller.enqueue(new Uint8Array(65536).fill(0x61));
      },
      cancel() {
        cancelled = true;
      },
    });
    const req = new Request(`${ORIGIN}/api/hub/overview`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Hub-Ts": String(Math.floor(now / 1000)),
        "X-Hub-Nonce": `cap-stream-nonce-${String(nonceSeq++).padStart(6, "0")}`,
        "X-Hub-Actor": b64url(JSON.stringify({ login: "probe", role: "viewer", scopes: [] })),
        "X-Hub-Sig": "0".repeat(64),
        ...extraHeaders,
      },
      body: stream,
      duplex: "half",
    });
    return { req, stats: () => ({ chunksPulled, bytesPulled, cancelled }) };
  };

  const chunked = makeOversizedStreamRequest();
  const resChunked = await handle(chunked.req, env, now);
  const jsonChunked = await resChunked.json();
  const stChunked = chunked.stats();
  check(
    `oversized chunked stream rejected early without full buffering (status=${resChunked.status}, bytesPulled=${stChunked.bytesPulled}, cancelled=${stChunked.cancelled})`,
    resChunked.status === 400 && jsonChunked?.error === "提交的内容太长了"
    && stChunked.bytesPulled <= 393216 && stChunked.cancelled === true,
  );

  const explicitLen = makeOversizedStreamRequest({ "Content-Length": String(1024 * 1024) });
  const resExplicit = await handle(explicitLen.req, env, now);
  const jsonExplicit = await resExplicit.json();
  const stExplicit = explicitLen.stats();
  check(
    `oversized explicit Content-Length stream cancelled immediately (status=${resExplicit.status}, bytesPulled=${stExplicit.bytesPulled}, cancelled=${stExplicit.cancelled})`,
    resExplicit.status === 400 && jsonExplicit?.error === "提交的内容太长了"
    && stExplicit.bytesPulled <= 65536 && stExplicit.cancelled === true,
  );

  // Exact 256 KiB boundary succeeds; 256 KiB + 1 byte is rejected
  const MAX_BODY = 256 * 1024;
  const noticeActor = { login: "noticer", name: "Notice Admin", role: "writer", scopes: ["notices:write"] };
  const baseStr = JSON.stringify({ level: "info", text: "Boundary ok", pad: "" });
  const padLen = MAX_BODY - new TextEncoder().encode(baseStr).byteLength;
  const exactPayload = JSON.stringify({ level: "info", text: "Boundary ok", pad: "a".repeat(padLen) });
  check("exact boundary payload is 256 KiB", new TextEncoder().encode(exactPayload).byteLength === MAX_BODY);

  const rExact = await callHub({
    method: "POST",
    path: "/api/hub/notices/preview",
    actor: noticeActor,
    body: exactPayload,
    headers: { "Content-Type": "application/json" },
  });
  check(
    `exact 256 KiB signed POST succeeds (status=${rExact.status}, ok=${rExact.json?.ok})`,
    rExact.status === 200 && rExact.json?.ok === true && rExact.json?.notice?.text === "Boundary ok",
  );

  const overOnePayload = JSON.stringify({ level: "info", text: "Boundary ok", pad: "a".repeat(padLen + 1) });
  const rOverOne = await callHub({
    method: "POST",
    path: "/api/hub/notices/preview",
    actor: noticeActor,
    body: overOnePayload,
    headers: { "Content-Type": "application/json" },
  });
  check(
    `256 KiB + 1 byte POST rejected (status=${rOverOne.status}, error=${rOverOne.json?.error})`,
    rOverOne.status === 400 && rOverOne.json?.error === "提交的内容太长了",
  );
}
