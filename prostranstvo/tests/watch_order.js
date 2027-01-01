// Проверки порядка ответов для watch_display.js. Все ответы синтетические.
"use strict";
const assert = require("node:assert/strict");
const {performance} = require("node:perf_hooks");

function* orders(items) {
  if (!items.length) yield [];
  for (const i of items) {
    for (const rest of orders(items.filter(j => i !== j))) yield [i, ...rest];
  }
}

module.exports = async function checkOrder({context, get, run, session, show}) {
  const active = run("() => exchangeJob?.id");
  const message = get("exchangeStatus");
  const click = name => get("btnExchange" + name).onclick();
  const open = id => {
    get("exchangeId").value = id;
    return click("Open");
  };
  const saved = new Map();
  context.localStorage = {setItem: (key, value) => saved.set(key, value), removeItem: key => saved.delete(key)};
  const remembered = () => saved.get("prostranstvo_exchange");
  const firstRow = () => get("exchangeResults").children[0]?.children;
  const text = {CHECKED: "файл совпал", CHANGED: "Сервер отказал", UNKNOWN: "нет данных", APPROVED: "выдача одобрена"};
  context.downloadFile = run("async () => {}");
  async function send(actions) {
    const jobs = [];
    for (const action of actions) {
      if (action === "*") {
        // После старта кнопку обновления блокируют. Используем обработчик скачивания.
        jobs.push(firstRow()[1].onclick({preventDefault() {}}));
        await Promise.resolve(); // скрипт закончил downloadFile и запросил состояние
      } else {
        jobs.push(action === "+" ? click("New") : open(action));
      }
    }
    return jobs;
  }

  function reset(stage) {
    message.textContent = "";
    show(session(stage));
    run("exchangeStarted = 'A'; rememberExchange('A')");
  }

  function matches(id, stage, error) {
    const row = firstRow();
    return active() === id && remembered() === id && message.textContent === error
      && row?.[1].href === "/api/exchange/file?id=" + id + "&request=3"
      && row[2].textContent.includes(text[stage]);
  }

  // Звёздочка означает обновление A, буква — явное открытие папки.
  async function series(patterns) {
    const totals = {cases: 0, wrong: 0, final: 0};
    for (const pattern of patterns) {
      const actions = [...pattern];
      const last = actions.length - 1;
      const target = actions[last] === "*" ? "A" : actions[last];
      for (const order of orders(actions.map((_, i) => i))) {
        for (let mask = 0; mask < 2 ** actions.length; mask++) {
          for (const initial of ["CHECKED", "CHANGED"]) {
            const final = initial === "CHECKED" ? "CHANGED" : "CHECKED";
            reset(initial);
            const pending = [];
            context.api = url => new Promise((resolve, reject) => {
              const action = actions[pending.length];
              const id = action === "*" ? "A" : action;
              assert.equal(url, "/api/exchange?id=" + id);
              pending.push({resolve, reject, id});
            });
            const jobs = await send(actions);
            assert.equal(pending.length, jobs.length);
            let id = "A", stage = initial, error = "", wrong = false, ok;
            for (const i of order) {
              const failed = mask & (1 << i);
              const reply = pending[i];
              if (failed) reply.reject(new Error("lost " + i));
              else reply.resolve(session(i === last ? final : initial, true, reply.id));
              await jobs[i];
              if (i === last) {
                if (failed) {
                  error = "lost " + i;
                  if (target === "A") stage = "UNKNOWN";
                } else {
                  id = target;
                  stage = final;
                }
              }
              ok = matches(id, stage, error);
              wrong ||= !ok;
            }
            totals.cases++;
            totals.wrong += Number(wrong);
            totals.final += Number(!ok);
          }
        }
      }
    }
    return totals;
  }

  const triples = Array.from({length: 8}, (_, mask) =>
    [0, 1, 2].map(n => mask & (1 << n) ? "A" : "*").join(""));
  async function sample() {
    const results = {
      single: await series(["*", "A", "B"]),
      refresh: await series(["***"]),
      same: await series(triples.slice(1)),
      switch: await series(["BCD"]),
    };
    if (!process.argv.includes("--initial")) results.return = await series(["*B*A"]);
    return results;
  }
  async function edges() {
    // Здесь проверяем последствия переключения по одной команде.
    const errors = [];
    function delayed() {
      const pending = [];
      context.api = url => new Promise((resolve, reject) => pending.push({url, resolve, reject}));
      return pending;
    }
    for (const fail of [false, true]) {
      for (const action of ["Open", "New"]) {
        reset("CHECKED");
        const pending = delayed();
        const old = action === "Open" ? open("B") : click("New");
        click("Detach");
        if (fail) pending[0].reject(new Error("lost"));
        else pending[0].resolve(session("CHECKED", true, "B"));
        await old;
        if (active() || firstRow() || remembered() || get("exchangeId").value || message.textContent) {
          errors.push("detach/" + action + "/" + fail);
        }
      }

      // Ответ на уже отправленное подтверждение A не должен менять B.
      reset("CHECKED");
      show(session("REQUESTED", false));
      const pending = delayed();
      context.confirm = () => true;
      const approval = firstRow()[1].onclick();
      assert.equal(pending[0].url, "/api/exchange/approve");
      const next = open("B");
      pending[1].resolve(session("CHANGED", true, "B"));
      await next;
      let extra = 0;
      context.api = async () => { extra++; return session("CHECKED", true, "B"); };
      if (fail) pending[0].reject(new Error("lost"));
      else pending[0].resolve({});
      await approval;
      if (extra || !matches("B", "CHANGED", "")) errors.push("approval/" + fail);
    }
    for (const reverse of [false, true]) {
      for (const [first, second] of [["B", "*"], ["B", "+"], ["+", "B"]]) {
        reset("CHECKED");
        const pending = delayed();
        const jobs = await send([first, second]);
        for (const i of reverse ? [1, 0] : [0, 1]) {
          const id = {"+": "C", "*": "A", B: "B"}[[first, second][i]];
          pending[i].resolve(id === "C" ? {id, inputs: [], requests: [], started: false} : session("CHANGED", true, id));
          await jobs[i];
        }
        const ok = second === "+" ? active() === "C" && get("exchangeId").value === "C"
          && !get("exchangeResults").children.length : matches("B", "CHANGED", "");
        if (!ok) errors.push(first + second + "/" + reverse);
      }
    }
    // Отмена, разрешённая операция и устаревшая кнопка при одинаковых номерах заявок.
    for (const mode of ["cancel", "allow", "old"]) {
      reset("CHECKED");
      show(session("REQUESTED", false));
      const button = firstRow()[1];
      if (mode === "old") show(session("REQUESTED", false, "B"));
      const calls = [];
      context.confirm = () => mode !== "cancel";
      context.api = async (url, body) => {
        calls.push([url, body?.id, body?.request]);
        return session("APPROVED");
      };
      await button.onclick();
      if (mode === "allow") {
        assert.deepEqual(calls, [["/api/exchange/approve", "A", 3], ["/api/exchange?id=A", undefined, undefined]]);
        assert.ok(matches("A", "APPROVED", ""));
      } else if (calls.length) errors.push(mode);
    }
    return errors;
  }

  const results = await sample();
  const failures = await edges();
  if (process.argv.includes("--measure")) {
    const times = [];
    for (let i = 0; i < 7; i++) {
      const start = performance.now();
      const repeat = await sample();
      times.push(performance.now() - start);
      assert.deepEqual(repeat, results);
    }
    console.log({results, failures, medianMs: times.sort((a, b) => a - b)[3], peakKiB: process.resourceUsage().maxRSS});
  } else {
    assert.deepEqual(failures, []);
    for (const [name, result] of Object.entries(results)) {
      assert.equal(result.wrong, 0, name + " " + JSON.stringify(result));
    }
  }
};
