// 主播名单（2026-12-08，反馈版 #136，用户定的）：不是职业选手的主播。选手库每位都要填战队，主播没有队，所以单独一份。
// Evo 电竞页「主播」一块列的是选手库里所有开直播的选手，后面接这份名单：esports.json 顶层的 streamers
// （Evo 早就认，code/esports_data.clean_streamers；以前只有本机的 tools/esports.py 从 主播.csv 写，这个后台不写，发布时还会把它冲掉）。
// 玩家在 Evo 里推荐的主播，赛管在「主播推荐」页点"通过"加进来（recommend.js）；这里也能直接加、改、删。
//
// 存在存储桶 evo-team 的 manual/streamers.json：
//   {"version": 1, "items": [{"id", "name", "platform", "room", "created", "createdBy", "updated", "updatedBy", "rev"}]}
// id 是网页自己用的随机编号；发布到 esports.json 时是"平台-房间号"（和选手一样，Evo 按它认人、记关注）。
// 规矩同 Evo 读的时候（esports_data.clean_streamers）：最多 STREAMERS_MAX 位，其中抖音最多 DOUYIN_MAX 位（没开播的抖音房间查一次贵）；
// 房间号的写法同选手；同一个房间不能写两次，也不能是选手库里某位选手的房间（Evo 按 id 去重，那一位只会算选手）。名字 1–40 个字。

import { Refuse, randomHex, readDoc, updateDoc } from "./store.js";
import { PLATFORMS, STREAMERS_DOUYIN_MAX as DOUYIN_MAX, STREAMERS_MAX, length, normalRoom, platformKey, platformName, roomOk, squash }
  from "./esports.js";
import { players as playerItems, writeLog } from "./data.js";

export { DOUYIN_MAX, STREAMERS_MAX };
export const STREAMERS = "manual/streamers.json";

const emptyList = () => ({ version: 1, items: [] });
const LABELS = { name: "名字", platform: "平台", room: "房间号" };

export async function streamers(bucket) {
  return (await readDoc(bucket, STREAMERS, emptyList)).data.items;
}

export function streamerText(s) {
  return `${s.name}（${platformName(s.platform)} ${s.room}）`;
}

// 表单 → {name, platform, room}；不对抛 Refuse（话照选手库的）
export function cleanStreamerFields(form) {
  const name = squash(form.name);
  if (!name) throw new Refuse("主播的名字不能空着");
  if (length(name) > 40) throw new Refuse("主播的名字最多 40 个字");
  const typed = squash(form.platform);
  const platform = platformKey(typed);
  if (!platform) throw new Refuse(typed ? `平台「${typed}」不认识，只能是 ${Object.values(PLATFORMS).map((p) => p.name).join(" / ")}` : "选一个平台");
  const raw = squash(form.room);
  if (!roomOk(platform, raw)) {
    throw new Refuse(platform === "douyin" ? `房间号「${raw}」只能是字母、数字、下划线（直播间地址 live.douyin.com/ 后面那一段）`
      : platform === "twitch" ? `房间号「${raw}」只能是字母、数字、下划线（直播间地址 twitch.tv/ 后面那一段）`
      : `房间号「${raw}」只能是数字（直播间地址最后那串数字；虎牙要数字房间号）`);
  }
  return { name, platform, room: normalRoom(platform, raw) };
}

// 加、改的时候查：名单里不重复、不是选手库里的房间、没超过上限
function assertFits(items, roster, fields, selfId = null) {
  const others = items.filter((s) => s.id !== selfId);
  const same = others.find((s) => s.platform === fields.platform && s.room === fields.room);
  if (same) throw new Refuse(`${platformName(fields.platform)} 房间 ${fields.room} 已经在主播名单里了（「${same.name}」）`);
  const player = roster.find((p) => p.platform === fields.platform && normalRoom(p.platform, p.room) === fields.room);
  if (player) throw new Refuse(`${platformName(fields.platform)} 房间 ${fields.room} 是选手库里「${player.name}」（${player.team}）的直播间：Evo 里已经列着他了`);
  if (others.length >= STREAMERS_MAX) throw new Refuse(`主播名单最多 ${STREAMERS_MAX} 位（Evo 只读这么多）：先删掉几位`);
  if (fields.platform === "douyin" && others.filter((s) => s.platform === "douyin").length >= DOUYIN_MAX) {
    throw new Refuse(`抖音的主播最多 ${DOUYIN_MAX} 位（没开播的抖音房间每查一次都要多下载不少，Evo 只读这么多）`);
  }
}

export async function addStreamer(bucket, by, form, now) {
  const fields = cleanStreamerFields(form);
  const roster = await playerItems(bucket);
  const item = await updateDoc(bucket, STREAMERS, emptyList, (list) => {
    assertFits(list.items, roster, fields);
    const record = { id: randomHex(4), ...fields, created: now, createdBy: by.name, updated: now, updatedBy: by.name, rev: 1 };
    list.items.push(record);
    return record;
  });
  await writeLog(bucket, by, now, `添加主播 ${streamerText(item)}`);
  return item;
}

export async function saveStreamer(bucket, by, id, form, now) {
  const fields = cleanStreamerFields(form);
  const roster = await playerItems(bucket);
  const diff = await updateDoc(bucket, STREAMERS, emptyList, (list) => {
    const item = list.items.find((s) => s.id === id);
    if (!item) throw new Refuse("没有这位主播（可能刚被别人删了）");
    if (form.rev !== undefined && form.rev !== "" && Number(form.rev) !== item.rev) {
      throw new Refuse(`${item.updatedBy} 刚改过「${item.name}」（你打开以后），没有保存：请看一眼现在的样子再改`);
    }
    assertFits(list.items, roster, fields, id);
    const before = { ...item, platform: platformName(item.platform) };
    Object.assign(item, fields);
    const lines = Object.entries(LABELS)
      .filter(([key]) => String(before[key]) !== String(key === "platform" ? platformName(item.platform) : item[key]))
      .map(([key, label]) => `${label} ${before[key]} → ${key === "platform" ? platformName(item.platform) : item[key]}`);
    if (lines.length) Object.assign(item, { updated: now, updatedBy: by.name, rev: (item.rev ?? 0) + 1 });
    return { name: item.name, lines };
  });
  if (diff.lines.length) await writeLog(bucket, by, now, `修改主播 ${diff.name}：${diff.lines.join("，")}`);
  return diff.lines.length > 0;
}

export async function deleteStreamer(bucket, by, id, now) {
  const gone = await updateDoc(bucket, STREAMERS, emptyList, (list) => {
    const item = list.items.find((s) => s.id === id);
    if (!item) throw new Refuse("没有这位主播（可能刚被别人删了）");
    list.items = list.items.filter((s) => s !== item);
    return item;
  });
  await writeLog(bucket, by, now, `删除主播 ${streamerText(gone)}`);
  return gone;
}
