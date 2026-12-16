// Signed JSON API for external hub integration (/api/hub/*).
// Stateless HMAC-SHA256 request authentication with timestamp, nonce replay protection, and scoped actor model.

import { readCappedBytes } from "../relay/body.js";
import { Refuse } from "./auth.js";
import {
  addEvent, addPlayer, deleteEvent, deletePlayer, events, forgetRooms, importEventRows, importPlayerRows,
  mergeTeam, movePlayer, players, published, recentLog, renameTeam, saveEvent, savePlayer, savedRooms,
  saveRooms, teamsOf,
} from "./data.js";
import { PLATFORMS, importEvents, importPlayers } from "./esports.js";
import { VIEWS as FEEDBACK_VIEWS, deleteFeedback, feedbackCounts, feedbackList, feedbackPost, hideFeedback, logExpired, logFile as feedbackLog, saveFeedback } from "./feedback.js";
import { LOGO_FILE, autoMatches, library, libraryKey, pickLogo, pickMany, removeLogo, search, suggest, teamLogos, uploadLogo } from "./logos.js";
import { addFromLiquipedia, eventEntries, fillCandidates, fillStreams, teamEntries } from "./lpimport.js";
import {
  addTracked, confirmMatch, index, pending, pendingCount, progress, rejectMatch, rejects, removeTracked,
  requestRefresh, resultsOf, squadsOf, state, tracked,
} from "./lpsync.js";
import { createPro, deletePro, manualPros, onLiquipedia, savePro, visible } from "./manualpros.js";
import { MAX_NOTICES, fromForm as noticeForm, live as liveNotices, publishNotice, withdrawNotice } from "./notices.js";
import { merged, overrides, removeOverride, resolveConflict, setOverride } from "./overrides.js";
import { createPoolKey, poolKeys, revokePoolKey } from "./poolkeys.js";
import { VIEWS as PRESET_VIEWS, authorAction, presetAction, presetCounts, presetList } from "./presets.js";
import { describe, preview, publish, setPlatform, unpublished } from "./publish.js";
import { VIEWS as RECOMMEND_VIEWS, alreadyListed, recommendCounts, recommendList, recommendRow, setRecommend } from "./recommend.js";
import { daily, isoDay, series, usageByVersion } from "./statsroll.js";
import { addStreamer, deleteStreamer, saveStreamer, streamers } from "./streamers.js";
import { NONE, REGIONS, deletePlayers, deleteTeams, saveRegions, teamOverview, teamRegions } from "./teams.js";
import { VIEWS as TIP_VIEWS, tipAction, tipCounts, tipList } from "./tips.js";

const SEC_HEADERS = {
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
  "X-Robots-Tag": "noindex, nofollow",
};

const ROLES = new Set(["owner", "maintainer", "writer", "viewer", "none"]);
const NONCE_RE = /^[A-Za-z0-9_-]{16,64}$/;
const HEX64_RE = /^[0-9a-f]{64}$/;
const NONCE_TTL_MS = 120 * 1000;
const NONCE_PREFIX = "_hub_nonces/";
const NONCE_CLEANUP_INTERVAL_MS = 5 * 60 * 1000;
const NONCE_CLEANUP_PAGE_LIMIT = 200;
const NONCE_CLEANUP_MAX_PAGES = 5;
const MAX_BODY_BYTES = 256 * 1024;
const BEIJING_MS = 8 * 3600 * 1000;
const DAY_MS = 24 * 3600 * 1000;

const seenNonces = new Map();
let lastNonceCleanup = 0;
let nonceCleanupCursor = undefined;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...SEC_HEADERS, "Content-Type": "application/json; charset=utf-8" },
  });
}

function pruneNonces(now) {
  for (const [k, exp] of seenNonces) {
    if (exp <= now) seenNonces.delete(k);
  }
}

async function claimNonceInR2(bucket, nonce, now) {
  const key = `${NONCE_PREFIX}${nonce}`;
  const exp = now + NONCE_TTL_MS;
  const opts = { onlyIf: { etagDoesNotMatch: "*" }, customMetadata: { exp: String(exp) } };
  const created = await bucket.put(key, String(exp), opts);
  if (created !== null) return true;

  // Existing object: only reclaim if its TTL has already expired (CAS on etag to stay atomic).
  const existing = await bucket.get(key);
  if (!existing) {
    return (await bucket.put(key, String(exp), opts)) !== null;
  }
  const existingExp = Number.parseInt((await existing.text()).trim(), 10);
  if (!Number.isFinite(existingExp) || existingExp > now) {
    return false;
  }
  const reclaimed = await bucket.put(key, String(exp), {
    onlyIf: { etagMatches: existing.etag },
    customMetadata: { exp: String(exp) },
  });
  return reclaimed !== null;
}

async function maybeCleanupExpiredNonces(bucket, now) {
  if (typeof bucket?.list !== "function" || typeof bucket?.delete !== "function") return;
  if (lastNonceCleanup && now - lastNonceCleanup < NONCE_CLEANUP_INTERVAL_MS) return;
  lastNonceCleanup = now;
  try {
    let cursor = nonceCleanupCursor;
    for (let page = 0; page < NONCE_CLEANUP_MAX_PAGES; page++) {
      const opts = { prefix: NONCE_PREFIX, include: ["customMetadata"], limit: NONCE_CLEANUP_PAGE_LIMIT };
      if (cursor) opts.cursor = cursor;
      const listed = await bucket.list(opts);
      const expired = [];
      for (const obj of listed?.objects ?? []) {
        const exp = Number.parseInt(obj.customMetadata?.exp ?? "", 10);
        if (Number.isFinite(exp)) {
          if (exp <= now) expired.push(obj.key);
        } else if (obj.uploaded instanceof Date && obj.uploaded.getTime() + NONCE_TTL_MS <= now) {
          expired.push(obj.key);
        }
      }
      if (expired.length) await bucket.delete(expired);
      if (!listed?.truncated || !listed?.cursor) {
        cursor = undefined;
        break;
      }
      cursor = listed.cursor;
    }
    nonceCleanupCursor = cursor;
  } catch (err) {
    nonceCleanupCursor = undefined;
    console.error("[hub_api] nonce cleanup failed:", err);
  }
}

function hexOf(buffer) {
  return [...new Uint8Array(buffer)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function constantTimeEqual(aStr, bStr) {
  const a = new TextEncoder().encode(aStr);
  const b = new TextEncoder().encode(bStr);
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

function parseActor(b64) {
  if (!b64 || typeof b64 !== "string" || !/^[A-Za-z0-9_-]+$/.test(b64)) return null;
  try {
    const padded = b64.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (b64.length % 4)) % 4);
    const bin = atob(padded);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    const obj = JSON.parse(text);
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) return null;
    if (typeof obj.login !== "string") return null;
    const login = obj.login.trim();
    if (!login || login.length > 64) return null;
    if (obj.name !== undefined && typeof obj.name !== "string") return null;
    if (!ROLES.has(obj.role)) return null;
    if (!Array.isArray(obj.scopes) || obj.scopes.length > 50) return null;
    if (!obj.scopes.every((s) => typeof s === "string")) return null;
    return {
      login,
      name: typeof obj.name === "string" ? obj.name : login,
      role: obj.role,
      scopes: obj.scopes,
    };
  } catch {
    return null;
  }
}

function isOwner(actor) {
  return actor.role === "owner";
}

function hasScope(actor, scope) {
  return isOwner(actor) || actor.scopes.includes("*") || actor.scopes.includes(scope);
}

function hasAnyScope(actor, scopes) {
  return scopes.some((s) => hasScope(actor, s));
}

function requireAnyScope(actor, scopes) {
  if (hasAnyScope(actor, scopes)) return null;
  return json({ ok: false, error: "forbidden", required: scopes }, 403);
}

function virtualMe(actor) {
  const name = (actor.name || actor.login).trim() || actor.login;
  return {
    id: `gh:${actor.login}`,
    name,
    login: actor.login,
    role: isOwner(actor) ? "admin" : "editor",
    publish: hasScope(actor, "esports:publish"),
  };
}

async function verifyRequest(request, env, url, now, ctx = null) {
  const secret = env.HUB_SIGNING_SECRET;
  if (typeof secret !== "string" || secret.length < 32) {
    return { error: json({ ok: false, error: "hub_not_configured" }, 503) };
  }

  const tsRaw = request.headers.get("X-Hub-Ts") ?? "";
  if (!/^-?\d+$/.test(tsRaw)) {
    return { error: json({ ok: false, error: "timestamp_expired" }, 401) };
  }
  const ts = Number.parseInt(tsRaw, 10);
  if (!Number.isSafeInteger(ts) || Math.abs(Math.floor(now / 1000) - ts) > 60) {
    return { error: json({ ok: false, error: "timestamp_expired" }, 401) };
  }

  const nonce = request.headers.get("X-Hub-Nonce") ?? "";
  if (!NONCE_RE.test(nonce)) {
    return { error: json({ ok: false, error: "bad_nonce" }, 401) };
  }

  const actorB64 = request.headers.get("X-Hub-Actor") ?? "";
  const actor = parseActor(actorB64);
  if (!actor) {
    return { error: json({ ok: false, error: "bad_actor" }, 401) };
  }

  const sig = request.headers.get("X-Hub-Sig") ?? "";
  if (!HEX64_RE.test(sig)) {
    return { error: json({ ok: false, error: "bad_signature" }, 401) };
  }

  const rawBody = request.method === "GET" || request.method === "HEAD"
    ? new Uint8Array(0)
    : await readCappedBytes(request, MAX_BODY_BYTES);
  if (rawBody === null) {
    throw new Refuse("提交的内容太长了");
  }

  const bodySha256Hex = hexOf(await crypto.subtle.digest("SHA-256", rawBody));
  const payload = `${request.method}\n${url.pathname}${url.search}\n${ts}\n${nonce}\n${actorB64}\n${bodySha256Hex}`;
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const expected = hexOf(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(payload)));
  if (!constantTimeEqual(sig, expected)) {
    return { error: json({ ok: false, error: "bad_signature" }, 401) };
  }

  if (seenNonces.size > 1000) pruneNonces(now);
  const existingExp = seenNonces.get(nonce);
  if (existingExp !== undefined && existingExp > now) {
    return { error: json({ ok: false, error: "nonce_replayed" }, 401) };
  }

  if (!(await claimNonceInR2(env.DATA, nonce, now))) {
    seenNonces.set(nonce, now + NONCE_TTL_MS);
    return { error: json({ ok: false, error: "nonce_replayed" }, 401) };
  }
  seenNonces.set(nonce, now + NONCE_TTL_MS);
  if (typeof ctx?.waitUntil === "function") {
    ctx.waitUntil(maybeCleanupExpiredNonces(env.DATA, now));
  } else {
    await maybeCleanupExpiredNonces(env.DATA, now);
  }
  return { actor, rawBody };
}

function parseJsonBody(rawBody) {
  if (!rawBody.byteLength) return {};
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(rawBody);
    const parsed = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Refuse("请求体必须是 JSON 对象");
    }
    return parsed;
  } catch (err) {
    if (err instanceof Refuse) throw err;
    throw new Refuse("JSON 格式不对");
  }
}

function decodeBase64(b64) {
  try {
    const clean = String(b64 ?? "").replace(/^data:[^;]+;base64,/, "").trim();
    const bin = atob(clean);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes.buffer;
  } catch {
    throw new Refuse("图片数据格式不对");
  }
}

function decodeParam(raw) {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

function paginate(rows, url, defaultSize = 50) {
  const page = Math.max(1, Number.parseInt(url.searchParams.get("page") ?? "1", 10) || 1);
  const size = Math.min(200, Math.max(1, Number.parseInt(url.searchParams.get("page_size") ?? String(defaultSize), 10) || defaultSize));
  const total = rows.length;
  const items = rows.slice((page - 1) * size, page * size);
  return { items, page, total };
}

async function handleOverview(env, actor, now) {
  const bucket = env.DATA;
  const out = {
    ok: true,
    scopes_effective: isOwner(actor) ? ["*"] : [...actor.scopes],
  };

  if (hasAnyScope(actor, ["esports:publish", "esports:roster", "esports:schedule", "esports:streamers"])) {
    out.unpublished = await unpublished(env, now);
  }
  if (hasAnyScope(actor, ["esports:roster", "esports:publish", "esports:lp"])) {
    const playerItems = await players(bucket);
    out.players = playerItems.length;
    out.teams = teamsOf(playerItems).size;
    if (hasAnyScope(actor, ["esports:lp", "esports:roster"])) {
      const [idx, no, ov, mp] = await Promise.all([index(bucket), rejects(bucket), overrides(bucket), manualPros(bucket)]);
      out.lpPending = pendingCount(pending(playerItems, idx, no, ov, mp));
    }
  }
  if (hasAnyScope(actor, ["esports:schedule", "esports:publish"])) {
    out.events = (await events(bucket)).length;
  }
  if (hasAnyScope(actor, ["esports:streamers", "esports:publish"])) {
    out.streamers = (await streamers(bucket)).length;
  }
  if (hasScope(actor, "esports:streamers") && env.STATS) {
    out.recommend = await recommendCounts(env);
  }
  if (hasAnyScope(actor, ["feedback:read", "feedback:write"]) && env.STATS) {
    out.feedback = await feedbackCounts(env);
  }
  if (hasScope(actor, "community:presets") && env.COMMUNITY) {
    const [pCounts, tCounts] = await Promise.all([presetCounts(env), tipCounts(env)]);
    out.presets = pCounts;
    out.tips = tCounts;
  }
  if (hasScope(actor, "notices:write") && env.PUBLIC) {
    out.notices = (await liveNotices(env.PUBLIC)).notices.length;
  }
  if (hasScope(actor, "stats:read")) {
    const yesterday = isoDay(now + BEIJING_MS - DAY_MS);
    const dayStats = (await daily(bucket)).days[yesterday];
    out.yesterday = yesterday;
    out.yesterday_dau = dayStats?.dau ?? null;
  }
  if (hasAnyScope(actor, [
    "audit:read", "esports:publish", "esports:roster", "esports:schedule",
    "esports:streamers", "esports:lp", "notices:write", "pool:manage",
  ])) {
    out.recent_log = await recentLog(bucket, 10);
  }
  return json(out);
}

async function handleStats(bucket, url, now) {
  const rangeParam = url.searchParams.get("range");
  const range = ["30", "90", "all"].includes(rangeParam) ? rangeParam : "30";
  const doc = await daily(bucket);
  const today = isoDay(now + BEIJING_MS);
  const yesterday = isoDay(now + BEIJING_MS - DAY_MS);
  const first = doc.first;

  if (!first || !Object.keys(doc.days).length) {
    return json({ ok: true, empty: true, range, computed_at: doc.computedAt ?? 0, series: [], kpis: null, tiers: null, versions: [], usage: [] });
  }

  const span = range === "all" ? null : Number(range);
  const from = span ? isoDay(Date.parse(`${today}T00:00:00Z`) - (span - 1) * DAY_MS) : first;
  const rows = series(doc, from < first ? first : from, today);
  const day = (d) => doc.days[d];
  const week = Array.from({ length: 7 }, (_, i) => isoDay(Date.parse(`${yesterday}T00:00:00Z`) - i * DAY_MS)).map(day).filter(Boolean);
  const avg7d = week.length ? week.reduce((s, x) => s + x.dau, 0) / week.length : null;
  const totalFresh = Object.values(doc.days).reduce((s, x) => s + (x.fresh ?? 0), 0);
  const y = day(yesterday);
  const before = day(isoDay(Date.parse(`${yesterday}T00:00:00Z`) - DAY_MS));

  const latest = [yesterday, ...Object.keys(doc.days).sort().reverse()].find((d) => d <= yesterday && day(d)?.dau);
  const versions = latest ? Object.entries(day(latest).versions ?? {}).map(([version, count]) => ({ version, count })) : [];
  const usage = Object.entries(usageByVersion(rows.filter((r) => !r.missing))).map(([version, u]) => ({ version, ...u }));

  return json({
    ok: true,
    empty: false,
    range,
    today,
    yesterday,
    first,
    computed_at: doc.computedAt ?? 0,
    kpis: {
      yesterday_dau: y?.dau ?? null,
      prev_day_dau: before?.dau ?? null,
      avg_7d_dau: avg7d,
      yesterday_games: y?.games ?? null,
      yesterday_players: y?.players ?? null,
      total_fresh: totalFresh,
    },
    series: rows,
    tiers: doc.tiers ?? null,
    versions_day: latest ?? null,
    versions,
    usage,
  });
}

export async function hubApi(request, env, url, now = Date.now(), ctx = null) {
  try {
    const auth = await verifyRequest(request, env, url, now, ctx);
    if (auth.error) return auth.error;
    const { actor, rawBody } = auth;
    const me = virtualMe(actor);
    const bucket = env.DATA;
    const path = url.pathname;
    const method = request.method;
    const body = () => parseJsonBody(rawBody);

    // 1. Overview / Log / Stats
    if (path === "/api/hub/overview" && method === "GET") {
      return await handleOverview(env, actor, now);
    }
    if (path === "/api/hub/log" && method === "GET") {
      const denied = requireAnyScope(actor, ["audit:read", "esports:publish"]);
      if (denied) return denied;
      const limit = Math.min(200, Math.max(1, Number.parseInt(url.searchParams.get("limit") ?? "100", 10) || 100));
      return json({ ok: true, items: await recentLog(bucket, limit) });
    }
    if (path === "/api/hub/stats" && method === "GET") {
      const denied = requireAnyScope(actor, ["stats:read"]);
      if (denied) return denied;
      return await handleStats(bucket, url, now);
    }

    // 2. Feedback
    if (path === "/api/hub/feedback" && method === "GET") {
      const denied = requireAnyScope(actor, ["feedback:read", "feedback:write"]);
      if (denied) return denied;
      const v = url.searchParams.get("view");
      const view = Object.hasOwn(FEEDBACK_VIEWS, v) ? v : "open";
      const kind = url.searchParams.get("kind") ?? "";
      const q = (url.searchParams.get("q") ?? "").slice(0, 40);
      const [rows, counts] = await Promise.all([feedbackList(env, { view, kind, q }), feedbackCounts(env)]);
      const canLog = hasScope(actor, "feedback:log");
      const paged = paginate(rows, url);
      return json({
        ok: true,
        items: paged.items.map((item) => ({
          ...item,
          has_log: Boolean(item.log_code),
          log_expired: item.log_code ? logExpired(item, now) : false,
          log_code: canLog ? (item.log_code ?? null) : null,
        })),
        counts,
        views: FEEDBACK_VIEWS,
        page: paged.page,
        total: paged.total,
        can_write: hasScope(actor, "feedback:write"),
        can_log: canLog,
      });
    }
    const fbMatch = path.match(/^\/api\/hub\/feedback\/(\d{1,9})\/(save|hide|delete|log)$/);
    if (fbMatch) {
      const n = Number(fbMatch[1]);
      const action = fbMatch[2];
      if (action === "log" && method === "GET") {
        const denied = requireAnyScope(actor, ["feedback:log"]);
        if (denied) return denied;
        const file = await feedbackLog(env, n);
        if (!file) return json({ ok: false, error: "not_found" }, 404);
        return new Response(file.object.body, {
          headers: {
            ...SEC_HEADERS,
            "Content-Type": "application/zip",
            "Content-Disposition": `attachment; filename="feedback${n}_${file.code}.zip"`,
          },
        });
      }
      if (action !== "log" && method === "POST") {
        const denied = requireAnyScope(actor, ["feedback:write"]);
        if (denied) return denied;
        if (action === "save") {
          const b = body();
          let form = b;
          if (b.reply === undefined) {
            const existing = await feedbackPost(env, n);
            if (existing) form = { ...b, reply: existing.reply ?? "" };
          }
          const changed = await saveFeedback(env, me, n, form, now);
          if (b.clear_report) await hideFeedback(env, n, false, now);
          return json({ ok: true, changed: changed || Boolean(b.clear_report) });
        }
        if (action === "hide") {
          const b = body();
          const hide = b.hide === undefined ? true : Boolean(b.hide);
          await hideFeedback(env, n, hide, now);
          return json({ ok: true, hidden: hide });
        }
        await deleteFeedback(env, n);
        return json({ ok: true });
      }
      return json({ ok: false, error: "not_found" }, 404);
    }

    // 3. Presets & Tips
    if (path === "/api/hub/presets" && method === "GET") {
      const denied = requireAnyScope(actor, ["community:presets"]);
      if (denied) return denied;
      const v = url.searchParams.get("view");
      const view = Object.hasOwn(PRESET_VIEWS, v) ? v : "pending";
      const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
      const [rows, counts] = await Promise.all([presetList(env, view), presetCounts(env)]);
      const filtered = q ? rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q)) : rows;
      const paged = paginate(filtered, url);
      return json({ ok: true, items: paged.items, counts, views: PRESET_VIEWS, page: paged.page, total: paged.total });
    }
    const presetMatch = path.match(/^\/api\/hub\/presets\/(\d{1,9})\/action$/);
    if (presetMatch && method === "POST") {
      const denied = requireAnyScope(actor, ["community:presets"]);
      if (denied) return denied;
      const b = body();
      await presetAction(env, Number(presetMatch[1]), b.action ?? "");
      return json({ ok: true });
    }
    if (path === "/api/hub/presets/author" && method === "POST") {
      const denied = requireAnyScope(actor, ["community:presets"]);
      if (denied) return denied;
      const b = body();
      await authorAction(env, b.account_id ?? b.accountId ?? "", b.action ?? "");
      return json({ ok: true });
    }
    if (path === "/api/hub/tips" && method === "GET") {
      const denied = requireAnyScope(actor, ["community:presets"]);
      if (denied) return denied;
      const v = url.searchParams.get("view");
      const view = Object.hasOwn(TIP_VIEWS, v) ? v : "pending";
      const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
      const [rows, counts] = await Promise.all([tipList(env, view), tipCounts(env)]);
      const filtered = q ? rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q)) : rows;
      const paged = paginate(filtered, url);
      return json({ ok: true, items: paged.items, counts, views: TIP_VIEWS, page: paged.page, total: paged.total });
    }
    const tipMatch = path.match(/^\/api\/hub\/tips\/(\d{1,9})\/action$/);
    if (tipMatch && method === "POST") {
      const denied = requireAnyScope(actor, ["community:presets"]);
      if (denied) return denied;
      const b = body();
      await tipAction(env, Number(tipMatch[1]), b.action ?? "");
      return json({ ok: true });
    }

    // 4. Notices
    if (path === "/api/hub/notices" && method === "GET") {
      const denied = requireAnyScope(actor, ["notices:write"]);
      if (denied) return denied;
      const current = await liveNotices(env.PUBLIC);
      return json({ ok: true, notices: current.notices, broken: current.broken, MAX_NOTICES });
    }
    if (path === "/api/hub/notices/preview" && method === "POST") {
      const denied = requireAnyScope(actor, ["notices:write"]);
      if (denied) return denied;
      const { notice, errors } = noticeForm(body(), now);
      const ok = Object.keys(errors).length === 0;
      return json({ ok, notice: ok ? notice : null, errors });
    }
    if (path === "/api/hub/notices/publish" && method === "POST") {
      const denied = requireAnyScope(actor, ["notices:write"]);
      if (denied) return denied;
      const notice = await publishNotice(env, me, body(), now);
      return json({ ok: true, notice });
    }
    const noticeWithdraw = path.match(/^\/api\/hub\/notices\/([A-Za-z0-9_-]{1,40})\/withdraw$/);
    if (noticeWithdraw && method === "POST") {
      const denied = requireAnyScope(actor, ["notices:write"]);
      if (denied) return denied;
      const notice = await withdrawNotice(env, me, noticeWithdraw[1], now);
      return json({ ok: true, notice });
    }

    // 5. Recommend & Streamers
    if (path === "/api/hub/recommend" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:streamers"]);
      if (denied) return denied;
      const v = url.searchParams.get("view");
      const view = Object.hasOwn(RECOMMEND_VIEWS, v) ? v : "pending";
      const [rows, counts, roster, extra] = await Promise.all([
        recommendList(env, view), recommendCounts(env), players(bucket), streamers(bucket),
      ]);
      return json({
        ok: true,
        items: rows.map((r) => ({ ...r, already_listed: alreadyListed(r, roster, extra) })),
        counts,
        views: RECOMMEND_VIEWS,
      });
    }
    const recMatch = path.match(/^\/api\/hub\/recommend\/(\d{1,9})$/);
    if (recMatch && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:streamers"]);
      if (denied) return denied;
      const n = Number(recMatch[1]);
      const b = body();
      const action = b.action ?? "";
      if (!["approve", "have", "reject"].includes(action)) throw new Refuse("操作不认识");
      let added = null;
      if (action === "approve") {
        const row = await recommendRow(env, n);
        if (row.status === "approved") throw new Refuse(`第 ${n} 条已经通过了`);
        if (b.target === "player") {
          added = await addPlayer(bucket, me, { name: b.name, team: b.team, platform: b.platform, room: b.room, liquipedia: "" }, now);
        } else if (b.target === "streamer") {
          added = await addStreamer(bucket, me, { name: b.name, platform: b.platform, room: b.room }, now);
        } else {
          throw new Refuse("选一下加进主播名单还是选手库");
        }
      }
      const changed = await setRecommend(env, me, n, action === "reject" ? "rejected" : "approved", now, added);
      return json({ ok: true, changed, added });
    }
    if (path === "/api/hub/streamers" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:streamers"]);
      if (denied) return denied;
      return json({ ok: true, items: await streamers(bucket), PLATFORMS });
    }
    if (path === "/api/hub/streamers/add" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:streamers"]);
      if (denied) return denied;
      const item = await addStreamer(bucket, me, body(), now);
      return json({ ok: true, item });
    }
    const streamerMatch = path.match(/^\/api\/hub\/streamers\/([0-9a-f]{8})\/(save|delete)$/);
    if (streamerMatch && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:streamers"]);
      if (denied) return denied;
      if (streamerMatch[2] === "save") {
        const changed = await saveStreamer(bucket, me, streamerMatch[1], body(), now);
        return json({ ok: true, changed });
      }
      const item = await deleteStreamer(bucket, me, streamerMatch[1], now);
      return json({ ok: true, item });
    }

    // 6. Players, Teams & Logos
    if (path === "/api/hub/players" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const [playerItems, overview, regions, logos] = await Promise.all([
        players(bucket), teamOverview(bucket, now), teamRegions(bucket), teamLogos(bucket),
      ]);
      return json({
        ok: true,
        players: playerItems,
        teams: [...teamsOf(playerItems).keys()],
        teamOverview: overview,
        regions,
        REGIONS,
        NONE,
        PLATFORMS,
        logos,
      });
    }
    if (path === "/api/hub/players/add" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const item = await addPlayer(bucket, me, body(), now);
      return json({ ok: true, item });
    }
    if (path === "/api/hub/players/import" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      let rows = b.rows;
      if (!Array.isArray(rows)) {
        const parsed = importPlayers(b.table ?? "");
        if (parsed.errors.length) throw new Refuse(`没有导入，有 ${parsed.errors.length} 处要改：\n${parsed.errors.join("\n")}`);
        if (!parsed.rows.length) throw new Refuse("没读到任何一行");
        rows = parsed.rows;
      }
      const result = await importPlayerRows(bucket, me, rows, now);
      return json({ ok: true, ...result });
    }
    if (path === "/api/hub/players/rooms" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      let form = b;
      if (Array.isArray(b.items)) {
        form = {};
        for (const item of b.items) {
          if (!item?.id) continue;
          if (item.name !== undefined) form[`n_${item.id}`] = item.name;
          if (item.team !== undefined) form[`t_${item.id}`] = item.team;
          form[`p_${item.id}`] = item.platform ?? "";
          form[`r_${item.id}`] = item.room ?? "";
          if (item.rev !== undefined) form[`v_${item.id}`] = item.rev;
        }
      }
      const updated = await saveRooms(bucket, me, form, now);
      return json({ ok: true, updated });
    }
    if (path === "/api/hub/players/bulk-delete" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      const deleted = await deletePlayers(bucket, me, b.ids ?? b.d ?? [], now);
      return json({ ok: true, deleted });
    }
    if (path === "/api/hub/players/fill-streams") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      if (method === "GET") {
        const [items, idx] = await Promise.all([players(bucket), index(bucket)]);
        return json({ ok: true, ...fillCandidates(items, idx) });
      }
      if (method === "POST") {
        const b = body();
        const result = await fillStreams(bucket, me, Array.isArray(b.picks) ? b.picks : [], now);
        return json({ ok: true, ...result });
      }
      return json({ ok: false, error: "not_found" }, 404);
    }
    const playerMatch = path.match(/^\/api\/hub\/players\/([0-9a-f]{8})\/(save|delete|move)$/);
    if (playerMatch && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const [, id, verb] = playerMatch;
      const b = body();
      if (verb === "move") {
        const moved = await movePlayer(bucket, me, id, b.team, b.rev, now);
        return json({ ok: true, ...moved });
      }
      if (verb === "save") {
        await savePlayer(bucket, me, id, b, now);
        return json({ ok: true });
      }
      const item = await deletePlayer(bucket, me, id, now);
      return json({ ok: true, item });
    }
    if (path === "/api/hub/teams/rename" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      await renameTeam(bucket, me, b.from, b.to, now);
      return json({ ok: true });
    }
    if (path === "/api/hub/teams/merge" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      await mergeTeam(bucket, me, b.from, b.to, now);
      return json({ ok: true });
    }
    if (path === "/api/hub/teams/regions" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      let form = b;
      if (b.regions && typeof b.regions === "object" && !Array.isArray(b.regions)) {
        form = {};
        let i = 0;
        for (const [team, region] of Object.entries(b.regions)) {
          form[`tn_${i}`] = team;
          form[`tr_${i}`] = region ?? "";
          form[`tw_${i}`] = "__api__";
          i++;
        }
      }
      const updated = await saveRegions(bucket, me, form, now);
      return json({ ok: true, updated });
    }
    if (path === "/api/hub/teams/delete" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      const result = await deleteTeams(bucket, me, b.teams ?? b.del ?? [], now);
      return json({ ok: true, ...result });
    }
    if (path === "/api/hub/logos" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const [items, logos, playerItems] = await Promise.all([library(bucket), teamLogos(bucket), players(bucket)]);
      const team = url.searchParams.get("team") ?? "";
      const q = url.searchParams.get("q") ?? "";
      return json({
        ok: true,
        teamLogos: logos,
        library: items,
        autoMatches: autoMatches([...teamsOf(playerItems).keys()], logos, items),
        suggestions: team ? suggest(team, items) : [],
        results: q ? search(q, items) : [],
      });
    }
    if (path.startsWith("/api/hub/logo-library/") && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const file = path.slice("/api/hub/logo-library/".length);
      if (!LOGO_FILE.test(file)) return json({ ok: false, error: "not_found" }, 404);
      const object = await bucket.get(libraryKey(file));
      if (!object) return json({ ok: false, error: "not_found" }, 404);
      return new Response(object.body, {
        headers: { ...SEC_HEADERS, "Content-Type": file.endsWith(".webp") ? "image/webp" : "image/png" },
      });
    }
    if (path === "/api/hub/logos/bulk" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      const picks = Array.isArray(b.picks) ? b.picks : [];
      if (!picks.length) throw new Refuse("一支都没勾");
      const result = await pickMany(env, me, picks, now);
      return json({ ok: true, ...result });
    }
    if (path === "/api/hub/logo/pick" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      await pickLogo(env, me, b.team ?? "", b.file ?? "", now);
      return json({ ok: true });
    }
    if (path === "/api/hub/logo/remove" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const b = body();
      await removeLogo(bucket, me, b.team ?? "", now);
      return json({ ok: true });
    }
    if (path === "/api/hub/logo/upload" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:roster"]);
      if (denied) return denied;
      const ct = request.headers.get("Content-Type") ?? "";
      let team = "";
      let bytes = null;
      if (/^multipart\/form-data/i.test(ct)) {
        const reqClone = new Request(request.url, { method: "POST", headers: request.headers, body: rawBody });
        const form = await reqClone.formData();
        team = String(form.get("team") ?? "");
        const file = form.get("file");
        bytes = file && typeof file !== "string" ? await file.arrayBuffer() : null;
      } else {
        const b = body();
        team = String(b.team ?? "");
        if (b.data_base64) bytes = decodeBase64(b.data_base64);
      }
      const file = await uploadLogo(env, me, team, bytes, now);
      return json({ ok: true, file });
    }

    // 7. Events / Schedule
    if (path === "/api/hub/events" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:schedule"]);
      if (denied) return denied;
      const [eventItems, playerItems, rooms] = await Promise.all([events(bucket), players(bucket), savedRooms(bucket)]);
      return json({ ok: true, events: eventItems, teams: [...teamsOf(playerItems).keys()], savedRooms: rooms, PLATFORMS });
    }
    if (path === "/api/hub/events/add" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:schedule"]);
      if (denied) return denied;
      const item = await addEvent(bucket, me, body(), now);
      return json({ ok: true, item });
    }
    if (path === "/api/hub/events/import" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:schedule"]);
      if (denied) return denied;
      const b = body();
      let rows = b.rows;
      if (!Array.isArray(rows)) {
        const known = [...teamsOf(await players(bucket)).keys()];
        const parsed = importEvents(b.table ?? "", known);
        if (parsed.errors.length) throw new Refuse(`没有导入，有 ${parsed.errors.length} 处要改：\n${parsed.errors.join("\n")}`);
        if (!parsed.rows.length) throw new Refuse("没读到任何一行");
        rows = parsed.rows;
      }
      const result = await importEventRows(bucket, me, rows, now);
      return json({ ok: true, ...result });
    }
    if (path === "/api/hub/events/rooms/forget" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:schedule"]);
      if (denied) return denied;
      const b = body();
      await forgetRooms(bucket, me, b.keys ?? b.forget ?? [], now);
      return json({ ok: true });
    }
    const eventMatch = path.match(/^\/api\/hub\/events\/([0-9a-f]{8})\/(save|delete)$/);
    if (eventMatch && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:schedule"]);
      if (denied) return denied;
      if (eventMatch[2] === "save") {
        await saveEvent(bucket, me, eventMatch[1], body(), now);
        return json({ ok: true });
      }
      await deleteEvent(bucket, me, eventMatch[1], now);
      return json({ ok: true });
    }

    // 8. Publish
    if (path === "/api/hub/publish" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:publish", "esports:roster", "esports:schedule", "esports:streamers"]);
      if (denied) return denied;
      const [view, last, changed] = await Promise.all([preview(env, now), published(bucket), unpublished(env, now)]);
      return json({
        ok: true,
        preview: {
          test: describe(view.built.test.data, now),
          official: describe(view.built.official.data, now),
        },
        live: {
          test: describe(view.live.test.data, now),
          official: describe(view.live.official.data, now),
        },
        errors: view.built.official.errors,
        warnings: view.built.official.warnings,
        switches: {
          test: view.live.test.data?.platforms ?? null,
          official: view.live.official.data?.platforms ?? null,
        },
        unpublished: changed,
        published: last,
        can_publish: hasScope(actor, "esports:publish"),
      });
    }
    if ((path === "/api/hub/publish/test" || path === "/api/hub/publish/official") && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:publish"]);
      if (denied) return denied;
      const target = path.slice("/api/hub/publish/".length);
      const counts = await publish(env, me, target, now);
      return json({ ok: true, target, counts });
    }
    if (path === "/api/hub/publish/platform" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:publish"]);
      if (denied) return denied;
      const b = body();
      await setPlatform(env, me, b.target, b.platform, Boolean(b.on), now);
      return json({ ok: true });
    }

    // 9. Liquipedia & Pros
    if (path === "/api/hub/liquipedia" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:lp", "esports:roster"]);
      if (denied) return denied;
      const [trackedItems, idx, s, playerItems, no, ov, mp] = await Promise.all([
        tracked(bucket), index(bucket), state(bucket), players(bucket), rejects(bucket), overrides(bucket), manualPros(bucket),
      ]);
      const teamPage = url.searchParams.get("team");
      const eventPage = url.searchParams.get("event");
      return json({
        ok: true,
        tracked: trackedItems,
        state: s,
        progress: progress(s, now),
        pending: pending(playerItems, idx, no, ov, mp),
        index: {
          players: Object.values(idx.players ?? {}).filter((p) => !p.missing).length,
          teams: Object.values(idx.teams ?? {}).filter((t) => !t.missing).length,
        },
        ...(teamPage ? { teamEntries: teamEntries(idx, ov, teamPage) } : {}),
        ...(eventPage ? { eventEntries: await eventEntries(bucket, eventPage) } : {}),
      });
    }
    if (path === "/api/hub/liquipedia/track" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:lp"]);
      if (denied) return denied;
      await addTracked(bucket, me, body().page, now);
      return json({ ok: true });
    }
    if (path === "/api/hub/liquipedia/untrack" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:lp"]);
      if (denied) return denied;
      await removeTracked(bucket, me, body().page ?? "", now);
      return json({ ok: true });
    }
    if (path === "/api/hub/liquipedia/to-roster" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:lp"]);
      if (denied) return denied;
      const b = body();
      const page = b.page ?? "";
      const entries = b.type === "team"
        ? teamEntries(await index(bucket), await overrides(bucket), page)
        : await eventEntries(bucket, page);
      const result = await addFromLiquipedia(bucket, me, entries, b.source ?? page, now);
      return json({ ok: true, ...result });
    }
    if (path === "/api/hub/liquipedia/refresh" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:lp"]);
      if (denied) return denied;
      await requestRefresh(bucket);
      return json({ ok: true });
    }
    if (path === "/api/hub/liquipedia/match" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:lp"]);
      if (denied) return denied;
      const b = body();
      const action = b.action ?? (b.answer === "yes" ? "confirm" : b.answer === "no" ? "reject" : "");
      if (action === "confirm") await confirmMatch(bucket, me, b.player ?? "", b.page ?? "", now);
      else if (action === "reject") await rejectMatch(bucket, me, b.player ?? "", b.page ?? "", now);
      else throw new Refuse("无效的操作");
      return json({ ok: true });
    }
    if (path === "/api/hub/pros" && method === "GET") {
      const denied = requireAnyScope(actor, ["esports:lp", "esports:roster"]);
      if (denied) return denied;
      const [idx, ov, mp] = await Promise.all([index(bucket), overrides(bucket), manualPros(bucket)]);
      const all = [
        ...Object.values(idx.players ?? {}).filter((p) => !p.missing).map((p) => merged(p, ov[p.page])),
        ...visible(mp, idx),
      ];
      const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
      const filtered = q ? all.filter((p) => (p.id ?? "").toLowerCase().includes(q) || (p.name ?? "").toLowerCase().includes(q) || (p.team ?? "").toLowerCase().includes(q)) : all;
      const teams = Object.values(idx.teams ?? {}).filter((t) => !t.missing);
      return json({ ok: true, players: filtered, teams });
    }
    if (path === "/api/hub/pros/new" && method === "POST") {
      const denied = requireAnyScope(actor, ["esports:lp"]);
      if (denied) return denied;
      const page = await createPro(bucket, me, body(), await index(bucket), now);
      return json({ ok: true, page });
    }
    const proMatch = path.match(/^\/api\/hub\/pros\/([^/]+)(?:\/(save|delete|override|override\/remove|conflict\/resolve))?$/);
    if (proMatch) {
      const page = decodeParam(proMatch[1]);
      if (page === null) return json({ ok: false, error: "not_found" }, 404);
      const sub = proMatch[2];
      if (!sub && method === "GET") {
        const denied = requireAnyScope(actor, ["esports:lp", "esports:roster"]);
        if (denied) return denied;
        const [idx, ov, mp] = await Promise.all([index(bucket), overrides(bucket), manualPros(bucket)]);
        if (onLiquipedia(idx, page)) {
          const [squads, results] = await Promise.all([squadsOf(bucket), resultsOf(bucket, page)]);
          return json({
            ok: true,
            source: "liquipedia",
            player: merged(idx.players[page], ov[page]),
            override: ov[page] ?? null,
            squads: squads[page] ?? [],
            results,
            manualShadow: mp[page] ?? null,
          });
        }
        if (mp[page]) {
          return json({
            ok: true,
            source: "manual",
            player: visible({ [page]: mp[page] }, idx)[0],
            item: mp[page],
          });
        }
        return json({ ok: false, error: "not_found" }, 404);
      }
      if (sub && method === "POST") {
        const denied = requireAnyScope(actor, ["esports:lp"]);
        if (denied) return denied;
        const b = body();
        if (sub === "save") {
          await savePro(bucket, me, page, b, now);
          return json({ ok: true });
        }
        if (sub === "delete") {
          await deletePro(bucket, me, page, now);
          return json({ ok: true });
        }
        if (sub === "override") {
          await setOverride(bucket, me, page, b.field ?? "", b.value ?? "", b.reason ?? "", await index(bucket), now);
          return json({ ok: true });
        }
        if (sub === "override/remove") {
          await removeOverride(bucket, me, page, b.field ?? "", now);
          return json({ ok: true });
        }
        if (sub === "conflict/resolve") {
          await resolveConflict(bucket, me, page, b.field ?? "", Boolean(b.keep_ours ?? b.keep === "ours"), now);
          return json({ ok: true });
        }
      }
      return json({ ok: false, error: "not_found" }, 404);
    }

    // 10. Pool
    if (path === "/api/hub/pool" && method === "GET") {
      const denied = requireAnyScope(actor, ["pool:manage"]);
      if (denied) return denied;
      let overview = null;
      try {
        overview = env.POOL ? await env.POOL.overview() : null;
      } catch {
        overview = null;
      }
      const keys = (await poolKeys(bucket)).map(({ h, ...rest }) => rest);
      return json({ ok: true, overview, keys, can_purge: isOwner(actor) });
    }
    if (path === "/api/hub/pool/keys" && method === "POST") {
      const denied = requireAnyScope(actor, ["pool:manage"]);
      if (denied) return denied;
      const created = await createPoolKey(bucket, me, body().name, now);
      const { h, ...safeKey } = created.key;
      return json({ ok: true, token: created.token, key: safeKey });
    }
    const keyRevoke = path.match(/^\/api\/hub\/pool\/keys\/([^/]+)\/revoke$/);
    if (keyRevoke && method === "POST") {
      const denied = requireAnyScope(actor, ["pool:manage"]);
      if (denied) return denied;
      await revokePoolKey(bucket, keyRevoke[1]);
      return json({ ok: true });
    }
    if (path === "/api/hub/pool/campaigns" && method === "POST") {
      const denied = requireAnyScope(actor, ["pool:manage"]);
      if (denied) return denied;
      if (!env.POOL) throw new Refuse("现在问不到素材池，没有改。");
      const b = body();
      const action = b.action ?? "add";
      if (action === "delete") {
        if (!(await env.POOL.deleteCampaign(Number(b.id)))) throw new Refuse("没有这条征集");
        return json({ ok: true });
      }
      if (action === "on" || action === "off" || action === "toggle" || action === "edit") {
        const id = Number(b.id);
        const c = (await env.POOL.overview()).campaigns.find((x) => x.id === id);
        if (!c) throw new Refuse("没有这条征集");
        const active = action === "on" ? true : action === "off" ? false : action === "toggle" ? !c.active : (b.active !== undefined ? Boolean(b.active) : c.active);
        const savedId = await env.POOL.saveCampaign({
          ...c,
          ...(b.title !== undefined ? { title: b.title } : {}),
          ...(b.note !== undefined ? { note: b.note } : {}),
          ...(b.aspect !== undefined ? { aspect: b.aspect } : {}),
          ...(b.lang !== undefined ? { lang: b.lang } : {}),
          ...(b.event !== undefined ? { event: b.event } : {}),
          active,
        });
        if (savedId == null) throw new Refuse("标题不能空着");
        return json({ ok: true, id: savedId });
      }
      const id = await env.POOL.saveCampaign({
        title: b.title ?? "",
        note: b.note ?? "",
        aspect: b.aspect ?? "",
        lang: b.lang ?? "",
        event: b.event ?? "",
        kind: "",
        active: b.active !== undefined ? Boolean(b.active) : true,
        sort: 0,
      });
      if (id == null) throw new Refuse("标题不能空着（也不能有不合适的词）");
      return json({ ok: true, id });
    }
    if (path === "/api/hub/pool/purge-evo" && method === "POST") {
      if (!isOwner(actor)) {
        return json({ ok: false, error: "forbidden", required: ["owner"] }, 403);
      }
      if (!env.POOL) throw new Refuse("现在问不到素材池，没有改。");
      const result = await env.POOL.purgeEvo();
      return json({ ok: true, ...result });
    }

    return json({ ok: false, error: "not_found" }, 404);
  } catch (err) {
    if (err instanceof Refuse) return json({ ok: false, error: err.message }, 400);
    console.error("[hub_api] unexpected error:", err);
    return json({ ok: false, error: "internal_error" }, 500);
  }
}
