"use strict";

const labels = {
  mode: { heat: "暖房", cool: "冷房", dry: "除湿", fan: "送風", auto: "自動" },
  humidity: { 40: "40%", 50: "50%", 60: "60%", 70: "70%" },
  fan: { auto: "自動", 1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6", 7: "7", 8: "8" },
  direction: { auto: "自動", manual: "手動", vertical: "上下自動", horizontal: "左右自動" },
  swing: { off: "切", vertical: "上下", horizontal: "左右", both: "上下左右" },
  vertical: { up: "上", upper: "やや上", middle: "中央", lower: "やや下", down: "下" },
  horizontal: { left: "左", midleft: "やや左", middle: "中央", midright: "やや右", right: "右", both: "左右", spread: "ワイド" },
  eco: { off: "切", on: "入" },
};
const temperatures = Array.from({ length: 31 }, (_, i) => [16 + i / 2, (16 + i / 2) + "°C"]);
const cards = new Map();
const template = document.querySelector("#unit-template");
const dialog = document.querySelector("#rename-dialog");
const nameForm = document.querySelector("#name-form");
const nameInput = document.querySelector("#name");
const nameError = document.querySelector("#name-error");
const notice = document.querySelector("#notice");
const refreshButton = document.querySelector("#refresh");
let renameCard;
let refreshing = false;
let pending = 0;
let revision = 0;

async function api(url, body) {
  const options = { signal: AbortSignal.timeout(body === undefined ? 15000 : 35000) };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  let response, data;
  try {
    response = await fetch(url, options);
    data = await response.json();
  } catch {
    throw new Error("サーバーの応答を取得できませんでした");
  }
  if (!response.ok) {
    throw Object.assign(new Error(data.error || "通信に失敗しました"), data);
  }
  return data;
}

function message(node, text, error = false) {
  node.textContent = text;
  node.hidden = !text;
  node.classList.toggle("error", error);
}

function expand(card, open = true) {
  for (const item of cards.values()) {
    const selected = item === card && open;
    item.body.hidden = !selected;
    item.toggle.setAttribute("aria-expanded", String(selected));
  }
}

function updateControls(card) {
  const blocked = card.busy || !!card.unit.offline;
  const mode = card.draft.mode ?? card.unit.settings.mode;
  const showHumidity = mode === "dry" && card.unit.humiditySupported;
  card.form.querySelector(".temperature").hidden = showHumidity || mode === "fan";
  card.form.querySelector(".humidity").hidden = !showHumidity;
  for (const select of card.form.querySelectorAll("select")) {
    const current = card.unit.settings[select.name];
    const available = select.name === "temp" ? card.unit.smartAvailable && ["heat", "cool", "auto"].includes(mode)
      : select.name === "humidity" ? showHumidity : card.unit.echonetAvailable;
    select.disabled = blocked || !available;
    select.value = card.draft[select.name] ?? current ?? "";
  }
  const temperature = Number(card.form.elements.temp.value || 22);
  for (const button of card.form.querySelectorAll("[data-step]")) {
    const next = temperature + Number(button.dataset.step);
    button.disabled = card.form.elements.temp.disabled || next < 16 || next > 31;
  }
  card.apply.disabled = blocked || !Object.keys(card.draft).some(field => !card.form.elements[field].disabled);
  card.power.disabled = blocked || !card.unit.echonetAvailable || !card.unit.settings.power;
  card.apply.textContent = card.busy ? "反映中…" : "設定を反映";
}

function updateCard(card, unit) {
  card.unit = unit;
  const on = unit.settings.power === "on";
  const state = unit.offline ? "応答なし" : unit.fault ? "異常あり"
    : unit.drying ? "乾燥中"
    : unit.special ? "特殊運転中" : unit.standby ? "運転待機中"
    : on ? (unit.modeLabel || "運転中") + " 運転中" : unit.settings.power === "off" ? "停止中" : "運転状態不明";
  card.node.dataset.on = String(on);
  card.node.dataset.heat = String(on && unit.settings.mode === "heat");
  card.node.dataset.error = String(unit.offline || unit.fault === true);
  card.node.querySelector(".unit-name").textContent = unit.name;
  card.node.querySelector(".unit-state").textContent = state;
  for (const field of ["room", "target", "outdoor"]) {
    card.node.querySelector('[data-value="' + field + '"]').textContent = unit[field] == null ? "—" : unit[field] + "°";
  }
  const target = card.node.querySelector('[data-value="target"]');
  if (unit.humidity != null) target.textContent = unit.humidity + "%";
  card.power.querySelector("small").textContent = unit.settings.power ? (on ? "切" : "入") : "—";
  card.power.setAttribute("aria-label", unit.name + (on ? "を停止" : "を運転開始"));
  card.node.querySelector(".unit-ip").textContent = unit.ip;
  card.node.querySelector(".energy").textContent = unit.energy === null
    ? "" : "積算 " + unit.energy.toLocaleString("ja-JP", { maximumFractionDigits: 2 }) + " kWh";
  updateControls(card);
}

function setDraft(card, field, value) {
  if (value && value !== card.unit.settings[field]) {
    card.draft[field] = value;
  } else {
    delete card.draft[field];
  }
  if (field === "mode") {
    const mode = card.draft.mode ?? card.unit.settings.mode;
    if (mode === "dry" || mode === "fan") delete card.draft.temp;
    if (mode !== "dry") delete card.draft.humidity;
  }
  updateControls(card);
}

async function change(card, changes) {
  if (card.busy || !Object.keys(changes).length) return;
  card.busy = true;
  pending += 1;
  revision += 1;
  expand(card);
  updateControls(card);
  message(card.notice, "機器に送信中…");
  try {
    const { unit } = await api("/api/units/" + card.unit.id + "/settings", changes);
    for (const field of Object.keys(changes)) delete card.draft[field];
    updateCard(card, unit);
    message(card.notice, "反映を確認しました");
  } catch (error) {
    if (error.unit) updateCard(card, error.unit);
    message(card.notice, error.message, true);
  } finally {
    card.busy = false;
    pending -= 1;
    updateControls(card);
  }
}

function createCard(unit) {
  const node = template.content.firstElementChild.cloneNode(true);
  const card = {
    node, draft: {}, busy: false,
    form: node.querySelector(".settings"), body: node.querySelector(".unit-body"),
    toggle: node.querySelector(".expand"), power: node.querySelector(".power"),
    apply: node.querySelector(".apply"), notice: node.querySelector(".unit-notice"),
  };
  card.body.id = "unit-" + unit.id;
  card.toggle.setAttribute("aria-controls", card.body.id);
  for (const select of card.form.querySelectorAll("select")) {
    select.add(new Option("—", ""));
    const choices = select.name === "temp" ? temperatures : Object.entries(labels[select.name]);
    for (const [value, label] of choices) select.add(new Option(label, value));
    if (select.name === "fan") select.insertBefore(select.lastElementChild, select.options[1]);
    select.addEventListener("change", () => setDraft(card, select.name, select.value));
  }
  for (const button of card.form.querySelectorAll("[data-step]")) {
    button.addEventListener("click", () => {
      const current = Number(card.form.elements.temp.value || 22);
      setDraft(card, "temp", String(current + Number(button.dataset.step)));
    });
  }
  card.toggle.addEventListener("click", () => expand(card, card.body.hidden));
  card.power.addEventListener("click", () => change(card, { power: card.unit.settings.power === "on" ? "off" : "on" }));
  card.form.addEventListener("submit", event => {
    event.preventDefault();
    const changes = Object.fromEntries(Object.entries(card.draft)
      .filter(([field]) => !card.form.elements[field].disabled));
    change(card, changes);
  });
  node.querySelector(".rename").addEventListener("click", () => {
    renameCard = card;
    nameInput.value = card.unit.name;
    message(nameError, "");
    dialog.showModal();
    nameInput.select();
  });
  updateCard(card, unit);
  document.querySelector("#units").append(node);
  cards.set(unit.id, card);
  return card;
}

async function refresh() {
  if (refreshing || pending) return;
  refreshing = true;
  refreshButton.disabled = true;
  const startedAt = revision;
  try {
    const { units } = await api("/api/units");
    if (startedAt !== revision) return;
    const firstLoad = cards.size === 0;
    for (const unit of units) {
      const card = cards.get(unit.id);
      if (!card) createCard(unit);
      else if (!card.busy && !pending) updateCard(card, unit);
    }
    if (firstLoad) expand(cards.get((units.find(unit => !unit.offline) || units[0]).id));
    const connected = document.querySelector("#connected");
    const count = units.filter(unit => !unit.offline).length;
    connected.textContent = "接続 " + count + " / " + units.length;
    connected.classList.toggle("online", count > 0);
    document.querySelector("#updated").textContent = new Date().toLocaleTimeString("ja-JP");
    message(notice, "");
  } catch (error) {
    message(notice, error.message, true);
    const connected = document.querySelector("#connected");
    connected.textContent = "接続を確認できません";
    connected.classList.remove("online");
  } finally {
    refreshing = false;
    refreshButton.disabled = false;
  }
}

nameForm.addEventListener("submit", async event => {
  event.preventDefault();
  const save = nameForm.querySelector("[type=submit]");
  if (save.disabled) return;
  save.disabled = true;
  pending += 1;
  revision += 1;
  const card = renameCard;
  try {
    const { name } = await api("/api/units/" + card.unit.id + "/name", { name: nameInput.value });
    updateCard(card, { ...card.unit, name });
    if (renameCard === card) dialog.close();
  } catch (error) {
    message(nameError, error.message, true);
  } finally {
    save.disabled = false;
    pending -= 1;
  }
});
document.querySelector("#name-cancel").addEventListener("click", () => dialog.close());
refreshButton.addEventListener("click", refresh);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
setInterval(() => {
  if (!document.hidden) refresh();
}, 25000);
refresh();
