// 「主播名单」「主播推荐」两页的测试（2026-12-08，反馈版 #136）。由 test.mjs 运行。
// 用 Node 自带的 SQLite 当统计服务器的数据库（建表用 server/stats/recommend.sql）。
// 主播名单：只读的能看不能改；加（名字、平台、房间号要对，不重复，不是选手库里的房间，最多 40 位、抖音最多 10 位）、改（别人刚改过不盖掉）、删；
// 发布时写进 esports.json 的 streamers，和选手同一个房间的不写；Evo 读的时候（clean）照样留着。
// 主播推荐：分页和数；玩家写的字原样显示；同一个房间几个人推荐；已经在名单里的标出来；
// 通过（加进主播名单 / 选手库，同一个房间别人的推荐一起标；认不出房间号的赛管填了也一起标；出错时表单原样填回去）、已经有了、不通过；只读的不能审。

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { hash, newToken, update } from "./auth.js";
import { PLAYERS } from "./data.js";
import { clean } from "./esports.js";
import * as streamersApi from "./streamers.js";
import { DAY, FakeBucket, check, makeBrowser } from "./testkit.mjs";

const { STREAMERS } = streamersApi;

class FakeD1 {
  constructor() {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(readFileSync(new URL("../stats/recommend.sql", import.meta.url), "utf-8"));
  }
  prepare(sql) {
    const db = this.db;
    const make = (args) => ({
      bind: (...more) => make(more),
      exec() {
        const stmt = db.prepare(sql);
        if (/^\s*(INSERT|UPDATE|DELETE)/i.test(sql)) return { results: [], meta: { changes: Number(stmt.run(...args).changes) } };
        return { results: stmt.all(...args).map((r) => ({ ...r })), meta: {} };
      },
      async all() { return this.exec(); },
      async run() { return this.exec(); },
      async first() { return this.exec().results[0] ?? null; },
    });
    return make([]);
  }
  async batch(list) { return list.map((s) => s.exec()); }
  rows(sql, ...args) { return this.db.prepare(sql).all(...args).map((r) => ({ ...r })); }
  run(sql, ...args) { this.db.prepare(sql).run(...args); }
}

const stats = new FakeD1();
const env = { DATA: new FakeBucket(), PUBLIC: new FakeBucket(), STATS: stats };
const now = Date.UTC(2026, 11, 8, 6, 0);
const iso = (ms) => new Date(ms).toISOString();
const list = () => env.DATA.json(STREAMERS, '{"items":[]}').items;
const roster = () => env.DATA.json(PLAYERS, '{"items":[]}').items;
const status = (id) => stats.rows("SELECT status, reviewed_by FROM streamer_recommend WHERE id = ?", id)[0];

async function join(name, role) {
  const token = newToken();
  const h = await hash(token);
  await update(env.DATA, (data) => {
    data.invites.push({ id: Math.random().toString(16).slice(2, 10).padEnd(8, "0"), h, name, role, publish: role === "admin", created: now,
                        createdBy: "命令行", expires: now + 7 * DAY });
  });
  const b = makeBrowser(env, () => now);
  await b.post(`/join/${token}`);
  return b;
}
const admin = await join("黄指导", "admin");
const editor = await join("Momona", "editor");
const viewer = await join("看看", "viewer");

// ---------- 主播名单 ----------
let r = await viewer.get("/streamers");
check("只读的能打开主播名单，导航里有「主播名单」「主播推荐」", r.status === 200 && r.text.includes("<h1>主播名单</h1>")
  && r.text.includes('href="/streamers" aria-current="page"') && r.text.includes('href="/recommend"'));
check("只读的看不到添加的表单", !r.text.includes('action="/streamers/add"'));
r = await viewer.post("/streamers/add", { name: "某主播", platform: "douyu", room: "1" });
check("只读的不能加", r.status === 403 && list().length === 0);

await editor.post("/players/add", { name: "Kite", team: "星火电竞", platform: "douyu", room: "520013", liquipedia: "" });
const add = (name, platform, room) => editor.post("/streamers/add", { name, platform, room });
r = await add("小明", "douyu", "9999");
check("编辑能加主播", r.status === 303 && r.location.startsWith("/streamers?ok=added#s-") && list().length === 1
  && list()[0].name === "小明" && list()[0].createdBy === "Momona");
r = await add("", "douyu", "1");
check("名字不能空着", r.status === 400 && r.text.includes("主播的名字不能空着") && list().length === 1);
r = await add("小红", "douyu", "abc");
check("斗鱼房间号要是数字，出错时表单原样填回去", r.status === 400 && r.text.includes("只能是数字") && r.text.includes('value="小红"'));
r = await add("小红", "抖音", "XXFPS");
check("平台写中文名也认，抖音房间号转小写", r.status === 303 && list().some((s) => s.platform === "douyin" && s.room === "xxfps"));
r = await add("又一个", "douyu", "9999");
check("同一个房间不能加两次", r.status === 400 && r.text.includes("已经在主播名单里了（「小明」）"));
r = await add("冒名", "douyu", "520013");
check("选手库里选手的房间不能加", r.status === 400 && r.text.includes("是选手库里「Kite」（星火电竞）的直播间"));
r = await add("x", "huya", "a1");
check("平台不认识 / 房间号不对都不存", r.status === 400 && list().length === 2);
r = await editor.get("/streamers");
check("列表上能打开直播间，写着几位", r.text.includes('href="https://www.douyu.com/9999"') && r.text.includes("2 / 40 位，其中抖音 1 / 10 位"));

const xm = list().find((s) => s.name === "小明");
r = await editor.post(`/streamers/${xm.id}/save`, { name: "小明同学", platform: "douyu", room: "9999", rev: String(xm.rev) });
check("能改名字，记在改动记录里", r.location === `/streamers?ok=saved#s-${xm.id}` && list().find((s) => s.id === xm.id).name === "小明同学"
  && list().find((s) => s.id === xm.id).rev === 2);
r = await admin.post(`/streamers/${xm.id}/save`, { name: "旧的", platform: "douyu", room: "9999", rev: "1" });
check("别人刚改过就不盖掉", r.status === 400 && r.text.includes("刚改过") && list().find((s) => s.id === xm.id).name === "小明同学");
r = await editor.post(`/streamers/${xm.id}/save`, { name: "小明同学", platform: "douyu", room: "9999", rev: "2" });
check("没改就说没有改动", r.location === `/streamers?ok=nochange#s-${xm.id}`);
r = await editor.post(`/streamers/${xm.id}/save`, { name: "小明同学", platform: "douyu", room: "520013", rev: "2" });
check("改成选手的房间也不行", r.status === 400 && r.text.includes("Kite"));
r = await editor.get("/log");
check("改动记录里有添加、修改主播", r.text.includes("添加主播 小明（斗鱼 9999）") && r.text.includes("修改主播 小明同学：名字 小明 → 小明同学"));

for (let i = 2; i <= 10; i += 1) await add(`抖${i}`, "douyin", `dy${i}`);
r = await add("抖11", "douyin", "dy11");
check("抖音最多 10 位", r.status === 400 && r.text.includes("抖音的主播最多 10 位") && list().filter((s) => s.platform === "douyin").length === 10);
for (let i = list().length; i < 40; i += 1) await add(`斗${i}`, "douyu", String(100000 + i));
r = await add("第41位", "douyu", "77");
check("最多 40 位", list().length === 40 && r.status === 400 && r.text.includes("主播名单最多 40 位"));
r = await editor.post(`/streamers/${list()[39].id}/delete`, {});
check("能删", r.location === "/streamers?ok=deleted" && list().length === 39);
r = await editor.post("/streamers/zzzzzzzz/delete", {});
check("没有这个编号的地址不认", r.status === 404);

// ---------- 发布 ----------
r = await admin.get("/streamers");
check("改了没发布有提醒", r.text.includes("有改动还没发布到 Evo"));
r = await admin.post("/publish/test", {});
const file = JSON.parse(env.PUBLIC.objects.get("esports_test.json").body);
check("发布时写进 streamers，编号是平台-房间号", file.streamers?.length === 39
  && file.streamers.some((s) => s.id === "douyu-9999" && s.name === "小明同学" && s.platform === "douyu" && s.room === "9999")
  && file.streamers.some((s) => s.id === "douyin-xxfps"));
check("Evo 读的时候照样留着", clean(file).streamers.length === 39);
// 选手后来用了名单里主播的房间：发布时那一位只算选手
await editor.post("/players/add", { name: "转职业了", team: "新队", platform: "douyu", room: "9999", liquipedia: "" });
r = await admin.get("/publish");
check("和选手同一个房间的主播不写，页面上说一声", r.status === 200 && r.text.includes("小明同学"));
await admin.post("/publish/test", {});
const again = JSON.parse(env.PUBLIC.objects.get("esports_test.json").body);
check("发布时去掉了那一位", again.streamers.length === 38 && !again.streamers.some((s) => s.id === "douyu-9999")
  && again.players.some((p) => p.id === "douyu-9999"));
await editor.post(`/streamers/${xm.id}/delete`, {});

// ---------- 主播推荐 ----------
const put = (url, platform, room, kind, reason, extra = {}) => stats.run(
  `INSERT INTO streamer_recommend (url, platform, room, kind, reason, version, author, created_at, status)
   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`, url, platform, room, kind, reason, extra.version ?? "0.8.5", extra.author ?? "a".repeat(64),
  iso(now - (extra.ago ?? 3600 * 1000)), extra.status ?? "pending");
put("https://www.huya.com/660000", "huya", "660000", "streamer", "技术好，<b>解说</b>有意思");     // 1
put("https://www.huya.com/660000?from=share", "huya", "660000", "streamer", "同一个房间", { author: "b".repeat(64) });  // 2
put("https://b23.tv/abcdEF", "bilibili", null, "streamer", "短链接认不出房间号");  // 3
put("https://live.bilibili.com/321", "bilibili", "321", "streamer", "和 3 是同一个房间", { author: "c".repeat(64) });  // 4
put("https://www.douyu.com/520013", "douyu", "520013", "player", "Kite 打得好");  // 5：选手库里已经有了
put("https://www.douyu.com/888", "douyu", "888", "player", "职业选手", { author: "d".repeat(64) });  // 6
put("https://www.twitch.tv/somebody", "twitch", "somebody", "streamer", "\"><script>alert(1)</script>");  // 7
put("https://www.douyu.com/777", "douyu", "777", "streamer", "早就没通过", { status: "rejected" });  // 8

r = await viewer.get("/recommend");
check("只读的能打开主播推荐，分页上写着几条", r.status === 200 && r.text.includes("<h1>主播推荐</h1>") && r.text.includes("待审核 7")
  && r.text.includes("没通过的 1") && r.text.includes("全部 8"));
check("只读的看不到审核按钮", !r.text.includes('action="/recommend/1/approve"') && !r.text.includes("不通过</button>"));
check("待审核的先来先审", r.text.indexOf('id="r1"') < r.text.indexOf('id="r7"') && !r.text.includes('id="r8"'));
check("玩家写的字原样显示", r.text.includes("技术好，&lt;b&gt;解说&lt;/b&gt;有意思") && !r.text.includes("<script>alert(1)")
  && r.text.includes("&quot;&gt;&lt;script&gt;"));
check("同一个房间几个人推荐", r.text.includes("2 人推荐了这个房间"));
check("已经在选手库里的标出来", r.text.includes("选手库里有：Kite（星火电竞）"));
check("认不出房间号的说一声", r.text.includes("哔哩哔哩 · 房间号没认出来") || r.text.includes("房间号没认出来"));
check("地址在新窗口打开、不带来源", r.text.includes('href="https://b23.tv/abcdEF" target="_blank" rel="noopener noreferrer nofollow"'));
r = await viewer.post("/recommend/1/reject", { back: "pending" });
check("只读的不能审", r.status === 403 && status(1).status === "pending");

r = await editor.get("/recommend");
check("编辑看到通过的表单：平台、房间号填好了，默认加进主播名单", r.text.includes('action="/recommend/1/approve"')
  && /action="\/recommend\/1\/approve"[\s\S]*?value="streamer" checked[\s\S]*?<option value="huya" selected>[\s\S]*?name="room" value="660000"/.test(r.text));
check("推荐的是选手的默认加进选手库", /action="\/recommend\/6\/approve"[\s\S]*?value="player" checked/.test(r.text));
check("已经有了的只给「已经有了」", r.text.includes('action="/recommend/5/have"') && !r.text.includes('action="/recommend/5/approve"'));

r = await editor.post("/recommend/1/approve", { back: "pending", target: "streamer", name: "虎牙某人", platform: "huya", room: "660000" });
check("通过：加进主播名单，同一个房间的两条都标了", r.location === "/recommend?view=pending&ok=streamer&n=2"
  && list().some((s) => s.name === "虎牙某人" && s.room === "660000") && status(1).status === "approved" && status(2).status === "approved"
  && status(1).reviewed_by === "Momona");
r = await editor.get(r.location);
check("回来说一声一起标了几条", r.text.includes("加进主播名单了") && r.text.includes("同一个房间还有 1 条推荐，一起标了") && r.text.includes("待审核 5"));

r = await editor.post("/recommend/3/approve", { back: "pending", target: "streamer", name: "B站某人", platform: "bilibili", room: "321" });
check("短链接：赛管填的房间号，同一个房间别人的推荐也一起标", r.status === 303 && status(3).status === "approved" && status(4).status === "approved");

r = await editor.post("/recommend/6/approve", { back: "pending", target: "player", name: "新选手", team: "", platform: "douyu", room: "888" });
check("加进选手库要填战队：不存、不标，表单原样填回去、展开", r.status === 400 && status(6).status === "pending"
  && !roster().some((p) => p.name === "新选手") && r.text.includes('<details class="act" open>') && r.text.includes('value="新选手"')
  && /战队/.test(r.text));
r = await editor.post("/recommend/6/approve", { back: "pending", target: "player", name: "新选手", team: "星火电竞", platform: "douyu", room: "888" });
check("通过：加进选手库", r.location === "/recommend?view=pending&ok=player&n=1" && status(6).status === "approved"
  && roster().some((p) => p.name === "新选手" && p.team === "星火电竞" && p.room === "888"));
r = await editor.post("/recommend/6/approve", { back: "pending", target: "player", name: "新选手2", team: "星火电竞", platform: "douyu", room: "889" });
check("已经通过的不能再通过", r.status === 400 && r.text.includes("已经通过了") && !roster().some((p) => p.name === "新选手2"));
r = await editor.post("/recommend/7/approve", { back: "pending", target: "", name: "x", platform: "twitch", room: "somebody" });
check("没选加进哪里不存", r.status === 400 && r.text.includes("选一下加进主播名单还是选手库") && status(7).status === "pending");

r = await editor.post("/recommend/5/have", { back: "pending" });
check("已经有了：只标成通过", r.location === "/recommend?view=pending&ok=have&n=1" && status(5).status === "approved");
r = await editor.post("/recommend/7/reject", { back: "pending" });
check("不通过", r.location === "/recommend?view=pending&ok=rejected&n=1" && status(7).status === "rejected" && status(7).reviewed_by === "Momona");
r = await editor.get("/recommend");
check("都审完了", r.text.includes("没有等审核的推荐") && r.text.includes("待审核 0"));
r = await editor.get("/recommend?view=rejected");
check("没通过的还能改成通过", r.text.includes('action="/recommend/7/approve"') && r.text.includes('action="/recommend/8/approve"')
  && !r.text.includes('action="/recommend/7/reject"'));
r = await editor.get("/recommend?view=approved");
check("通过了的没有按钮，写着谁审的", !r.text.includes('action="/recommend/1/') && r.text.includes("Momona"));
r = await editor.post("/recommend/99/reject", { back: "pending" });
check("没有这一条", r.status === 400 && r.text.includes("没有第 99 条推荐"));
r = await editor.post("/recommend/1/delete", { back: "pending" });
check("不认识的动作不认", r.status === 404);
check("streamers.js 不再导出零调用的死符号 streamerEntries", !("streamerEntries" in streamersApi));
