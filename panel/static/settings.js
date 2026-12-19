/* 设置页交互脚本（从 settings.html 抽离为版本化静态缓存文件，避免每次切入设置页重复传输与重编内联 JS）。 */
(function () {
  "use strict";
  var scriptEl = document.getElementById("settings-script");
  var cfg = scriptEl ? scriptEl.dataset : {};

  // 左边的分类：点了先把侧边栏收起（等收好，内容区宽度定了），再平滑滚到那一栏，焦点放到那一栏的标题上（读屏、键盘接着往下走）；
  // 地址栏换成 #那一栏（刷新还在这里，不多一条"后退"记录）。滚动时高亮正在看的那一栏；首帧延后到 rAF 避免解析期同步强制回流。
  (function () {
    var nav = document.querySelector(".settings-nav");
    if (!nav) return;
    var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
    var items = Array.prototype.map.call(nav.querySelectorAll("a[data-target]"), function (a) {
      return { link: a, title: document.getElementById(a.dataset.target) };
    }).filter(function (it) { return it.title; });
    if (!items.length) return;
    var scroller = document.documentElement.classList.contains("in-app") ? document.body : document.scrollingElement;
    var scrollTarget = scroller === document.body ? scroller : window;
    var held = null, queued = false, active = null;
    function mark(item) {
      if (item === active) return;
      active = item;
      items.forEach(function (it) {
        if (it === item) it.link.setAttribute("aria-current", "location");
        else it.link.removeAttribute("aria-current");
      });
    }
    function spy() {
      queued = false;
      if (held) return;
      var top = scroller === document.body ? scroller.getBoundingClientRect().top : 0;
      var line = top + scroller.clientHeight / 3, pick = items[0];
      items.forEach(function (it) { if (it.title.getBoundingClientRect().top <= line) pick = it; });
      if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2 && scroller.scrollTop > 0) pick = items[items.length - 1];
      mark(pick);
    }
    function scheduleSpy() { if (!queued) { queued = true; requestAnimationFrame(spy); } }
    scrollTarget.addEventListener("scroll", scheduleSpy, { passive: true });
    window.addEventListener("resize", scheduleSpy);
    if (window.ResizeObserver) new ResizeObserver(scheduleSpy).observe(document.querySelector(".settings-main"));
    ["wheel", "touchstart", "pointerdown", "keydown"].forEach(function (type) {
      window.addEventListener(type, function (e) {
        if (type === "pointerdown" && nav.contains(e.target)) return;
        if (held) { held = null; scheduleSpy(); }
      }, { passive: true });
    });
    items.forEach(function (it) {
      it.link.addEventListener("click", function (e) {
        e.preventDefault();
        held = it;
        mark(it);
        var go = function () {
          it.title.setAttribute("tabindex", "-1");
          it.title.scrollIntoView({ behavior: reduce.matches ? "auto" : "smooth", block: "start" });
          it.title.focus({ preventScroll: true });
          history.replaceState(null, "", "#" + it.title.id);
        };
        (window.evoAutoCollapseSide ? window.evoAutoCollapseSide() : Promise.resolve()).then(go, go);
      });
    });
    scheduleSpy();
  })();

  // 点"国内渠道"：弹出说明（没点过"不再提示"时）。"不再提示"记进设置（不刷新页面），以后不再弹
  (function () {
    var form = document.querySelector(".channel-form"), notice = document.getElementById("mirror-notice");
    if (!form || !notice) return;
    var cn = form.querySelector('input[name="channel"][value="cn"]');
    cn.addEventListener("change", function () {
      if (cn.checked && form.dataset.mirrorNotice === "1") notice.showModal();
    });
    notice.querySelector("[data-mirror-close]").addEventListener("click", function () { notice.close(); });
    notice.querySelector("[data-mirror-never]").addEventListener("click", function () {
      form.dataset.mirrorNotice = "0";
      var body = new FormData();
      body.append("token", form.querySelector('input[name="token"]').value);
      fetch(cfg.mirrorNoticeOff, { method: "POST", body: body });
      notice.close();
    });
    notice.addEventListener("click", function (e) { if (e.target === notice) notice.close(); });
    notice.addEventListener("close", function () { cn.focus(); });
  })();

  // 支持我：一个弹窗点"下一步"就关掉、打开下一个；全关了以后焦点回到"支持我"按钮
  (function () {
    var opener = document.getElementById("support-open");
    if (!opener) return;
    var steps = [1, 2, 3].map(function (n) { return document.getElementById("support-" + n); });
    opener.addEventListener("click", function () { steps[0].showModal(); });
    document.querySelectorAll("[data-support-next]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var next = Number(btn.dataset.supportNext);
        steps[next - 2].close();
        steps[next - 1].showModal();
      });
    });
    document.querySelectorAll("[data-support-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { btn.closest("dialog").close(); });
    });
    steps.forEach(function (dialog) {
      dialog.addEventListener("click", function (e) { if (e.target === dialog) dialog.close(); });
      dialog.addEventListener("close", function () {
        if (!steps.some(function (d) { return d.open; })) opener.focus();
      });
    });
  })();

  // 发送日志与弹窗内导出日志文件
  (function () {
    var opener = document.getElementById("send-logs-open"), dialog = document.getElementById("send-logs");
    if (!opener || !dialog) return;
    var title = document.getElementById("h-send-logs"), note = document.getElementById("send-logs-note");
    var codeEl = document.getElementById("send-logs-code"), copied = dialog.querySelector(".logs-copied");
    var busyText = dialog.querySelector(".logs-busy"), busy = false;
    var actionBtns = dialog.querySelectorAll("[data-logs-send], [data-logs-save]");
    function setBusy(state) {
      busy = state;
      actionBtns.forEach(function (b) {
        b.disabled = state;
        if (state) b.setAttribute("aria-busy", "true");
        else b.removeAttribute("aria-busy");
      });
    }
    function show(step, focusSelector) {
      dialog.querySelectorAll("[data-logs-step]").forEach(function (el) { el.hidden = el.dataset.logsStep !== step; });
      var target = focusSelector && dialog.querySelector('[data-logs-step="' + step + '"] ' + focusSelector);
      (target || title).focus();
    }
    function post(url) {
      var body = new FormData();
      body.append("token", cfg.token || "");
      body.append("note", note.value);
      return fetch(url, { method: "POST", body: body }).then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      });
    }
    function fail(text) {
      dialog.querySelector(".logs-error").textContent = text;
      show("fail", "[data-logs-save]");
    }
    function run(url, waiting, done) {
      if (busy) return;
      setBusy(true);
      busyText.lastChild.textContent = waiting;
      show("busy");
      post(url).then(done, function () { fail("没成功：Evo 的后台没有回答，关掉窗口重新打开再试"); })
        .then(function () { setBusy(false); });
    }
    opener.addEventListener("click", function () { show("ask"); dialog.showModal(); title.focus(); });
    dialog.querySelectorAll("[data-logs-send]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (busy) return;
        run(cfg.sendLogs, "正在打包、发送…", function (res) {
          if (!res.ok) return fail("没发出去：" + res.error);
          codeEl.textContent = res.code;
          copied.textContent = res.reused ? "日志内容未变化，已复用刚发送的短码" : "";
          note.value = "";
          show("done", "[data-logs-copy]");
        });
      });
    });
    dialog.querySelector("[data-logs-save]").addEventListener("click", function () {
      if (busy) return;
      run(cfg.saveLogs, "正在导出日志文件…", function (res) {
        if (!res.ok) return fail("导出没成功：" + res.error);
        dialog.querySelector(".logs-path").textContent = res.path;
        note.value = "";
        show("saved", "[data-logs-close]");
      });
    });
    dialog.querySelector("[data-logs-copy]").addEventListener("click", function () {
      var text = codeEl.textContent;
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () {
        copied.textContent = "已复制";
      }, function () {
        var range = document.createRange();
        range.selectNodeContents(codeEl);
        var sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        var ok = false;
        try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
        copied.textContent = ok ? "已复制" : "已选中，按 Ctrl+C 复制";
      });
    });
    dialog.querySelectorAll("[data-logs-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dialog.close(); });
    });
    dialog.addEventListener("cancel", function (e) { if (busy) e.preventDefault(); });
    dialog.addEventListener("click", function (e) { if (e.target === dialog && !busy) dialog.close(); });
    dialog.addEventListener("close", function () { opener.focus(); });
  })();

  // 导出日志文件
  (function () {
    var btn = document.getElementById("export-logs-open"), status = document.getElementById("export-logs-status");
    if (!btn || !status) return;
    var labelEl = btn.querySelector("[data-export-label]");
    var defaultLabel = labelEl ? labelEl.textContent : "导出日志文件";
    btn.addEventListener("click", function () {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      if (labelEl) labelEl.textContent = "正在导出…";
      status.className = "logs-status";
      status.textContent = "";
      var body = new FormData();
      body.append("token", cfg.token || "");
      fetch(cfg.saveLogs, { method: "POST", body: body })
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
        .then(function (res) {
          if (!res.ok) throw new Error(res.error || "没导出来");
          status.className = "logs-status ok";
          status.textContent = "已导出：" + res.path + "（已在资源管理器里选中，不会上传）";
        })
        .catch(function (e) { status.className = "logs-status bad"; status.textContent = "导出失败：" + e.message; })
        .finally(function () {
          btn.disabled = false;
          btn.removeAttribute("aria-busy");
          if (labelEl) labelEl.textContent = defaultLabel;
        });
    });
  })();

  var themeSelect = document.getElementById("theme-select");
  if (themeSelect && window.evoTheme) {
    function syncThemeSelect() { themeSelect.value = evoTheme(); }
    syncThemeSelect();
    themeSelect.addEventListener("change", function () { evoSetTheme(themeSelect.value); });
    document.addEventListener("evo-theme", syncThemeSelect);
  }

  (function () {
    var sideForm = document.getElementById("sidebar-auto-form");
    if (sideForm) sideForm.addEventListener("evo-autosaved", function (e) {
      if (window.evoSetAutoSeconds) window.evoSetAutoSeconds(e.detail.seconds);
    });
  })();

  // 试听
  document.querySelectorAll("form[data-sound-preview]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var btn = form.querySelector("button");
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "播放中…";
      fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Evo-Fetch": "1" } })
        .then(function (r) { return r.json(); })
        .then(function (s) { if (!s.ok) btn.textContent = "放不出来"; })
        .catch(function () { btn.textContent = "放不出来"; })
        .finally(function () {
          setTimeout(function () { btn.disabled = false; btn.textContent = "试听"; }, 1200);
        });
    });
  });

  var packSelect = document.getElementById("sound-pack");
  if (packSelect) packSelect.addEventListener("change", function () { packSelect.form.submit(); });

  // 音量
  var volume = document.getElementById("sound-volume"), volumeValue = document.getElementById("sound-volume-value");
  if (volume && volumeValue) {
    var volumeTimer = null;
    volume.addEventListener("input", function () {
      volumeValue.textContent = volume.value + "%";
      volume.setAttribute("aria-valuetext", volume.value + "%");
    });
    volume.addEventListener("change", function () {
      clearTimeout(volumeTimer);
      volumeTimer = setTimeout(function () {
        var form = volume.form, headers = { "X-Evo-Fetch": "1" };
        fetch(form.action, { method: "POST", body: new FormData(form), headers: headers })
          .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
          .then(function () {
            var body = new FormData();
            body.append("token", form.elements.token.value);
            body.append("name", "match_end");
            return fetch(cfg.soundPreview, { method: "POST", body: body, headers: headers });
          })
          .catch(function () { volumeValue.textContent = "没存上"; });
      }, 300);
    });
  }

  // 自定义提示音转 16 位 WAV 上传
  var MAX_SECONDS = Number(cfg.maxSeconds) || 5, MAX_FILE = 20 * 1024 * 1024;
  function toWav(audio) {
    var channels = Math.min(2, audio.numberOfChannels), n = audio.length, size = n * channels * 2;
    var out = new DataView(new ArrayBuffer(44 + size)), data = [], at = 44;
    function text(pos, s) { for (var i = 0; i < s.length; i++) out.setUint8(pos + i, s.charCodeAt(i)); }
    text(0, "RIFF"); out.setUint32(4, 36 + size, true); text(8, "WAVE");
    text(12, "fmt "); out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, channels, true);
    out.setUint32(24, audio.sampleRate, true); out.setUint32(28, audio.sampleRate * channels * 2, true);
    out.setUint16(32, channels * 2, true); out.setUint16(34, 16, true);
    text(36, "data"); out.setUint32(40, size, true);
    for (var c = 0; c < channels; c++) data.push(audio.getChannelData(c));
    for (var i = 0; i < n; i++) {
      for (c = 0; c < channels; c++) {
        var s = Math.max(-1, Math.min(1, data[c][i]));
        out.setInt16(at, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
        at += 2;
      }
    }
    return new Blob([out], { type: "audio/wav" });
  }
  document.querySelectorAll("form[data-sound-file]").forEach(function (form) {
    var input = form.querySelector("input[type=file]"), btn = form.querySelector("button");
    var key = form.elements.name.value, error = document.getElementById("sound-error-" + key);
    function fail(message) {
      error.textContent = message;
      error.hidden = false;
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      btn.textContent = "选择文件…";
      input.value = "";
    }
    btn.addEventListener("click", function () { input.click(); });
    input.addEventListener("change", function () {
      var file = input.files[0];
      if (!file) return;
      if (file.size > MAX_FILE) return fail("文件太大。请选一段不超过 " + MAX_SECONDS + " 秒的声音");
      error.hidden = true;
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      btn.textContent = "处理中…";
      file.arrayBuffer()
        .then(function (raw) { return new OfflineAudioContext(1, 1, 44100).decodeAudioData(raw); })
        .catch(function () { throw new Error("读不出这个文件。请换一个 MP3 或 WAV 文件再试"); })
        .then(function (audio) {
          if (audio.duration > MAX_SECONDS + 0.05) {
            throw new Error("这段声音有 " + audio.duration.toFixed(1) + " 秒，最长 " + MAX_SECONDS + " 秒。请剪短一些再选");
          }
          var body = new FormData();
          body.append("token", form.elements.token.value);
          body.append("name", key);
          body.append("filename", file.name);
          body.append("file", toWav(audio), key + ".wav");
          return fetch(form.action, { method: "POST", body: body, headers: { "X-Evo-Fetch": "1" } })
            .then(function (r) { return r.json(); }, function () { return { ok: false }; });
        })
        .then(function (s) {
          if (!s.ok) throw new Error(s.error || "没存上，请再试一次");
          history.replaceState(null, "", "#h-sounds");
          location.reload();
        })
        .catch(function (e) { fail(e.message); });
    });
  });

  // 截图统计异步回填 失败后在原位提供重试按钮
  if (cfg.shotsUsage) {
    var shotsLoading = false;
    function loadShotsUsage() {
      if (shotsLoading) return;
      var targets = document.querySelectorAll(".setting-desc[data-shots][aria-busy], .setting-desc[data-shots][data-shots-error]");
      if (!targets.length) return;
      shotsLoading = true;
      targets.forEach(function (el) {
        el.removeAttribute("data-shots-error");
        el.setAttribute("aria-busy", "true");
        el.textContent = "正在统计…";
      });
      fetch(cfg.shotsUsage, { cache: "no-store" })
        .then(function (r) { if (!r.ok) throw new Error(); return r.text(); })
        .then(function (html) {
          new DOMParser().parseFromString(html, "text/html").querySelectorAll("[data-shots]").forEach(function (el) {
            var old = document.getElementById(el.id);
            if (old) old.replaceWith(document.importNode(el, true));
          });
        })
        .catch(function () {
          document.querySelectorAll(".setting-desc[data-shots][aria-busy]").forEach(function (el) {
            el.removeAttribute("aria-busy");
            el.setAttribute("data-shots-error", "1");
            el.setAttribute("role", "status");
            el.setAttribute("aria-live", "polite");
            el.textContent = "没统计出来 ";
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn";
            btn.setAttribute("data-shots-retry", "");
            btn.style.marginLeft = "8px";
            btn.style.padding = "2px 10px";
            btn.textContent = "重试";
            btn.addEventListener("click", loadShotsUsage);
            el.appendChild(btn);
          });
        })
        .finally(function () { shotsLoading = false; });
    }
    loadShotsUsage();
  }

  // 收支公示异步回填：水池动画延后到卡片进入视口再启动，避免进设置页首帧抢占主线程与 GPU
  (function () {
    var card = document.getElementById("finance");
    if (!card || !cfg.financeCard) return;
    var waterObs = null;
    var loading = false;
    function startWater(canvas) {
      if (!canvas || !window.evoFinanceWater) return;
      if (waterObs) { waterObs.disconnect(); waterObs = null; }
      if (!window.IntersectionObserver) { evoFinanceWater(canvas); return; }
      waterObs = new IntersectionObserver(function (entries) {
        if (entries.some(function (en) { return en.isIntersecting; })) {
          waterObs.disconnect();
          waterObs = null;
          if (canvas.isConnected) evoFinanceWater(canvas);
        }
      }, { threshold: 0.05 });
      waterObs.observe(canvas);
    }
    function load(force) {
      if (loading) return;
      var slot = document.getElementById("finance-card");
      if (!slot) return;
      loading = true;
      slot.setAttribute("aria-busy", "true");
      slot.querySelectorAll("[data-finance-load]").forEach(function (b) { b.disabled = true; b.textContent = "正在读取…"; });
      fetch(cfg.financeCard + (force ? "?load=1" : ""), { cache: "no-store" })
        .then(function (r) { if (!r.ok) throw new Error(); return r.text(); })
        .then(function (html) {
          new DOMParser().parseFromString(html, "text/html").querySelectorAll("[data-finance]").forEach(function (el) {
            var old = document.getElementById(el.id);
            if (old) old.replaceWith(document.importNode(el, true));
          });
          card.hidden = !!document.querySelector("#finance-card[data-finance-missing]");
          startWater(document.querySelector("#finance-card .finance-water"));
          if (force) {
            var next = document.querySelector("#finance-card [data-finance-open], #finance-card [data-finance-load]");
            if (next) next.focus();
          }
        })
        .catch(function () {
          var now = document.getElementById("finance-card");
          if (!now) return;
          now.removeAttribute("aria-busy");
          var btns = now.querySelectorAll("[data-finance-load]");
          if (btns.length) {
            btns.forEach(function (b) { b.disabled = false; b.textContent = "重试"; });
            var err = now.querySelector(".finance-hint.finance-error");
            if (!err) {
              err = document.createElement("p");
              err.className = "finance-hint finance-error";
              err.setAttribute("role", "status");
              err.setAttribute("aria-live", "polite");
              var anchor = btns[0].closest(".finance-hint") || btns[0];
              if (anchor && anchor.parentNode === now) now.insertBefore(err, anchor);
              else now.appendChild(err);
            }
            err.textContent = "没有读到，请重试。";
          } else {
            now.textContent = "";
            var msg = document.createElement("p");
            msg.className = "finance-hint finance-error";
            msg.setAttribute("role", "status");
            msg.setAttribute("aria-live", "polite");
            msg.textContent = "没有读到，请重试。";
            var retry = document.createElement("button");
            retry.type = "button";
            retry.className = "btn finance-load-btn";
            retry.setAttribute("data-finance-load", "");
            retry.textContent = "重试";
            now.appendChild(msg);
            now.appendChild(retry);
          }
        })
        .finally(function () { loading = false; });
    }
    document.addEventListener("click", function (e) {
      var dialog = document.getElementById("finance-dialog");
      if (!dialog) return;
      if (e.target.closest("[data-finance-open]") && dialog.showModal) {
        dialog.showModal();
        dialog.querySelector("h2").focus();
      } else if (e.target.closest("[data-finance-load]")) {
        load(true);
      } else if (e.target.closest("[data-finance-close]") || e.target === dialog) {
        dialog.close();
        var opener = document.querySelector("[data-finance-open]");
        if (opener) opener.focus();
      }
    });
    load(false);
  })();

  // 直播独立代理测试
  (function () {
    var form = document.getElementById("esports-proxy-form");
    var btn = document.getElementById("esports-proxy-test");
    var input = document.getElementById("esports-proxy-url");
    var status = document.getElementById("esports-proxy-test-status");
    if (!form || !btn || !input || !status) return;
    input.addEventListener("input", function () {
      status.classList.remove("rec-saved", "update-error");
      status.textContent = "";
    });
    btn.addEventListener("click", function () {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      btn.textContent = "正在测试…";
      status.classList.remove("rec-saved", "update-error");
      status.textContent = "";
      var body = new FormData();
      body.append("token", form.elements.token.value);
      body.append("url", input.value);
      fetch(cfg.proxyTest, { method: "POST", body: body })
        .then(function (r) { return r.json(); })
        .then(function (res) {
          status.classList.toggle("rec-saved", !!res.ok);
          status.classList.toggle("update-error", !res.ok);
          status.textContent = res.ok ? (res.message || "代理可用") : (res.error || "代理不可用");
        })
        .catch(function () {
          status.classList.remove("rec-saved");
          status.classList.add("update-error");
          status.textContent = "测试失败：Evo 窗口和后台断开了";
        })
        .finally(function () {
          btn.disabled = false;
          btn.removeAttribute("aria-busy");
          btn.textContent = "测试代理";
        });
    });
  })();

  // 删截图提交反馈
  var cleanForm = document.getElementById("clean-form");
  if (cleanForm) {
    cleanForm.addEventListener("submit", function (e) {
      if (e.defaultPrevented) return;
      var btn = document.getElementById("clean-btn");
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      btn.textContent = "正在删除…";
    });
  }
})();
