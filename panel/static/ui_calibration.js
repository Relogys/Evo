// 管理识别校准画布、截图试读和本地配置。
import {
  applyHandleResize, applyMove, clampRect, clientToImagePoint, HistoryStack,
  normalizedToRect, rectToNormalized, calibrationConfirmation, calibrationSource, confirmationParams,
  editCalibrationBox, mergeCalibratedFields, replaceRecalibratedField,
} from "./ui_calibration_math.js";

const ui = (name) => document.getElementById(`ui-cal-${name}`);
const boot = JSON.parse(ui("bootstrap").textContent);
const pages = new Map(boot.pageTypes.map(([key, label, ready]) => [key, { label, ready }]));
const languages = new Map(boot.languages);
const fieldLabels = (entries) => new Map(entries.map(({ name, label }) => [name, label]));
const summaryLabels = fieldLabels(boot.summaryFields);
const customLabels = fieldLabels(boot.summaryFields.filter(({ name }) => !isTeammate(name)));
const packLabels = fieldLabels(boot.packFields);
const extraLabels = new Map(Object.entries(boot.extraPageFields).map(([page, items]) => [page, fieldLabels(items)]));
const themeStatus = { ok: "good", low_score: "warn", out_of_range: "warn", not_found: "bad", parse_fail: "bad" };
const viewport = ui("viewport");
const stage = ui("stage");
const svg = ui("svg");
const image = ui("image");
const coords = ["x", "y", "w", "h"].map(ui);
const dialog = ui("dialog");
const handles = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
const minZoom = 0.25;
const maxZoom = 5;
const placeholder = "—";

let profiles = new Map(boot.profiles.map((profile) => [profile.profile_id, profile]));
let picture = null;
let work = null;
let fields = [];
let selected = null;
let profileId = null;
let history = new HistoryStack();
let readings = new Map();
let crossCheck = { key: "", problems: [] };
let diagnosis = null;
let busy = false;
let mode = "select";
let space = false;
let gesture = null;
let numberEdit = null;
let pendingConfirmation = null;
let view = { x: 0, y: 0, scale: 1, fit: true };

function notify(message, tone = "pending") {
  const status = ui("status");
  status.textContent = message;
  status.dataset.tone = message ? tone : "";
}

async function post(endpoint, params) {
  const body = new FormData();
  body.set("token", boot.token);
  for (const [key, value] of Object.entries(params)) body.set(key, value);
  const response = await fetch(boot.urls[endpoint], { method: "POST", body });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data?.ok) throw new Error(data?.error || `操作失败（${response.status}）`);
  return data;
}

async function run(message, action) {
  if (busy || gesture) return;
  finishCoordinates();
  busy = true;
  notify(message);
  renderControls();
  try {
    await action();
  } catch (error) {
    notify(error.message || "操作失败，请重试", "bad");
  } finally {
    busy = false;
    if (work) showEnvironment(work.env);
    render();
  }
}

function environment() {
  return { page_type: ui("page-type").value, language: ui("language").value, aspect: ui("aspect").value };
}

function canUse(env) {
  return Boolean(pages.get(env.page_type)?.ready && languages.has(env.language));
}

function canEdit() {
  return Boolean(work && picture && canUse(work.env) && !busy);
}

function selectOption(control, value, label) {
  const existing = Array.from(control.options).find((option) => option.value === value);
  control.querySelectorAll("[data-extra]").forEach((option) => { if (option !== existing) option.remove(); });
  if (!existing) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    option.dataset.extra = "";
    control.append(option);
  }
  control.value = value;
}

function showEnvironment(env) {
  ui("page-type").value = env.page_type;
  selectOption(ui("language"), env.language, env.language);
  selectOption(ui("aspect"), env.aspect, `${env.aspect} : 1`);
}

function profileEnvironment(profile) {
  const named = Object.keys(boot.aspects).find((key) => boot.aspects[key] === profile.game_aspect);
  return { page_type: profile.page_type, language: profile.page_type === "pack" ? ui("language").value : profile.language,
    aspect: named || String(profile.game_aspect ?? "auto") };
}

function blackBars(profile) {
  const [width, height] = profile.resolution;
  const [x, y, w, h] = profile.content_rect;
  return JSON.stringify([x / width, y / height, (width - x - w) / width, (height - y - h) / height]);
}

function updateProfiles(list) {
  profiles = new Map(list.map((profile) => [profile.profile_id, profile]));
}

function savedFields(profile, uncertainFields = null) {
  const [w, h] = profile.resolution;
  const fingerprint = work.data.official_fingerprint;
  const outdated = profile.official_fingerprint && fingerprint && profile.official_fingerprint !== fingerprint;
  return Object.entries(profile.fields).filter(([name]) => supportsCustom() || isStandard(name)).map(([name, saved]) => ({
    name, rect: normalizedToRect(saved.normalized_roi, w, h), confirmed: saved.user_confirmed,
    source: saved.source, uncertain: uncertainFields?.includes(name) ?? (saved.source === "assisted" && !saved.verified),
    saved: { ...saved, verified: !outdated && (uncertainFields !== null || profile.verified) && saved.verified,
      derived: Boolean(profile.metadata?.derived_fields?.includes(name)),
      confidence: outdated ? null : saved.confidence },
  }));
}

function officialFields() {
  return Object.entries(work.data.official_boxes).map(([name, entry]) => ({
    name, rect: entry.pixel_roi, confirmed: false, source: "official", saved: null,
  }));
}

function openWorkspace(width, height, env, data, profile, loadedPicture) {
  const sameStage = work?.width === width && work?.height === height && picture === loadedPicture;
  work = { width, height, env, data: { ...data, calibration_metadata: profile?.metadata ?? {} } };
  picture = loadedPicture;
  if (picture) {
    image.width = width;
    image.height = height;
    if (image.getAttribute("src") !== picture.url) image.src = picture.url;
  } else {
    image.removeAttribute("src");
  }
  image.hidden = !picture;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  stage.style.width = `${width}px`;
  stage.style.height = `${height}px`;
  stage.hidden = false;
  ui("empty").hidden = true;
  ui("size").textContent = `${width} × ${height}${picture ? "" : " · 配置预览"}`;
  ui("cursor").textContent = "";
  showEnvironment(env);
  fields = profile ? savedFields(profile) : officialFields();
  if (profile && env.page_type === "summary") {
    fields.push(...officialFields().filter(({ name }) => isTeammate(name)
      && !Object.hasOwn(profile.fields, name)));
  }
  if (profile && extraLabels.has(env.page_type)) {
    fields.push(...officialFields().filter(({ name }) => !Object.hasOwn(profile.fields, name)));
  }
  profileId = profile?.profile_id ?? null;
  selected = null;
  mode = "select";
  readings = new Map();
  crossCheck = { key: "", problems: [] };
  diagnosis = null;
  history = new HistoryStack();
  commit();
  if (!sameStage) fitView();
}

function readFile(input, runFile) {
  const [file] = input.files;
  input.value = "";
  if (file) runFile(file);
}

function loadPicture(endpoint, params) {
  const env = environment();
  if (!canUse(env)) {
    notify("请选择支持试读的页面类型和语言", "warn");
    return;
  }
  run("正在载入截图…", async () => {
    let data = await post(endpoint, { ...env, ...params });
    updateProfiles(data.profiles);
    const { width, height, image_id: id, url } = data;
    let profile = data.editor_profile;
    const previous = profiles.get(profileId);
    if (previous && !picture && previous.resolution[0] === width && previous.resolution[1] === height
        && JSON.stringify(profileEnvironment(previous)) === JSON.stringify(env)) {
      data = await loadDefaults(width, height, env, previous);
      profile = data.editor_profile ?? previous;
    }
    openWorkspace(width, height, env, data, profile, { id, url });
    if (endpoint === "upload") ui("match").value = "";
    notify(profile ? `已载入配置 ${profile.profile_id}` : "已载入截图", "good");
  });
}

function uploadPicture(file) {
  if (!/\.(png|jpe?g|webp)$/i.test(file.name) && !["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
    notify("请选择 PNG、JPG 或 WEBP 截图", "bad");
    return;
  }
  loadPicture("upload", { file });
}

async function loadDefaults(width, height, env, profile = null) {
  const bars = profile ? { bars: blackBars(profile) } : {};
  const preferred = profile?.profile_id ? { profile_id: profile.profile_id } : {};
  const data = await post("defaults", { width, height, ...env, ...bars, ...preferred });
  updateProfiles(data.profiles);
  return data;
}

async function activateProfile(profile) {
  const [width, height] = profile.resolution;
  const env = profileEnvironment(profile);
  const currentPicture = picture && work.width === width && work.height === height ? picture : null;
  const data = canUse(env) && width >= 16 && height >= 16 && width <= 7680 && height <= 4320
    ? await loadDefaults(width, height, env, profile) : { official_boxes: {} };
  const editor = data.editor_profile?.profile_id === profile.profile_id ? data.editor_profile : profile;
  openWorkspace(width, height, env, data, editor, currentPicture);
  notify(currentPicture ? `已载入配置 ${profile.profile_id}` : "已打开配置预览，可载入同尺寸截图试读", "good");
}

function statusFor(box) {
  const result = readings.get(readingKey(box));
  if (result?.status !== "ok" && (result?.applicable === false || (result && isTeammate(box.name)))) {
    return { tone: "pending", label: "本帧未读到", result };
  }
  if (result) return { tone: themeStatus[result.status] || "bad", label: result.status_text || "试读失败", result };
  if (box.saved?.verified) return { tone: "good", label: box.saved.derived ? "按位置推导" : "已验证", result: null };
  return { tone: "pending", label: "未测试", result: null };
}

function currentBox() { return fields.find(({ name }) => name === selected); }
function isTeammate(name) { return name.startsWith("teammate_"); }
function onPackPage() { return work?.env.page_type === "pack"; }
function supportsCustom() { return ["summary", "custom"].includes(work?.env.page_type); }
function labelsForPage() {
  if (onPackPage()) return packLabels;
  if (work?.env.page_type === "custom") return customLabels;
  return extraLabels.get(work?.env.page_type) ?? summaryLabels;
}
function isStandard(name) { return labelsForPage().has(name); }
function nextUnboundField() {
  return Array.from(labelsForPage().keys()).find((key) => !fields.some(({ name }) => name === key));
}
function labelFor(name) {
  return work?.data.official_boxes[name]?.label || labelsForPage().get(name) || name;
}
function readingKey({ name, rect }) { return `${name}:${rect.join(",")}`; }
function checkKey() {
  return fields.filter(({ name }) => isStandard(name) && !isTeammate(name)).map(readingKey).sort().join(";");
}

function svgRect(rect) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  ["x", "y", "width", "height"].forEach((attribute, index) => node.setAttribute(attribute, rect[index]));
  return node;
}

function renderBoxes() {
  const box = currentBox();
  const ordered = fields.filter(({ name }) => name !== selected);
  if (box) ordered.push(box);
  const nodes = ordered.map((field) => {
    const node = svgRect(field.rect);
    node.classList.add("ui-cal-outline");
    node.classList.toggle("is-selected", field === box);
    node.classList.toggle("is-uncertain", Boolean(field.uncertain));
    node.classList.toggle("is-teammate", isTeammate(field.name));
    const title = document.createElementNS(node.namespaceURI, "title");
    title.textContent = labelFor(field.name);
    node.append(title);
    node.dataset.field = field.name;
    node.dataset.tone = statusFor(field).tone;
    return node;
  });
  if (box && canEdit()) {
    const [x, y, w, h] = box.rect;
    const size = 10 / view.scale;
    for (const handle of handles) {
      const cx = x + (handle.includes("w") ? 0 : handle.includes("e") ? w : w / 2);
      const cy = y + (handle.includes("n") ? 0 : handle.includes("s") ? h : h / 2);
      const node = svgRect([cx - size / 2, cy - size / 2, size, size]);
      node.classList.add("ui-cal-handle");
      node.dataset.handle = handle;
      nodes.push(node);
    }
  }
  if (gesture?.draft) {
    const node = svgRect(gesture.draft);
    node.classList.add("ui-cal-outline", "is-draft");
    nodes.push(node);
  }
  svg.replaceChildren(...nodes);
}

function option(value, label) {
  const node = document.createElement("option");
  node.value = value;
  node.textContent = label;
  return node;
}

function renderProfiles() {
  const list = ui("profiles");
  list.replaceChildren(option("", profiles.size ? "选择已保存配置" : "没有已保存配置"));
  for (const profile of profiles.values()) {
    const [w, h] = profile.resolution;
    const page = pages.get(profile.page_type)?.label ?? profile.page_type;
    const language = profile.page_type === "pack" ? "自动识别" : languages.get(profile.language) ?? profile.language;
    list.append(option(profile.profile_id, `${profile.profile_id} · ${page} · ${language} · ${w} × ${h}`));
  }
  list.value = profileId || "";
}

function renderFields(keepFocus = false) {
  const nodes = fields.map((box) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ui-cal-field";
    button.classList.toggle("is-uncertain", Boolean(box.uncertain));
    button.setAttribute("aria-pressed", String(box.name === selected));
    const title = document.createElement("span");
    title.textContent = labelFor(box.name);
    const status = document.createElement("span");
    const { tone, label, result } = statusFor(box);
    status.dataset.tone = box.uncertain ? "warn" : tone;
    status.className = "num";
    const text = box.uncertain ? "待微调" : label;
    status.textContent = result?.display_value != null && result.value != null ? `${text} · ${result.display_value}` : text;
    button.append(title, status);
    button.addEventListener("click", () => selectBox(box.name, true));
    item.append(button);
    return item;
  });
  ui("fields").replaceChildren(...nodes);
  ui("no-fields").hidden = nodes.length > 0;
  if (keepFocus) nodes[fields.findIndex(({ name }) => name === selected)]?.firstElementChild.focus();
}

function renderCoordinates(box, skip = -1) {
  const limits = [work.width - box.rect[2], work.height - box.rect[3], work.width - box.rect[0], work.height - box.rect[1]];
  coords.forEach((input, index) => {
    input.max = limits[index];
    if (index !== skip) input.value = box.rect[index];
  });
}

function renderReading(box) {
  const { result } = statusFor(box);
  ui("value").textContent = displayReading(result);
  ui("raw").textContent = result?.raw || placeholder;
  const score = result ? result.score : box.saved?.confidence;
  ui("confidence").textContent = Number.isFinite(score) ? `${(score * 100).toFixed(1)}%` : placeholder;
  ui("time").textContent = Number.isFinite(result?.ms) ? `${result.ms.toFixed(0)} ms` : placeholder;
}

function displayReading(result) {
  return result?.value == null ? placeholder : (result.display_value ?? String(result.value));
}

function renderConfirmation(box) {
  const source = {
    manual: ["手动编辑", "pending"], auto: ["自动校准", "good"],
    assisted: ["辅助校准", "warn"], official: ["默认", "pending"],
  };
  const [label, tone] = box.confirmed ? ["人工确认", "good"] : source[box.source];
  ui("source").textContent = label;
  ui("source").dataset.tone = tone;
  ui("confirmed").checked = box.confirmed;
  ui("uncertain").hidden = !box.uncertain;
}

function renderEditor() {
  const box = currentBox();
  ui("editor").hidden = !box;
  if (!box) return;
  const binding = ui("binding");
  const choices = Array.from(labelsForPage().keys(), (key) => {
    const used = key !== box.name && fields.some(({ name }) => name === key);
    const entry = option(key, used ? `${labelFor(key)}（已绑定）` : labelFor(key));
    entry.disabled = used;
    return entry;
  });
  if (supportsCustom()) choices.push(option("custom", "自定义区域"));
  binding.replaceChildren(...choices);
  binding.value = isStandard(box.name) ? box.name : "custom";
  renderCoordinates(box);
  renderConfirmation(box);
  renderReading(box);
}

function renderProblems() {
  const problems = crossCheck.problems.length && crossCheck.key !== checkKey()
    ? ["识别框已修改，请重新测试全部字段。"] : crossCheck.problems;
  ui("problems").hidden = !problems.length;
  ui("problem-list").replaceChildren(...problems.map((problem) => {
    const item = document.createElement("li");
    item.textContent = problem;
    return item;
  }));
}

function renderDiagnosis() {
  ui("diagnosis").hidden = !diagnosis;
  if (!diagnosis) return;
  const modes = {
    auto: ["自动校准通过", "good"],
    assisted: ["辅助校准：请微调待确认框", "warn"],
    failed: ["未找到可校准的识别框", "bad"],
  };
  const [label, tone] = modes[diagnosis.mode];
  ui("diagnosis-mode").textContent = label;
  ui("diagnosis-mode").dataset.tone = tone;
  ui("preserved").hidden = !diagnosis.preserved_fields.length;
  ui("preserved").textContent = `已保留 ${diagnosis.preserved_fields.length} 个已确认识别框`;
  ui("warnings").hidden = !diagnosis.warnings.length;
  ui("warnings").replaceChildren(...diagnosis.warnings.map((warning) => {
    const item = document.createElement("li");
    item.textContent = warning;
    return item;
  }));
}

function renderControls() {
  const edit = canEdit();
  const loaded = Boolean(work);
  const box = currentBox();
  const knownProfile = profiles.has(profileId);
  for (const name of ["upload", "import", "page-type", "language", "aspect"]) ui(name).disabled = busy;
  ui("match").disabled = busy || !["summary", "custom"].includes(environment().page_type) || !boot.recentMatches.length;
  ui("profiles").disabled = busy || !profiles.size;
  for (const name of ["delete-profile", "export"]) ui(name).disabled = busy || !knownProfile;
  for (const name of ["zoom-in", "zoom-out", "fit", "actual-size", "pan"]) ui(name).disabled = !loaded;
  for (const name of ["draw", "add"]) ui(name).disabled = !edit || (!supportsCustom() && !nextUnboundField());
  for (const control of [...coords, ui("binding"), ui("delete-box"), ui("test-field")]) control.disabled = !edit || !box;
  const summary = edit && work.env.page_type === "summary";
  ui("auto").disabled = !edit || work.env.page_type === "custom";
  ui("recalibrate-field").disabled = !summary || !isStandard(box?.name) || isTeammate(box.name);
  ui("confirmed").disabled = ui("auto").disabled || !isStandard(box?.name);
  ui("defaults").disabled = !edit || !Object.keys(work.data.official_boxes).length;
  ui("reset").disabled = !edit;
  ui("save").disabled = ui("test-all").disabled = !edit || !fields.length;
  ui("save-annotated").disabled = busy || !picture || !image.complete || !image.naturalWidth;
  ui("undo").disabled = !edit || !history.canUndo();
  ui("redo").disabled = !edit || !history.canRedo();
  ui("draw").setAttribute("aria-pressed", String(mode === "draw"));
  ui("pan").setAttribute("aria-pressed", String(mode === "pan"));
  viewport.dataset.cursor = gesture?.kind === "pan" ? "panning" : mode === "pan" || space ? "pan" : mode;
}

function render() {
  renderProfiles();
  renderBoxes();
  renderFields();
  renderEditor();
  renderProblems();
  renderDiagnosis();
  renderControls();
}

function selectBox(name, keepFocus = false) {
  finishCoordinates();
  selected = name;
  renderBoxes();
  renderFields(keepFocus);
  renderEditor();
  renderControls();
}

function snapshot() {
  const currentReadings = new Map(fields.map((box) => [readingKey(box), readings.get(readingKey(box))]));
  return { fields, selected, profileId, data: work.data, readings: currentReadings, crossCheck, diagnosis };
}

function commit() {
  history.push(snapshot());
}

function restoreStep(direction) {
  if (!canEdit() || gesture) return;
  const restored = history[direction]();
  if (!restored) return;
  ({ fields, selected, profileId, readings, crossCheck, diagnosis } = restored);
  work.data = restored.data;
  render();
}

function nextCustom() {
  let index = 1;
  while (fields.some(({ name }) => name === `custom_${index}`)) index++;
  return `custom_${index}`;
}

function addBox(rect) {
  const name = supportsCustom() ? nextCustom() : nextUnboundField();
  if (!name) return;
  fields.push({ name, rect, confirmed: true, source: "manual", saved: null });
  selected = name;
  mode = "select";
  commit();
  render();
}

function addCenteredBox() {
  if (!canEdit()) return;
  const { width, height } = work;
  const w = Math.min(160, width / 2), h = Math.min(60, height / 2);
  const x = (viewport.clientWidth / 2 - view.x) / view.scale;
  const y = (viewport.clientHeight / 2 - view.y) / view.scale;
  addBox(applyMove(clampRect([(width - w) / 2, (height - h) / 2, w, h], width, height),
    x - width / 2, y - height / 2, width, height));
  coords[0].focus();
}

function removeBox() {
  if (!canEdit() || !selected || gesture) return;
  const index = fields.findIndex(({ name }) => name === selected);
  fields.splice(index, 1);
  selected = fields[Math.min(index, fields.length - 1)]?.name ?? null;
  commit();
  render();
  if (selected) ui("fields").querySelector('[aria-pressed="true"]').focus();
  else ui("add").focus();
}

function editBox(original, rect) {
  const updated = editCalibrationBox(original, rect);
  fields[fields.findIndex(({ name }) => name === original.name)] = updated;
  return updated;
}

function finishCoordinates() {
  if (!numberEdit) return;
  if (currentBox() !== numberEdit.original) commit();
  numberEdit = null;
  renderEditor();
  renderFields();
  renderProblems();
  renderControls();
}

function paintView() {
  stage.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
  ui("scale").textContent = `${(view.scale * 100).toFixed(view.scale < 0.25 ? 1 : 0)}%`;
}

function fitView() {
  if (!work) return;
  const { width, height } = work;
  const scale = Math.min(viewport.clientWidth / width, viewport.clientHeight / height, maxZoom);
  if (scale <= 0) return;
  view = { x: (viewport.clientWidth - width * scale) / 2, y: (viewport.clientHeight - height * scale) / 2, scale, fit: true };
  paintView();
  renderBoxes();
}

function zoomTo(scale, x = viewport.clientWidth / 2, y = viewport.clientHeight / 2) {
  if (!work || gesture) return;
  scale = Math.max(minZoom, Math.min(maxZoom, scale));
  const factor = scale / view.scale;
  view = { x: x - (x - view.x) * factor, y: y - (y - view.y) * factor, scale, fit: false };
  paintView();
  renderBoxes();
}

function pointAt(event) {
  return clientToImagePoint(event.clientX, event.clientY, svg.getBoundingClientRect(), work.width, work.height);
}

function beginGesture(event) {
  if (!work || gesture || !event.isPrimary || ![0, 1].includes(event.button)) return;
  finishCoordinates();
  const pan = event.button === 1 || mode === "pan" || space;
  const rect = event.target.closest("rect");
  const handle = rect?.dataset.handle;
  const point = pointAt(event);
  if (!pan) {
    if (!canEdit() || (!handle && (point[0] < 0 || point[0] > work.width || point[1] < 0 || point[1] > work.height))) return;
  }
  event.preventDefault();
  viewport.focus({ preventScroll: true });
  viewport.setPointerCapture(event.pointerId);
  gesture = { id: event.pointerId, clientX: event.clientX, clientY: event.clientY, point, moved: false };
  if (pan) {
    Object.assign(gesture, { kind: "pan", x: view.x, y: view.y });
  } else if (mode === "draw" || (!handle && !rect?.dataset.field)) {
    gesture.kind = "draw";
  } else {
    if (!handle) selectBox(rect.dataset.field);
    Object.assign(gesture, { kind: handle ? "resize" : "move", handle, original: currentBox() });
  }
  renderControls();
}

function moveGesture(event) {
  if (!work) return;
  const point = pointAt(event);
  const [x, y] = point.map(Math.floor);
  ui("cursor").textContent = x >= 0 && x < work.width && y >= 0 && y < work.height ? `X ${x} · Y ${y}` : "";
  if (gesture?.id !== event.pointerId) return;
  const dxClient = event.clientX - gesture.clientX, dyClient = event.clientY - gesture.clientY;
  if (!gesture.moved && Math.hypot(dxClient, dyClient) < 3) return;
  gesture.moved = true;
  if (gesture.kind === "pan") {
    Object.assign(view, { x: gesture.x + dxClient, y: gesture.y + dyClient, fit: false });
    paintView();
    return;
  }
  const [startX, startY] = gesture.point;
  const dx = point[0] - startX, dy = point[1] - startY;
  const { width, height } = work;
  if (gesture.kind === "draw") {
    gesture.draft = clampRect([startX, startY, dx, dy], width, height);
  } else {
    const original = gesture.original;
    const rect = gesture.kind === "move" ? applyMove(original.rect, dx, dy, width, height)
      : applyHandleResize(original.rect, gesture.handle, dx, dy, width, height);
    const box = editBox(original, rect);
    renderCoordinates(box);
    renderConfirmation(box);
    renderReading(box);
  }
  renderBoxes();
}

function endGesture(event, cancelled = false) {
  if (gesture?.id !== event.pointerId) return;
  if (!cancelled) moveGesture(event);
  const { kind, original, draft } = gesture;
  gesture = null;
  if (viewport.hasPointerCapture(event.pointerId)) viewport.releasePointerCapture(event.pointerId);
  if (!cancelled && kind === "draw" && draft) {
    addBox(draft);
    return;
  }
  if (original && currentBox() !== original) {
    if (cancelled) editBox(original, original.rect);
    else commit();
  }
  render();
}

function confirmAction(title, message, buttonText, action) {
  pendingConfirmation = action;
  ui("dialog-title").textContent = title;
  ui("dialog-text").textContent = message;
  ui("dialog-confirm").textContent = buttonText;
  dialog.returnValue = "";
  dialog.showModal();
}

function restoreOfficial() {
  if (!canEdit()) return;
  fields = officialFields();
  selected = null;
  diagnosis = null;
  crossCheck = { key: "", problems: [] };
  work.data = { ...work.data, calibration_metadata: {} };
  commit();
  render();
  notify("已载入官方默认框", "good");
}

function testBoxes(all) {
  if (!canEdit() || !fields.length || (!all && !currentBox())) return;
  const boxes = all ? fields : [currentBox()];
  run(all ? "正在测试全部字段…" : "正在测试当前框…", async () => {
    const box = boxes[0];
    const params = { image_id: picture.id, ...work.env, aspect: work.data.fitted_aspect ?? work.env.aspect,
      bars: blackBars({ resolution: [work.width, work.height], content_rect: work.data.content_rect }) };
    if (all) {
      const fieldRois = Object.fromEntries(boxes.map(({ name, rect }) => [name, rect]));
      const { result } = await post("testAll", { ...params, field_rois: JSON.stringify(fieldRois) });
      for (const item of boxes) readings.set(readingKey(item), result.fields[item.name]);
      crossCheck = { key: checkKey(), problems: result.problems || [] };
      const passed = Object.values(result.fields).filter(({ status }) => status === "ok").length;
      notify(`${passed} / ${boxes.length} 项试读正常`, result.ok ? "good" : "warn");
    } else {
      const { result } = await post("testField", { ...params,
        field_name: isStandard(box.name) ? box.name : "custom", pixel_roi: JSON.stringify(box.rect) });
      readings.set(readingKey(box), result);
      const { tone, label } = statusFor(box);
      notify(`${labelFor(box.name)} · ${label}`, tone);
    }
    history.replace(snapshot());
  });
}

function autoCalibrate() {
  if (!canEdit() || work.env.page_type === "custom") return;
  run(`正在自动校准${pages.get(work.env.page_type).label}…`, async () => {
    const data = await post("autoCalibrate", {
      image_id: picture.id, ...work.env, ...confirmationParams(fields, isStandard),
      ...(profileId ? { profile_id: profileId } : {}),
    });
    const { mode, preserved_fields, warnings } = data;
    diagnosis = { mode, preserved_fields, warnings: [...warnings] };
    if (mode === "failed") {
      diagnosis.warnings.push(`请检查截图是否为${pages.get(work.env.page_type).label}，也可以手动框选并试读。`);
      history.replace(snapshot());
      notify("未完成自动校准，已保留画布上的识别框", "warn");
      return;
    }
    const { content_rect, bars, official_boxes, base_transform, official_fingerprint, game_aspect, fitted_aspect } = data;
    work.data = { ...work.data, content_rect, bars, official_boxes, base_transform, official_fingerprint, game_aspect,
      fitted_aspect, calibration_metadata: data.profile.metadata };
    fields = mergeCalibratedFields(fields, savedFields(data.profile, data.uncertain_fields), isStandard);
    profileId = data.profile.profile_id;
    if (!currentBox()) selected = data.uncertain_fields[0] ?? null;
    for (const box of fields) {
      const result = data.validation.fields[box.name];
      if (result) readings.set(readingKey(box), result);
    }
    crossCheck = { key: checkKey(), problems: data.validation.problems || [] };
    commit();
    notify(mode === "auto" ? "自动校准通过，可保存配置" : "已生成识别框，请检查待微调项", mode === "auto" ? "good" : "warn");
  });
}

function recalibrateField() {
  const box = currentBox();
  if (!canEdit() || work.env.page_type !== "summary" || !isStandard(box?.name) || isTeammate(box.name)) return;
  run("正在重校准当前框…", async () => {
    const { width, height, data } = work;
    const { result } = await post("recalibrateField", {
      image_id: picture.id, ...work.env, field_name: box.name, current_roi: JSON.stringify(box.rect),
      bars: blackBars({ resolution: [width, height], content_rect: data.content_rect }),
    });
    if (!result.pixel_roi) {
      notify(`${labelFor(box.name)} · 未定位到识别框，可手动调整`, "warn");
      return;
    }
    fields = replaceRecalibratedField(fields, result);
    readings.set(readingKey(fields.find(({ name }) => name === box.name)), result.reading);
    crossCheck = { ...crossCheck, key: "" };
    commit();
    notify(`${labelFor(box.name)} · ${result.verified ? "重校准通过" : "待微调"}`, result.verified ? "good" : "warn");
  });
}

function calibrationField(box) {
  const { width, height, data } = work;
  const official = data.official_boxes[box.name];
  const [ox, oy, sx, sy] = official?.base_transform ?? data.base_transform;
  const [x, y, w, h] = box.rect;
  const { result } = statusFor(box);
  const score = result ? result.score : box.saved?.confidence;
  return {
    field: box.name,
    source: box.source,
    normalized_roi: rectToNormalized(box.rect, width, height),
    base_roi: box.saved?.base_roi ?? [(x - ox) / sx, (y - oy) / sy, w / sx, h / sy],
    // 数组锚点的位置已经计入基准映射，Schema v1 的 anchor 字段只接受字符串。
    anchor: box.saved?.anchor ?? (typeof official?.anchor === "string" ? official.anchor : null),
    anchor_offset: box.saved?.anchor_offset ?? null,
    verified: !box.uncertain && (result?.status === "ok" || (Boolean(box.saved?.verified)
      && (!result || box.saved.derived || isTeammate(box.name) || result.applicable === false))),
    user_confirmed: box.confirmed,
    confidence: Number.isFinite(score) ? Math.max(0, Math.min(1, score)) : null,
  };
}

function saveProfile() {
  if (!canEdit() || !fields.length) return;
  run("正在保存校准配置…", async () => {
    const { width, height, env, data } = work;
    const entries = Object.fromEntries(fields.map((box) => [box.name, calibrationField(box)]));
    const previous = profiles.get(profileId);
    const standard = Object.values(entries).filter((entry) => env.page_type === "custom" || isStandard(entry.field));
    const verified = standard.some((entry) => entry.verified && !isTeammate(entry.field)) && !crossCheck.problems.length;
    const metadata = { ...data.calibration_metadata };
    if (metadata.derived_fields) {
      metadata.derived_fields = fields.filter((box) => {
        const reading = readings.get(readingKey(box));
        return box.saved?.derived && box.saved.verified && entries[box.name].verified
          && (reading?.status !== "ok" || reading.derived);
      }).map(({ name }) => name);
    }
    const heirloom = fields.find(({ name }) => name === "pack_heirloom_label");
    const heirloomPage = heirloom ? readings.get(readingKey(heirloom))?.page : null;
    if (entries.pack_heirloom_label?.verified && heirloomPage && ["batch", "single"].includes(heirloomPage)) {
      metadata.heirloom_labels = { ...metadata.heirloom_labels,
        [heirloomPage]: entries.pack_heirloom_label.normalized_roi };
    }
    const profile = {
      profile_id: profileId ?? `manual-${env.page_type}-${width}x${height}-${crypto.randomUUID().slice(0, 8)}`,
      schema_version: 1, page_type: env.page_type, language: onPackPage() ? "auto" : env.language,
      source: calibrationSource(standard),
      resolution: [width, height], content_rect: data.content_rect, game_aspect: data.game_aspect,
      fields: entries, verified, official_fingerprint: data.official_fingerprint ?? "",
      layout_type: previous?.layout_type ?? "custom", metadata,
    };
    const saved = await post("save", { profile: JSON.stringify(profile) });
    profileId = saved.profile.profile_id;
    profiles.set(profileId, saved.profile);
    notify(`已保存${verified ? "" : "草稿"} · 备份 ${saved.backups_count} 份`, "good");
  });
}

function deleteProfile() {
  const profile = profiles.get(profileId);
  if (!profile) return;
  confirmAction("删除配置", `删除 ${profile.profile_id}，Evo 会保留备份。`, "删除配置", () => {
    run("正在删除配置…", async () => {
      const data = await post("reset", { page_type: profile.page_type, profile_id: profile.profile_id });
      profiles.delete(profile.profile_id);
      profileId = null;
      const { width, height, env } = work;
      const defaults = canUse(env) && picture ? await loadDefaults(width, height, env, profile) : { official_boxes: {} };
      openWorkspace(width, height, env, defaults, defaults.editor_profile, picture);
      notify(data.deleted ? "已删除配置" : "配置已不存在", "good");
    });
  });
}

function resetProfiles() {
  if (!canEdit()) return;
  const { width, height, env } = work;
  confirmAction("恢复默认", "移除同页面、语言和截图尺寸的本地配置并保留备份。当前编辑也会清除。", "恢复默认", () => {
    run("正在恢复默认…", async () => {
      const resolution = JSON.stringify([width, height]);
      const frame = { resolution: [width, height], content_rect: work.data.content_rect };
      const { deleted } = await post("reset", {
        page_type: env.page_type, ...(onPackPage() ? {} : { language: env.language }), resolution,
      });
      profileId = null;
      const data = await loadDefaults(width, height, env, frame);
      openWorkspace(width, height, env, data, null, picture);
      notify(deleted ? `已恢复默认 · 移除 ${deleted} 份配置` : "已恢复默认", "good");
    });
  });
}

function exportProfile() {
  if (!profiles.has(profileId)) return;
  const url = new URL(boot.urls.export.replace("__profile__", encodeURIComponent(profileId)), location.href);
  url.searchParams.set("t", boot.token);
  const link = document.createElement("a");
  link.href = url.href;
  link.download = `${profileId}.json`;
  link.click();
}

function annotatedPng() {
  const width = image.naturalWidth;
  const height = image.naturalHeight;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d", { alpha: false });
  if (!context) throw new Error("无法创建标注画布");
  context.drawImage(image, 0, 0);

  const fontSize = Math.max(12, Math.round(Math.min(width, height) / 50));
  const line = Math.max(1, Math.round(fontSize / 7));
  for (const { rect } of fields) {
    context.strokeStyle = "#101318";
    context.lineWidth = line * 2.5;
    context.strokeRect(...rect);
    context.strokeStyle = "#ffdf4d";
    context.lineWidth = line;
    context.strokeRect(...rect);
  }

  const padding = Math.max(2, Math.round(fontSize / 4));
  const labelHeight = Math.min(height, fontSize + 2 * padding);
  context.font = `600 ${fontSize}px "Microsoft YaHei", "Segoe UI", sans-serif`;
  context.textBaseline = "middle";
  for (const box of fields) {
    const [x, y] = box.rect;
    const reading = displayReading(readings.get(readingKey(box)));
    const text = `${labelFor(box.name)}: ${reading}`;
    const labelWidth = Math.min(width, Math.ceil(context.measureText(text).width) + 2 * padding);
    const left = Math.max(0, Math.min(x, width - labelWidth));
    const above = y - line - labelHeight;
    const top = above >= 0 ? above : Math.min(y + line, height - labelHeight);
    context.fillStyle = "rgba(16, 19, 24, 0.85)";
    context.fillRect(left, top, labelWidth, labelHeight);
    context.fillStyle = "#fff";
    context.fillText(text, left + padding, top + labelHeight / 2, labelWidth - 2 * padding);
  }
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("无法生成 PNG 标注图"));
    }, "image/png");
  });
}

function saveAnnotated() {
  if (!work || !picture || !image.complete || !image.naturalWidth) return;
  run("正在保存标注图…", async () => {
    const file = await annotatedPng();
    const { filename, relative_path: path, download_url: downloadUrl } = await post("saveAnnotated", {
      file, page_type: work.env.page_type,
    });
    notify(`已保存到数据文件夹 · ${path}`, "good");
    const url = new URL(downloadUrl, location.href);
    if (url.origin === location.origin) {
      const link = document.createElement("a");
      link.href = url.href;
      link.download = filename;
      link.click();
    }
  });
}

const onClick = (id, action) => ui(id).addEventListener("click", action);
onClick("upload", () => ui("image-file").click());
onClick("import", () => ui("profile-file").click());
onClick("defaults", restoreOfficial);
onClick("auto", autoCalibrate);
onClick("recalibrate-field", recalibrateField);
onClick("test-field", () => testBoxes(false));
onClick("test-all", () => testBoxes(true));
onClick("undo", () => restoreStep("undo"));
onClick("redo", () => restoreStep("redo"));
onClick("save-annotated", saveAnnotated);
onClick("save", saveProfile);
onClick("reset", resetProfiles);
onClick("delete-profile", deleteProfile);
onClick("export", exportProfile);
onClick("add", addCenteredBox);
onClick("delete-box", removeBox);
onClick("zoom-in", () => zoomTo(view.scale * 1.25));
onClick("zoom-out", () => zoomTo(view.scale / 1.25));
onClick("fit", fitView);
onClick("actual-size", () => zoomTo(1));
for (const name of ["draw", "pan"]) {
  onClick(name, () => {
    mode = mode === name ? "select" : name;
    renderControls();
  });
}

ui("image-file").addEventListener("change", ({ target }) => readFile(target, uploadPicture));
ui("profile-file").addEventListener("change", ({ target }) => readFile(target, (file) => {
  run("正在导入校准配置…", async () => {
    const { profile } = await post("import", { file });
    profiles.set(profile.profile_id, profile);
    await activateProfile(profile);
  });
}));
ui("match").addEventListener("change", ({ target }) => {
  if (target.value) loadPicture("match", { match_id: target.value });
  target.value = "";
});
ui("profiles").addEventListener("change", ({ target }) => {
  const profile = profiles.get(target.value);
  if (profile) run("正在打开校准配置…", () => activateProfile(profile));
  else target.value = profileId || "";
});
for (const name of ["page-type", "language", "aspect"]) {
  ui(name).addEventListener("change", () => {
    const env = environment();
    if (!work || !canUse(env)) { renderControls(); return; }
    run("正在载入识别框…", async () => {
      const { width, height } = work;
      if (!picture) {
        work = null;
        stage.hidden = true;
        ui("empty").hidden = false;
        ui("size").textContent = ui("cursor").textContent = "";
        ui("scale").textContent = placeholder;
        fields = [];
        selected = profileId = null;
        notify("");
        return;
      }
      const frame = { resolution: [width, height], content_rect: work.data.content_rect };
      const data = await loadDefaults(width, height, env, frame);
      openWorkspace(width, height, env, data, data.editor_profile, picture);
      notify(data.editor_profile ? `已载入配置 ${profileId}` : "已切换截图环境", "good");
    });
  });
}

ui("binding").addEventListener("change", ({ target }) => {
  const box = currentBox();
  if (!canEdit() || !box) return;
  const value = target.value;
  if (value === box.name || (value === "custom" && !isStandard(box.name))) return;
  if (fields.some(({ name }) => name === value && value !== "custom")) {
    target.value = isStandard(box.name) ? box.name : "custom";
    notify("该字段已绑定到另一个识别框", "warn");
    return;
  }
  const name = value === "custom" ? nextCustom() : value;
  fields[fields.indexOf(box)] = editCalibrationBox(box, box.rect, name);
  selected = name;
  commit();
  render();
});

ui("confirmed").addEventListener("change", ({ target }) => {
  const box = currentBox();
  if (!canEdit() || !isStandard(box?.name) || work.env.page_type === "custom") return;
  fields[fields.indexOf(box)] = calibrationConfirmation(box, target.checked);
  commit();
  render();
});

coords.forEach((input, index) => {
  input.addEventListener("input", () => {
    if (!canEdit() || !currentBox() || !Number.isFinite(input.valueAsNumber)) return;
    numberEdit ??= { original: currentBox() };
    const { original } = numberEdit;
    const { width, height } = work;
    const rect = original.rect.slice();
    rect[index] = Math.max(index < 2 ? 0 : 4, Math.min(Number(input.max), Math.round(input.valueAsNumber)));
    const box = editBox(original, clampRect(rect, width, height, index < 2 ? 1 : 4));
    renderCoordinates(box, index);
    renderConfirmation(box);
    renderReading(box);
    renderBoxes();
  });
  input.addEventListener("change", () => {
    finishCoordinates();
    if (currentBox()) renderCoordinates(currentBox());
  });
  input.addEventListener("blur", finishCoordinates);
});

dialog.addEventListener("close", () => {
  const action = pendingConfirmation;
  pendingConfirmation = null;
  if (dialog.returnValue === "confirm") action?.();
});

viewport.addEventListener("pointerdown", beginGesture);
viewport.addEventListener("pointermove", moveGesture);
viewport.addEventListener("pointerup", endGesture);
viewport.addEventListener("pointercancel", (event) => endGesture(event, true));
viewport.addEventListener("lostpointercapture", (event) => endGesture(event, true));
viewport.addEventListener("pointerleave", () => { ui("cursor").textContent = ""; });
viewport.addEventListener("auxclick", (event) => { if (event.button === 1) event.preventDefault(); });
viewport.addEventListener("wheel", (event) => {
  if (!work) return;
  event.preventDefault();
  const bounds = viewport.getBoundingClientRect();
  zoomTo(view.scale * (event.deltaY < 0 ? 1.13 : 1 / 1.13),
    event.clientX - bounds.left - viewport.clientLeft, event.clientY - bounds.top - viewport.clientTop);
}, { passive: false });
viewport.addEventListener("dragover", (event) => {
  if (!event.dataTransfer.types.includes("Files")) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = busy ? "none" : "copy";
  if (!busy) viewport.classList.add("is-drop");
});
viewport.addEventListener("dragleave", (event) => {
  if (!viewport.contains(event.relatedTarget)) viewport.classList.remove("is-drop");
});
viewport.addEventListener("drop", (event) => {
  event.preventDefault();
  viewport.classList.remove("is-drop");
  const [file] = event.dataTransfer.files;
  if (file && !busy) uploadPicture(file);
});

document.addEventListener("paste", (event) => {
  if (event.defaultPrevented || busy || dialog.open || gesture ||
      event.target?.closest?.("input,select,textarea,[contenteditable]")) return;
  for (const item of event.clipboardData?.items ?? []) {
    if (!item.type.startsWith("image/")) continue;
    const file = item.getAsFile();
    if (!file) continue;
    event.preventDefault();
    uploadPicture(file);
    break;
  }
});

document.addEventListener("keydown", (event) => {
  if (dialog.open || event.defaultPrevented || event.target.closest("input,select,textarea,[contenteditable]")) return;
  const key = event.key.toLowerCase();
  if (key === "delete" && canEdit() && selected) {
    event.preventDefault();
    removeBox();
  } else if (event.ctrlKey && !event.altKey && (key === "z" || key === "y") && canEdit()) {
    event.preventDefault();
    restoreStep(key === "y" || event.shiftKey ? "redo" : "undo");
  } else if (event.code === "Space" && work && !event.target.closest("button,a")) {
    event.preventDefault();
    space = true;
    renderControls();
  }
});

function releaseSpace() {
  if (!space) return;
  space = false;
  renderControls();
}

document.addEventListener("keyup", (event) => { if (event.code === "Space") releaseSpace(); });
window.addEventListener("blur", releaseSpace);
viewport.addEventListener("keydown", (event) => {
  if (!work || gesture) return;
  const offsets = { ArrowLeft: [32, 0], ArrowRight: [-32, 0], ArrowUp: [0, 32], ArrowDown: [0, -32] };
  const offset = offsets[event.key];
  if (!offset) return;
  event.preventDefault();
  view.x += offset[0];
  view.y += offset[1];
  view.fit = false;
  paintView();
});

image.addEventListener("load", renderControls);
image.addEventListener("error", () => {
  if (!picture) return;
  picture = null;
  image.hidden = true;
  notify("无法显示暂存截图，请重新载入", "bad");
  render();
});
new ResizeObserver(() => { if (view.fit && !gesture) fitView(); }).observe(viewport);
render();
