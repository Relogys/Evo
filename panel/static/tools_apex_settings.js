import { localConfig } from "./tools_apex_config.js";

(() => {
  const form = document.getElementById("apex-plan");
  const history = document.getElementById("apex-plan-history");
  const preset = document.getElementById("apex-plan-preset");
  const fileInput = document.getElementById("apex-plan-file");
  const importButton = document.querySelector("#apex-plan-actions [data-action=import]");
  const output = document.getElementById("apex-plan-output");
  const status = document.getElementById("apex-plan-status");
  const fileStatus = document.getElementById("apex-plan-file-status");
  const copyStatus = document.getElementById("apex-plan-copy-status");
  let snapshotLaunch = "";
  const storeKey = "evo-apex-plans";
  const format = "evo-apex-settings";
  const maxHistory = 30;
  const maxFileSize = 32 * 1024;
  const settings = {
    video: {
      resolution: { label: "分辨率", max: 30, placeholder: "1920 × 1080",
        note: "游戏菜单里没有的分辨率，游戏可能会改回去；要用拉伸分辨率，应用后把 videoconfig.txt 设成只读" },
      displayMode: { label: "显示模式", options: ["全屏", "无边框窗口", "窗口"] },
      fov: { label: "视野", min: 70, max: 110 },
      sprintShake: { label: "冲刺镜头晃动", options: ["正常", "最小"] },
      vsync: { label: "垂直同步", options: ["禁用", "双缓冲", "三重缓冲", "自适应", "自适应（半速）"] },
      antialiasing: { label: "抗锯齿", options: ["无", "TSAA"] },
      adaptiveFps: { label: "自适应分辨率帧率目标", min: 0, max: 100 },
      texture: { label: "纹理串流预算", options: ["无", "很低", "低", "中", "高", "很高", "超高"] },
      shadows: { label: "太阳阴影细节", options: ["低", "高"] },
      volumetric: { label: "体积光", options: ["禁用", "启用"] },
      effects: { label: "特效细节", options: ["低", "中", "高"] },
      colorblind: { label: "色盲模式", options: ["关闭", "红色盲", "绿色盲", "蓝色盲"] },
    },
    controls: {
      mouseDpi: { label: "鼠标 DPI", min: 1, max: 100000 },
      mouseSens: { label: "鼠标灵敏度", min: 0.1, max: 20, step: "any" },
      adsSens: { label: "鼠标瞄准灵敏度倍率", min: 0.1, max: 10, step: "any" },
      mouseAim: { label: "键鼠瞄准", options: ["切换", "按住"] },
      controllerSens: { label: "手柄视角灵敏度", min: 1, max: 8 },
      controllerAds: { label: "手柄瞄准灵敏度", options: ["与视角相同", "1", "2", "3", "4", "5", "6", "7", "8"] },
      response: { label: "手柄响应曲线", options: ["经典", "稳定", "精准", "快速", "线性"] },
      deadzone: { label: "视角死区", options: ["无", "小", "大"] },
    },
    audio: {
      masterVolume: { label: "主音量（%）", min: 0, max: 100 },
      musicVolume: { label: "游戏音乐音量（%）", min: 0, max: 100 },
      lobbyMusicVolume: { label: "大厅音乐音量（%）", min: 0, max: 100 },
      sfxVolume: { label: "音效音量（%）", min: 0, max: 100 },
      dialogueVolume: { label: "对话音量（%）", min: 0, max: 100 },
      voiceVolume: { label: "接听语音聊天音量（%）", min: 0, max: 200 },
    },
  };
  const fields = { ...settings.video, ...settings.controls, ...settings.audio };
  const presets = {
    visibility: { sprintShake: "最小", shadows: "低", volumetric: "禁用", effects: "低" },
    holdAim: { mouseAim: "按住" },
  };
  const colors = {
    reticle: { label: "准星", input: document.getElementById("apex-reticle") },
    laser: { label: "激光", input: document.getElementById("apex-laser") },
  };

  for (const [group, entries] of Object.entries(settings)) {
    const container = form.querySelector(`[data-apex-fields="${group}"]`);
    for (const [key, setting] of Object.entries(entries)) {
      const label = document.createElement("label");
      const input = document.createElement(setting.options ? "select" : "input");
      label.className = "apex-tool-field";
      label.textContent = setting.label;
      input.name = key;
      if (setting.options) {
        input.add(new Option("未填写", ""));
        for (const value of setting.options) input.add(new Option(value, value));
      } else if (setting.max !== undefined && setting.min !== undefined) {
        input.type = "number";
        input.min = setting.min;
        input.max = setting.max;
        input.step = setting.step || "1";
      } else {
        input.type = "text";
        input.maxLength = setting.max;
        input.placeholder = setting.placeholder;
      }
      label.append(input);
      if (setting.note) {
        // 说明放在 label 外面（不算进输入框的名字），读屏用 aria-describedby 念
        const field = document.createElement("div");
        const note = document.createElement("p");
        field.className = "apex-tool-field";
        note.className = "note apex-tool-note";
        note.id = `apex-note-${key}`;
        note.textContent = setting.note;
        input.setAttribute("aria-describedby", note.id);
        field.append(label, note);
        container.append(field);
      } else {
        container.append(label);
      }
    }
  }

  function tell(message, error = false, target = status) {
    target.textContent = message;
    target.dataset.error = error;
  }

  function boundedText(value, max) {
    if (typeof value !== "string" || value.length > max) throw new Error("文字字段有误或超出长度限制");
    return value.trim();
  }

  function settingMatches(value, info) {
    if (info.options) return info.options.includes(value);
    if (info.min === undefined) return typeof value === "string" && value.length <= info.max;
    return Number.isFinite(value) && value >= info.min && value <= info.max &&
      (info.step === "any" || Number.isInteger(value));
  }

  function validate(plan) {
    if (!plan || plan.format !== format || plan.version !== 1) throw new Error("请选择由 Evo 导出的游戏设置方案");
    const normalized = { format, version: 1, name: boundedText(plan.name, 60), values: {}, colors: {},
      bindings: boundedText(plan.bindings, 2000), launch: boundedText(plan.launch, 2000) };
    for (const [key, info] of Object.entries(fields)) {
      const value = plan.values?.[key];
      if (value === undefined || value === "") continue;
      if (!settingMatches(value, info)) throw new Error(`${info.label}超出可填写范围`);
      normalized.values[key] = value;
    }
    for (const key of Object.keys(colors)) {
      const value = plan.colors?.[key];
      if (value === undefined) continue;
      if (typeof value !== "string" || !/^#[\da-f]{6}$/i.test(value)) throw new Error("颜色必须是六位 RGB 十六进制值");
      normalized.colors[key] = value.toLowerCase();
    }
    return normalized;
  }

  function readMxSnapshot(raw) {
    if (![1, 2].includes(raw.version)) throw new Error("暂不支持这个 MXTools 快照版本");
    const video = raw.videoConfig || {};
    const settings = raw.gameSettings?.settings || {};
    const profile = raw.gameSettings?.profile || {};
    const values = {};
    const importedColors = {};
    const number = (value) => typeof value === "string" && /^-?\d+(?:\.\d+)?$/.test(value) ? Number(value) : undefined;
    const option = (key, index) => fields[key].options[index];
    const percent = (value) => Math.round(number(value) * 100);
    const width = number(video["setting.defaultres"]);
    const height = number(video["setting.defaultresheight"]);
    const fullscreen = video["setting.fullscreen"];
    const borderless = video["setting.nowindowborder"];
    const aa = video["setting.mat_antialias_mode"];
    const bindings = Array.isArray(raw.gameSettings?.bindings) ? raw.gameSettings.bindings : [];
    const aimKeys = bindings.filter((binding) => binding?.input === "MOUSE2" && binding.context === 0);
    const aim = aimKeys.length === 1 ? aimKeys[0].command : "";
    const candidates = {
      resolution: Number.isSafeInteger(width) && width > 0 && Number.isSafeInteger(height) && height > 0 ? `${width} × ${height}` : undefined,
      displayMode: fullscreen === "1" ? "全屏" : fullscreen === "0" && ({ 0: "窗口", 1: "无边框窗口" })[borderless],
      sprintShake: option("sprintShake", number(profile.sprint_view_shake_style)),
      vsync: option("vsync", number(video["setting.mat_vsync_mode"])),
      antialiasing: aa === "0" ? "无" : aa === "12" ? "TSAA" : undefined,
      shadows: ({ 512: "低", 1024: "高" })[video["setting.csm_cascade_res"]],
      volumetric: ({ 0: "禁用", 1: "启用" })[video["setting.volumetric_lighting"]],
      colorblind: option("colorblind", number(profile.colorblind_mode)),
      mouseSens: number(settings.mouse_sensitivity),
      adsSens: settings.mouse_use_per_scope_sensitivity_scalars !== "1" ? number(settings.mouse_zoomed_sensitivity_scalar_0) : undefined,
      mouseAim: ({ "+zoom": "按住", "+toggle_zoom": "切换" })[aim],
      controllerSens: number(profile.gamepad_aim_speed) + 1,
      controllerAds: profile.gamepad_use_per_scope_ads_settings !== "1"
        ? option("controllerAds", number(profile.gamepad_aim_speed_ads_0) + 1) : undefined,
      response: option("response", number(profile.gamepad_look_curve)),
      deadzone: option("deadzone", number(profile.gamepad_deadzone_index_look)),
      masterVolume: percent(video["setting.sound_volume"]),
      sfxVolume: percent(profile.sound_volume_sfx),
      musicVolume: percent(profile.sound_volume_music_game),
      lobbyMusicVolume: percent(profile.sound_volume_music_lobby),
      dialogueVolume: percent(profile.sound_volume_dialogue),
      voiceVolume: percent(settings.sound_volume_voice),
    };
    for (const [key, value] of Object.entries(candidates)) {
      if (settingMatches(value, fields[key])) values[key] = value;
    }

    const hex = (channels) => "#" + channels.map((channel) => channel.toString(16).padStart(2, "0")).join("");
    const reticle = typeof profile.reticle_color === "string" ? profile.reticle_color.trim().split(/\s+/).map(number) : [];
    if (reticle.length === 3 && reticle.every((channel) => Number.isInteger(channel) && channel >= 0 && channel <= 255)) {
      importedColors.reticle = hex(reticle);
    }
    const laser = number(profile.laserSightColor);
    if (profile.laserSightColorCustomized === "1" && Number.isInteger(laser) && laser >= 0 && laser <= 0xffffff) {
      importedColors.laser = hex([laser & 255, (laser >> 8) & 255, (laser >> 16) & 255]);
    }
    const launch = raw.launchOptions?.raw;
    const plan = validate({ format, version: 1, name: "MXTools 导入", values, colors: importedColors,
      bindings: "", launch: typeof launch === "string" && launch.length <= 2000 ? launch : "" });
    if (!Object.keys(plan.values).length && !Object.keys(plan.colors).length && !plan.launch) {
      throw new Error("这份 MXTools 快照里没有能导入的设置");
    }
    return plan;
  }

  function currentPlan() {
    const values = {};
    for (const key of Object.keys(fields)) {
      const input = form.elements.namedItem(key);
      if (input.value) values[key] = input.type === "number" ? input.valueAsNumber : input.value;
    }
    const pickedColors = {};
    for (const [key, { input }] of Object.entries(colors)) {
      if (input.dataset.default !== "true") pickedColors[key] = input.value;
    }
    return validate({ format, version: 1, name: form.elements.namedItem("name").value, values, colors: pickedColors,
      bindings: form.elements.bindings.value, launch: snapshotLaunch });
  }

  function rgb(hex) {
    return [1, 3, 5].map((start) => parseInt(hex.slice(start, start + 2), 16)).join(" / ");
  }

  function render() {
    const colorLines = [];
    for (const [key, { input, label }] of Object.entries(colors)) {
      form.querySelectorAll(`[data-${key}]`).forEach((shape) => shape.setAttribute("stroke", input.value));
      colorLines.push(`${label} ${rgb(input.value)}`);
    }
    document.getElementById("apex-plan-rgb").textContent = `RGB · ${colorLines.join(" · ")}`;

    const lines = [];
    try {
      const plan = currentPlan();
      if (plan.name) lines.push(plan.name);
      for (const [key, value] of Object.entries(plan.values)) lines.push(`${fields[key].label}：${value}`);
      for (const [key, hex] of Object.entries(plan.colors)) lines.push(`${colors[key].label}颜色 RGB：${rgb(hex)}`);
      if (plan.bindings) lines.push(`键位\n${plan.bindings}`);
    } catch {
      // 填写中的无效数字由输入框报告，修正后再生成清单。
    }
    output.value = lines.join("\n");
  }

  function displayPlan(plan) {
    form.reset();
    form.elements.namedItem("name").value = plan.name;
    form.elements.bindings.value = plan.bindings;
    snapshotLaunch = plan.launch;
    for (const [key, value] of Object.entries(plan.values)) form.elements.namedItem(key).value = value;
    for (const [key, { input }] of Object.entries(colors)) {
      input.dataset.default = String(!Object.hasOwn(plan.colors, key));
      input.value = plan.colors[key] || input.defaultValue;
    }
    render();
  }

  function readHistory() {
    try {
      const entries = JSON.parse(localStorage.getItem(storeKey) || "[]");
      if (!Array.isArray(entries)) return [];
      return entries.slice(0, maxHistory).flatMap((entry) => {
        try {
          if (typeof entry?.id !== "string" || !Number.isFinite(entry.savedAt)) return [];
          return [{ id: entry.id, savedAt: entry.savedAt, plan: validate(entry.plan) }];
        } catch { return []; }
      });
    } catch { return []; }
  }

  function refreshHistory(entries, selected = "") {
    history.replaceChildren(new Option("选择一个方案", ""));
    for (const { id, savedAt, plan } of entries) {
      history.add(new Option(`${plan.name || "未命名方案"} · ${new Date(savedAt).toLocaleString("zh-CN")}`, id));
    }
    history.value = selected;
    document.querySelectorAll("#apex-plan-history-actions [data-action]:not([data-action=clear])")
      .forEach((button) => { button.disabled = !history.value; });
  }

  function writeHistory(entries, selected) {
    try { localStorage.setItem(storeKey, JSON.stringify(entries)); }
    catch { throw new Error("保存方案失败，可以改用导出 JSON"); }
    refreshHistory(entries, selected);
  }

  async function copyList() {
    if (!output.value) throw new Error("先填写要复制的设置");
    try { await navigator.clipboard.writeText(output.value); }
    catch {
      output.focus();
      output.select();
      if (!document.execCommand("copy")) return "已选中，按 Ctrl+C 复制";
    }
    return "已复制设置清单";
  }

  function download(plan) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(plan, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "evo-apex-settings.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function hasFormContent() {
    if (form.elements.namedItem("name").value.trim()) return true;
    if (form.elements.bindings.value.trim()) return true;
    if (snapshotLaunch.trim()) return true;
    for (const key of Object.keys(fields)) {
      if (form.elements.namedItem(key).value.trim()) return true;
    }
    for (const { input } of Object.values(colors)) {
      if (input.dataset.default !== "true") return true;
    }
    return false;
  }

  const actions = {
    save() {
      const plan = currentPlan();
      if (!output.value && !plan.launch) throw new Error("先填写要保存的设置");
      const id = crypto.randomUUID();
      writeHistory([{ id, savedAt: Date.now(), plan }, ...readHistory()].slice(0, maxHistory), id);
      return "已保存当前方案";
    },
    import() { fileInput.click(); },
    export() { download(currentPlan()); return "已生成 JSON 方案文件"; },
    copy: copyList,
    restore() {
      const entry = readHistory().find(({ id }) => id === history.value);
      if (!entry) throw new Error("找不到这份方案");
      displayPlan(entry.plan);
      history.value = entry.id;
      return "已载入方案";
    },
    async delete() {
      if (!await window.evoConfirm({
        title: "删除方案",
        message: "删除选中的方案？",
        confirmText: "删除",
        danger: true,
      })) return;
      writeHistory(readHistory().filter(({ id }) => id !== history.value));
      return "已删除方案";
    },
    async clear() {
      if (hasFormContent() && !await window.evoConfirm({
        title: "清空当前表单",
        message: "确定清空当前表单里已填写的配置与备注吗？未保存的内容将丢失。",
        confirmText: "清空",
        danger: true,
      })) return;
      displayPlan({ name: "", values: {}, colors: {}, bindings: "", launch: "" });
      refreshHistory(readHistory());
      return "已清空当前表单";
    },
  };

  for (const button of form.querySelectorAll("[data-action]")) {
    button.addEventListener("click", async () => {
      const key = button.dataset.action;
      const target = key === "copy" ? copyStatus : fileStatus;
      if (["save", "export", "copy"].includes(key) && !form.reportValidity()) return;
      try {
        const message = await actions[key]();
        if (message) tell(message, false, target);
      } catch (error) { tell(error.message, true, target); }
    });
  }

  form.addEventListener("submit", (event) => event.preventDefault());
  form.addEventListener("input", (event) => {
    if (event.target.type === "color") event.target.dataset.default = "false";
    render();
  });
  history.addEventListener("change", () => refreshHistory(readHistory(), history.value));
  preset.addEventListener("change", () => {
    if (!preset.value) return;
    for (const [key, value] of Object.entries(presets[preset.value])) form.elements.namedItem(key).value = value;
    tell(`已填入「${preset.selectedOptions[0].textContent}」`, false, fileStatus);
    preset.value = "";
    render();
  });
  let importVersion = 0;
  async function importFile(file) {
    const version = ++importVersion;
    try {
      if (file.size > maxFileSize) throw new Error("方案文件应小于 32 KB");
      const content = await file.text();
      if (version !== importVersion) return;
      const raw = JSON.parse(content.replace(/^\uFEFF/, ""));
      const legacy = raw?.kind === "apex-config-snapshot";
      const plan = legacy ? readMxSnapshot(raw) : validate(raw);
      displayPlan(plan);
      refreshHistory(readHistory());
      tell(legacy ? "已导入快照中可对应的设置，其余字段已跳过。" : "已导入方案", false, fileStatus);
    } catch (error) {
      if (version === importVersion) tell(error instanceof SyntaxError ? "无法解析 JSON 方案文件" : error.message, true, fileStatus);
    }
  }

  fileInput.addEventListener("change", () => {
    const file = fileInput.files[0];
    fileInput.value = "";
    if (file) void importFile(file);
  });

  window.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    importButton.classList.add("file-drag");
  });
  window.addEventListener("dragleave", (event) => {
    if (!event.relatedTarget && !document.elementFromPoint(event.clientX, event.clientY)) {
      importButton.classList.remove("file-drag");
    }
  });
  window.addEventListener("drop", (event) => {
    importButton.classList.remove("file-drag");
    const { files, types } = event.dataTransfer;
    if (!types.includes("Files")) return;
    event.preventDefault();
    if (files.length !== 1 || !files[0].name.toLowerCase().endsWith(".json")) {
      importVersion += 1;
      tell("请一次拖入一个 JSON 方案文件。", true, fileStatus);
      return;
    }
    void importFile(files[0]);
  });

  const config = localConfig(form, tell);
  const appliedFields = JSON.parse(form.dataset.appliedFields);
  for (const key of Object.keys(fields)) {
    if (!appliedFields.includes(key)) form.elements.namedItem(key).closest("label").firstChild.textContent += "（仅方案）";
  }

  function localAction(id, work) {
    const button = document.getElementById(id);
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await work(); }
      catch (error) { tell(error.message, true); }
      finally { button.disabled = false; }
    });
  }

  localAction("apex-config-read", async () => {
    const before = currentPlan();
    const local = await config.request("read");
    const plan = currentPlan();
    if (JSON.stringify(before) !== JSON.stringify(plan)) throw new Error("表单刚被修改，请重新读取当前设置");
    for (const key of appliedFields) delete plan.values[key];
    displayPlan(validate({ ...plan, values: { ...plan.values, ...local.values }, colors: local.colors }));
    tell("已读取当前游戏设置");
  });

  localAction("apex-config-apply", async () => {
    if (!form.reportValidity()) return;
    const plan = currentPlan();
    const requested = Object.fromEntries(Object.entries({ ...plan.values, ...plan.colors })
      .filter(([key]) => appliedFields.includes(key)));
    if (!Object.keys(requested).length) return tell("先填写可应用的游戏设置", true);
    await config.preview(requested, (key) => fields[key]?.label || `${colors[key].label}颜色`);
  });
  refreshHistory(readHistory());
  render();
})();
