"""异步卡片原位重试与非破坏性错误渲染契约测试。

覆盖设置页截图统计、设置页收支公示、六维图与公告中心更新日志四处异步加载卡片：
- 真实模板渲染与静态脚本契约（无刷新/重开死胡同文案、保留触发按钮、校验响应状态、统一 .btn 与无障碍状态区）
- 真实脚本在失败态（HTTP 非 2xx、非 JSON、网络异常）与点击原位重试后的 DOM 与状态恢复行为

运行：python tests/test_async_card_retry.py
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import global_stats
import panel_app
import storage
import telemetry

ROOT = Path(__file__).resolve().parent.parent


def _extract_script_containing(html, needle):
    for m in re.finditer(r"<script>(.*?)</script>", html, re.S):
        if needle in m.group(1):
            return m.group(1)
    return ""


def _render_artifacts():
    db = storage.DB_PATH.parent / "async-retry-test.db"
    db.unlink(missing_ok=True)
    conn = storage.connect(db)
    storage.insert_match(conn, {
        "ended_at": "2026-12-18 20:00:00", "player_name": "TestPlayer",
        "mode": "ranked", "legend": "恶灵", "placement": 3, "kills": 2,
        "assists": 1, "participation": 1, "damage": 800, "rank_tier": "钻石",
    })
    conn.close()
    old_db = panel_app.app.config["DB"]
    old_consent = app_settings.get(telemetry.CONSENT_KEY)
    old_auto = app_settings.get("update_auto")
    panel_app.app.config["DB"] = str(db)
    app_settings.set_value(telemetry.CONSENT_KEY, True)
    app_settings.set_value("update_auto", False)
    global_stats.CACHE_PATH.unlink(missing_ok=True)
    try:
        client = panel_app.app.test_client()
        settings_html = client.get("/settings").get_data(as_text=True)
        overview_html = client.get("/").get_data(as_text=True)
        js_resp = client.get("/static/settings.js")
        settings_js = js_resp.get_data(as_text=True)
        js_resp.close()
        return settings_html, overview_html, settings_js
    finally:
        panel_app.app.config["DB"] = old_db
        app_settings.set_value(telemetry.CONSENT_KEY, old_consent)
        app_settings.set_value("update_auto", old_auto)


def contract_checks(settings_html, overview_html, settings_js):
    radar_script = _extract_script_containing(overview_html, 'document.getElementById("radar-card")')
    nc_block_m = re.search(r'<dialog class="dialog nc-dialog".*?</script>', overview_html, re.S)
    nc_block = nc_block_m.group(0) if nc_block_m else ""

    shots_ok = (
        "function loadShotsUsage" in settings_js
        and "data-shots-retry" in settings_js
        and "重新打开这一页再试" not in settings_js
        and 'setAttribute("aria-busy", "true")' in settings_js
        and 'role' in settings_js
        and 'aria-live' in settings_js
    )
    finance_ok = (
        'now.innerHTML = \'<p class="finance-hint finance-error">没有读到，重新打开这一页再试</p>\'' not in settings_js
        and "重新打开这一页再试" not in settings_js
        and "finance-hint finance-error" in settings_js
        and "data-finance-load" in settings_js
        and "finance-load-btn" in settings_js
    )
    radar_ok = (
        bool(radar_script)
        and 'card.dataset.fetch !== "1"' in radar_script
        and "loadRadar" in radar_script
        and "data-radar-retry" in radar_script
        and "下次打开时再试" not in radar_script
        and "reply.ok" in radar_script
        and radar_script.find("reply.ok") < radar_script.find("reply.json()")
    )
    notice_ok = (
        bool(nc_block)
        and 'id="nc-p-log"' in nc_block
        and "data-nc-log-retry" in nc_block
        and 'class="btn"' in nc_block
        and 'role="status"' in nc_block
        and 'aria-live="polite"' in nc_block
        and 'setAttribute("aria-busy", "true")' in nc_block
        and 'removeAttribute("aria-busy")' in nc_block
    )
    return {
        "模板与脚本契约：截图统计、收支公示、六维图与更新日志均具备原位重试且移除死胡同文案": (
            'id="shots-usage"' in settings_html
            and 'id="finance-card"' in settings_html
            and shots_ok and finance_ok and radar_ok and notice_ok
        ),
    }


NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const payload = JSON.parse(fs.readFileSync(0, "utf8"));

class FakeElement {
  constructor(tag, attrs = {}, text = "") {
    this.tagName = String(tag).toUpperCase();
    this.attrs = {};
    this.dataset = {};
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this.style = {};
    this.disabled = false;
    this.hidden = false;
    this.type = "";
    this.tabIndex = 0;
    this.focused = false;
    this.isConnected = true;
    this._text = text;
    Object.keys(attrs).forEach((k) => this.setAttribute(k, attrs[k]));
  }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.setAttribute("id", v); }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.setAttribute("class", v); }
  get textContent() {
    if (this.children.length) {
      return (this._text || "") + this.children.map((c) => c.textContent).join("");
    }
    return this._text || "";
  }
  set textContent(v) {
    this._text = String(v);
    this.children = [];
  }
  set innerHTML(v) {
    this._html = String(v);
    this._text = String(v).replace(/<[^>]+>/g, "");
    this.children = [];
  }
  get innerHTML() { return this._html || this.textContent; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === "type") this.type = String(v);
    if (k === "hidden") this.hidden = true;
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      this.dataset[camel] = String(v);
    }
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  hasAttribute(k) { return k in this.attrs; }
  removeAttribute(k) {
    delete this.attrs[k];
    if (k === "hidden") this.hidden = false;
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      delete this.dataset[camel];
    }
  }
  appendChild(child) {
    child.parentNode = this;
    child.isConnected = this.isConnected;
    this.children.push(child);
    return child;
  }
  insertBefore(child, ref) {
    child.parentNode = this;
    child.isConnected = this.isConnected;
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx < 0) this.children.push(child);
    else this.children.splice(idx, 0, child);
    return child;
  }
  replaceWith(next) {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) {
      next.parentNode = this.parentNode;
      next.isConnected = this.parentNode.isConnected;
      this.parentNode.children.splice(idx, 1, next);
      this.parentNode = null;
      this.isConnected = false;
    }
  }
  addEventListener(type, fn) {
    this.listeners[type] = this.listeners[type] || [];
    this.listeners[type].push(fn);
  }
  focus() { this.focused = true; }
  click() {
    if (this.disabled) return;
    const event = { target: this, preventDefault() {} };
    let cur = this;
    while (cur) {
      (cur.listeners.click || []).forEach((fn) => fn(event));
      cur = cur.parentNode;
    }
  }
  matches(sel) {
    return sel.split(",").map((s) => s.trim()).some((part) => {
      const pieces = part.split(/\s+/);
      const last = pieces[pieces.length - 1];
      if (!this._matchesSimple(last)) return false;
      if (pieces.length === 1) return true;
      let p = this.parentNode;
      let idx = pieces.length - 2;
      while (p && idx >= 0) {
        if (p._matchesSimple(pieces[idx])) idx -= 1;
        p = p.parentNode;
      }
      return idx < 0;
    });
  }
  _matchesSimple(s) {
    const tagM = s.match(/^([a-zA-Z0-9]+)/);
    if (tagM && this.tagName !== tagM[1].toUpperCase()) return false;
    const idM = s.match(/#([a-zA-Z0-9_-]+)/);
    if (idM && this.id !== idM[1]) return false;
    const clsMatches = s.match(/\.([a-zA-Z0-9_-]+)/g) || [];
    const classes = (this.className || "").split(/\s+/).filter(Boolean);
    for (const c of clsMatches) {
      if (!classes.includes(c.slice(1))) return false;
    }
    const attrMatches = s.match(/\[([^\]]+)\]/g) || [];
    for (const a of attrMatches) {
      const inner = a.slice(1, -1);
      const eq = inner.indexOf("=");
      if (eq < 0) {
        if (!this.hasAttribute(inner)) return false;
      } else {
        const k = inner.slice(0, eq);
        const v = inner.slice(eq + 1).replace(/^["']|["']$/g, "");
        if (this.getAttribute(k) !== v) return false;
      }
    }
    return true;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (cur.matches(sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => {
      for (const c of n.children) {
        if (c.matches(sel)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getElementById(id) { return this.querySelector("#" + id); }
}

function makeDoc(root) {
  return {
    body: root,
    listeners: {},
    createElement(tag) { return new FakeElement(tag); },
    importNode(node) { return node; },
    getElementById(id) { return root.getElementById(id); },
    querySelector(sel) { return root.querySelector(sel); },
    querySelectorAll(sel) { return root.querySelectorAll(sel); },
    addEventListener(type, fn) {
      root.addEventListener(type, fn);
    },
  };
}

class FakeFormData {
  constructor() { this.fields = {}; }
  append(k, v) { this.fields[k] = String(v); }
}

function flush() {
  return new Promise((r) => setImmediate(() => setImmediate(r)));
}

async function testSettings() {
  const root = new FakeElement("body");
  const cfgEl = new FakeElement("script", {
    id: "settings-script",
    "data-shots-usage": "/settings/shots",
    "data-finance-card": "/settings/finance",
  });
  root.appendChild(cfgEl);

  const shotsUsage = new FakeElement("div", {
    class: "setting-desc", id: "shots-usage", "data-shots": "", "aria-busy": "true",
  }, "正在统计…");
  const shotsClean = new FakeElement("div", {
    class: "setting-desc", id: "shots-clean", "data-shots": "", "aria-busy": "true",
  }, "正在统计…");
  root.appendChild(shotsUsage);
  root.appendChild(shotsClean);

  const financeSec = new FakeElement("section", { id: "finance" });
  const financeSlot = new FakeElement("div", {
    id: "finance-card", class: "finance-slot", "data-finance": "", "aria-busy": "true",
  });
  financeSlot.appendChild(new FakeElement("p", { class: "finance-hint" }, "正在读取…"));
  financeSec.appendChild(financeSlot);
  const financeDialog = new FakeElement("template", { id: "finance-dialog", "data-finance": "" });
  financeSec.appendChild(financeDialog);
  root.appendChild(financeSec);

  const calls = { shots: 0, finance: [] };
  let shotsMode = "fail";
  let financeMode = "fail";
  let waterStarted = 0;

  class FakeDOMParser {
    parseFromString(html) {
      const box = new FakeElement("div");
      if (html.includes("SHOTS_OK")) {
        box.appendChild(new FakeElement("div", { class: "setting-desc", id: "shots-usage", "data-shots": "" }, "共 3 张 · 1.2 MB"));
        box.appendChild(new FakeElement("div", { class: "setting-desc", id: "shots-clean", "data-shots": "" }, "没有可以删的截图"));
      }
      if (html.includes("FINANCE_OK")) {
        const slot = new FakeElement("div", { id: "finance-card", class: "finance-slot", "data-finance": "" });
        const openBtn = new FakeElement("button", { type: "button", class: "finance-open", "data-finance-open": "" });
        openBtn.appendChild(new FakeElement("canvas", { class: "finance-water" }));
        slot.appendChild(openBtn);
        const hint = new FakeElement("p", { class: "finance-hint" }, "已缓存");
        hint.appendChild(new FakeElement("button", { type: "button", class: "btn-text finance-load", "data-finance-load": "" }, "读取最新"));
        slot.appendChild(hint);
        box.appendChild(slot);
      }
      return box;
    }
  }

  const doc = makeDoc(root);
  const win = {
    document: doc,
    DOMParser: FakeDOMParser,
    FormData: FakeFormData,
    evoFinanceWater() { waterStarted += 1; },
    fetch(url) {
      if (url === "/settings/shots") {
        calls.shots += 1;
        if (shotsMode === "fail") return Promise.resolve({ ok: false, status: 500, text: async () => "err" });
        return Promise.resolve({ ok: true, status: 200, text: async () => "SHOTS_OK" });
      }
      if (url.startsWith("/settings/finance")) {
        calls.finance.push(url);
        if (financeMode === "fail") return Promise.resolve({ ok: false, status: 500, text: async () => "err" });
        return Promise.resolve({ ok: true, status: 200, text: async () => "FINANCE_OK" });
      }
      return Promise.reject(new Error("unexpected url: " + url));
    },
    addEventListener() {},
    history: { replaceState() {} },
    location: { hash: "", pathname: "/settings", search: "", reload() {} },
  };
  win.window = win;

  vm.runInNewContext(payload.settings_js, win);
  await flush();

  const uFail = doc.getElementById("shots-usage");
  const uRetry = uFail.querySelector("[data-shots-retry]");
  const shotsFailOk = (
    !uFail.hasAttribute("aria-busy")
    && !!uRetry && uRetry.type === "button" && uRetry.className.includes("btn")
    && !uFail.textContent.includes("重新打开这一页再试")
  );
  shotsMode = "ok";
  if (uRetry) uRetry.click();
  await flush();
  const shotsRecoverOk = calls.shots === 2 && doc.getElementById("shots-usage").textContent.includes("共 3 张");

  const fFail = doc.getElementById("finance-card");
  const fRetry = fFail.querySelector("[data-finance-load]");
  const financeInitFailOk = (
    !fFail.hasAttribute("aria-busy")
    && !!fRetry && fRetry.type === "button" && fRetry.className.includes("btn")
    && !!fFail.querySelector(".finance-hint.finance-error")
    && !fFail.textContent.includes("重新打开这一页再试")
  );
  financeMode = "ok";
  if (fRetry) fRetry.click();
  await flush();
  const financeRecoverOk = (
    calls.finance.includes("/settings/finance?load=1")
    && waterStarted === 1
    && !!doc.querySelector("#finance-card [data-finance-open]")
  );

  // Cached card secondary refresh failure must not destroy existing structure or [data-finance-load]
  financeMode = "fail";
  const cachedBtn = doc.querySelector("#finance-card [data-finance-load]");
  if (cachedBtn) cachedBtn.click();
  await flush();
  const afterSecondFail = doc.getElementById("finance-card");
  const financeNonDestructiveOk = (
    !afterSecondFail.hasAttribute("aria-busy")
    && !!afterSecondFail.querySelector("[data-finance-open]")
    && !!afterSecondFail.querySelector("[data-finance-load]")
    && !afterSecondFail.querySelector("[data-finance-load]").disabled
    && !!afterSecondFail.querySelector(".finance-hint.finance-error")
  );

  return { shotsFailOk, shotsRecoverOk, financeInitFailOk, financeRecoverOk, financeNonDestructiveOk };
}

async function testRadar() {
  const root = new FakeElement("body");
  const card = new FakeElement("section", {
    id: "radar-card", class: "card radar-card", "data-fetch": "1", "data-src": "/radar?size=small",
  });
  const status = new FakeElement("div", {
    class: "chart-empty radar-status", role: "status", "aria-live": "polite",
  }, "正在下载全体玩家的数据…");
  card.appendChild(status);
  root.appendChild(card);

  let step = 0;
  let postCount = 0;
  class FakeDOMParser {
    parseFromString() {
      const box = new FakeElement("div");
      box.appendChild(new FakeElement("section", { id: "radar-card", "data-fetch": "0" }, "RADAR_READY"));
      return box;
    }
  }
  const doc = makeDoc(root);
  const win = {
    document: doc,
    DOMParser: FakeDOMParser,
    FormData: FakeFormData,
    fetch(url) {
      if (url.includes("refresh")) {
        postCount += 1;
        step += 1;
        if (step === 1) {
          return Promise.resolve({
            ok: false, status: 500,
            json: async () => { throw new SyntaxError("not json"); },
          });
        }
        if (step === 2) {
          return Promise.resolve({
            ok: true, status: 200,
            json: async () => { throw new SyntaxError("not json"); },
          });
        }
        return Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true }) });
      }
      return Promise.resolve({ ok: true, status: 200, text: async () => "<section id='radar-card'></section>" });
    },
  };
  win.window = win;

  vm.runInNewContext(payload.radar_script, win);
  await flush();
  const s1 = doc.querySelector(".radar-status");
  const btn1 = s1 ? s1.querySelector("[data-radar-retry]") : null;
  const http500Ok = (
    !!s1 && !!btn1 && btn1.type === "button" && btn1.className.includes("btn")
    && !s1.textContent.includes("Evo 的面板没有回应")
    && !s1.textContent.includes("下次打开时再试")
    && s1.textContent.includes("500")
  );

  if (btn1) btn1.click();
  await flush();
  const s2 = doc.querySelector(".radar-status");
  const btn2 = s2 ? s2.querySelector("[data-radar-retry]") : null;
  const badJsonOk = (
    !!s2 && !!btn2
    && !s2.textContent.includes("Evo 的面板没有回应")
    && !s2.textContent.includes("下次打开时再试")
  );

  if (btn2) btn2.click();
  await flush();
  const radarRecoverOk = postCount === 3 && doc.getElementById("radar-card").textContent.includes("RADAR_READY");
  return { http500Ok, badJsonOk, radarRecoverOk };
}

async function testNoticeCenter() {
  const root = new FakeElement("body");
  const dialog = new FakeElement("dialog", { id: "nc-dialog", "data-tab": "notice", "data-closed": "0" });
  dialog.open = true;
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; };
  const tNotice = new FakeElement("button", {
    role: "tab", id: "nc-t-notice", "aria-controls": "nc-p-notice", "data-key": "notice",
  });
  tNotice.appendChild(new FakeElement("span", { class: "nc-tab-label" }, "公告"));
  const tLog = new FakeElement("button", {
    role: "tab", id: "nc-t-log", "aria-controls": "nc-p-log", "data-key": "log",
  });
  tLog.appendChild(new FakeElement("span", { class: "nc-tab-label" }, "更新日志"));
  const title = new FakeElement("h2", { id: "nc-title" }, "公告");
  const body = new FakeElement("div", { id: "nc-body" });
  const pNotice = new FakeElement("div", { id: "nc-p-notice" });
  const pLog = new FakeElement("div", { id: "nc-p-log", "data-src": "/notice-center/log", hidden: "" });
  const empty = new FakeElement("div", { class: "nc-empty", role: "status", "aria-live": "polite" });
  empty.appendChild(new FakeElement("p", { class: "nc-empty-title" }, "正在读取…"));
  const retryBtn = new FakeElement("button", { type: "button", class: "btn", "data-nc-log-retry": "", hidden: "" }, "重试");
  empty.appendChild(retryBtn);
  pLog.appendChild(empty);
  body.appendChild(pNotice);
  body.appendChild(pLog);
  const keep = new FakeElement("input", { id: "nc-keep" });
  keep.checked = false;
  dialog.appendChild(tNotice);
  dialog.appendChild(tLog);
  dialog.appendChild(title);
  dialog.appendChild(body);
  dialog.appendChild(keep);
  root.appendChild(dialog);

  let logCalls = 0;
  let logMode = "fail";
  const doc = makeDoc(root);
  const win = {
    document: doc,
    FormData: FakeFormData,
    location: { hash: "" },
    fetch(url) {
      if (url === "/notice-center/log") {
        logCalls += 1;
        if (logMode === "fail") return Promise.resolve({ ok: false, status: 500, text: async () => "err" });
        return Promise.resolve({ ok: true, status: 200, text: async () => "<div class='nc-ver'>v1.0.0</div>" });
      }
      return Promise.resolve({ ok: true, status: 200, text: async () => "" });
    },
  };
  win.window = win;

  vm.runInNewContext(payload.nc_script, win);
  tLog.click();
  await flush();
  const logFailOk = (
    logCalls === 1
    && !pLog.hasAttribute("aria-busy")
    && pLog.dataset.src === "/notice-center/log"
    && !retryBtn.hidden && !retryBtn.disabled
    && pLog.querySelector(".nc-empty-title").textContent === "没读到更新日志"
  );

  logMode = "ok";
  retryBtn.click();
  await flush();
  const logRecoverOk = (
    logCalls === 2
    && !pLog.hasAttribute("aria-busy")
    && !pLog.dataset.src
    && pLog.innerHTML.includes("v1.0.0")
  );
  return { logFailOk, logRecoverOk };
}

(async () => {
  const res = {
    settings: await testSettings(),
    radar: await testRadar(),
    notice: await testNoticeCenter(),
  };
  process.stdout.write(JSON.stringify(res));
})().catch((e) => {
  process.stderr.write(String(e && e.stack || e));
  process.exit(1);
});
"""


def runtime_checks(overview_html, settings_js):
    node = shutil.which("node")
    if not node:
        return {}
    radar_script = _extract_script_containing(overview_html, 'document.getElementById("radar-card")')
    nc_script = _extract_script_containing(overview_html, 'document.getElementById("nc-dialog")')
    proc = subprocess.run(
        [node, "-e", NODE_HARNESS],
        input=json.dumps({
            "settings_js": settings_js,
            "radar_script": radar_script,
            "nc_script": nc_script,
        }),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        print("  node harness stderr:", proc.stderr.strip())
        return {"运行时行为：真实脚本失败态与原位重试恢复全部通过": False}
    data = json.loads(proc.stdout)
    all_ok = all(all(group.values()) for group in data.values())
    if not all_ok:
        print("  runtime details:", json.dumps(data, ensure_ascii=False))
    return {"运行时行为：真实脚本失败态、非破坏性渲染与原位重试恢复全部通过": all_ok}


def main():
    print("异步卡片原位重试与非破坏性错误渲染（截图统计、收支公示、六维图、更新日志）")
    settings_html, overview_html, settings_js = _render_artifacts()
    results = {
        **contract_checks(settings_html, overview_html, settings_js),
        **runtime_checks(overview_html, settings_js),
    }
    return report(results)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
