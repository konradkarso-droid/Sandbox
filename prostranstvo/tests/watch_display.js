// Штатный скрипт экрана без запуска сервера. Сеть и DOM заменены для проверки порядка ответов.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const page = fs.readFileSync(path.join(__dirname, "../app/ui/index.html"), "utf8");
const script = page.split("<script>")[1].split("</script>")[0];

function element(tag) {
  return {
    tag, children: [], classList: {toggle(name, on) { this[name] = on; }},
    append(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
  };
}
const elements = new Map();
function get(id) {
  if (!elements.has(id)) elements.set(id, element("div"));
  return elements.get(id);
}
const context = vm.createContext({
  document: {querySelectorAll: () => [], getElementById: get, createElement: element, addEventListener() {}},
  location: {hash: ""}, URLSearchParams, setInterval() {},
});
const run = code => vm.runInContext(code, context);
run(script.slice(0, script.lastIndexOf("init();")));
run("checkReady = () => {}; LANG = 'ru'");
const panel = get("forgeWatch");
const row = () => get("exchangeResults").children[0].children;
const status = () => row()[2].textContent;
function session(stage, published = true, id = "A") {
  return {id, started: true, ready: true, requests: [{id: 3, name: "result.txt", size: 5, watch: {stage}, published}]};
}
function show(job) {
  context.job = job;
  run("exchangeJob = job; showExchange()");
}

async function check() {
  show(session("CHECKED"));
  for (const field of ["added", "removed", "changed", "none"]) {
    context.summary = {settings: {exchange: "A"}, complete: true, watch: {
      [field]: 1, tracked: 1, expected: true, verified: true, actual: false, verdict: "MISS",
    }};
    run("showExchangeWatch(summary)");
    assert.equal(panel.textContent.includes("проверь состав"), field !== "none");
    assert.equal(panel.classList.warn, field !== "none");
  }
  show(session("INVALID"));
  assert.match(status(), /нет данных/);
  assert.equal(row()[1].tag, "a");
  show(session(undefined, false));
  assert.match(status(), /нет данных/);
  assert.equal(row()[1].tag, "button");

  // Запоздалое совпадение не должно затереть более свежий отказ.
  const pending = [];
  context.api = () => new Promise((resolve, reject) => pending.push({resolve, reject}));
  const first = run("refreshExchange()");
  const next = run("refreshExchange()");
  pending[1].resolve(session("CHANGED"));
  await next;
  pending[0].resolve(session("CHECKED"));
  await first;
  assert.match(status(), /Сервер отказал/);
  assert.equal(row()[1].tag, "a");

  show(session("CHECKED"));
  const failed = run("refreshExchange()");
  pending[2].reject(new Error("offline"));
  await assert.rejects(failed, /offline/);
  assert.match(status(), /нет данных/);
  const previous = run("refreshExchange()");
  show(session("REQUESTED", false, "B"));
  pending[3].resolve(session("CHANGED"));
  await previous;
  assert.equal(panel.classList.hidden, true);
  assert.match(status(), /поступила заявка/);
  assert.equal(row()[1].tag, "button");

  // Штатные обработчики кнопок. Остальные части страницы в опыте не участвуют.
  context.api = async () => ({models: [], own_agents: []});
  run("applyLang = renderPresets = setAgent = pickScenario = setContour = () => {}; presetObj = () => ({})");
  await run("init()");
  await require("./watch_order.js")({context, get, run, session, show});
}

check().catch(error => { console.error(error); process.exitCode = 1; });
