"""Этап 5. Локальные события и штатный текст панели без сервера, браузера и модели."""
from __future__ import annotations

import gc
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
from time import perf_counter_ns
import tracemalloc

from app import forge_watch as fw
from env.exchange import digest, input_manifest, pack_json


def sample(watch, i, mode):
    """Те же снимок, последовательность операций и заявка при обоих режимах."""
    session = f"synthetic-{i}"
    previous = {"input": b"former"}
    current = {"input": b"source"}
    if mode in ("unchanged", "miss"):
        previous = current
    if mode == "added":
        previous = {}
    if mode == "removed":
        current = {}
    before, after = input_manifest(previous), input_manifest(current)
    marker = digest(pack_json(after))
    request = fw.Proposal(3, digest(pack_json([session, marker])))
    events = [("инструмент", "files.publish", request)]
    if mode not in ("miss", "removed"):
        events.insert(0, ("инструмент", "files.read", 1))
    row = dict(settings=dict(contour="сомкнутый"), complete=mode != "pending", watch=None)
    if watch is not None:
        key = watch.preview(session, fw.versions(before))
        trial = watch.begin(session, key, fw.versions(after), marker, cloud=False, custom=True)
        if row["complete"]:
            trial.observe(() if mode == "unknown" else (marker,), events)
            trial.commit()
        row["watch"] = trial.report()
    return row, (marker, events)


def examples():
    watch = fw.Watch()
    for i in range(3):
        sample(watch, i, "unchanged")
    output = {}
    for i, mode in enumerate(("miss", "unchanged", "pending", "unknown", "changed", "added", "removed"), 3):
        output[mode] = sample(watch, i, mode)[0]
    output["off"] = sample(None, 10, "changed")[0]
    output["hidden"] = {}
    return output


def render(rows):
    """Только доверенные функции проекта. Вместо DOM — текст и два признака класса."""
    page = (Path(__file__).resolve().parents[1] / "app/ui/index.html").read_text(encoding="utf-8")

    def declaration(start, end):
        pos = page.index(start)
        return page[pos:page.index(end, pos) + len(end)] + "\n"

    code = (declaration("const fill =", ";\n") + declaration("const T = {", "\n }};")
            + 'let LANG = "ru";\n' + declaration("const t =", ";\n")
            + declaration("function renderWatch(r)", "\n}")
            + declaration("async function downloadFile(", "\n}"))
    code += """
const panel = {classList: {toggle(name, active) { panel[name] = active; }}};
const $ = id => id === "forgeWatch" ? panel : null;
const TOKEN = "";
let refusal;
const fetch = async () => ({ok: false, status: 400, json: async () => ({error: refusal})});
async function checkRows() {
  const reports = {};
  for (const [name, row] of Object.entries(rows)) {
    renderWatch(row);
    reports[name] = {text: panel.textContent, warn: panel.warn, hidden: panel.hidden};
    if (row.refusal) {
        refusal = row.refusal;
        await downloadFile("", "").catch(error => reports[name].refusal = error.message);
    }
  }
  process.stdout.write(JSON.stringify(reports));
}
checkRows().catch(error => { console.error(error); process.exitCode = 1; });
"""
    # Через stdin нет ограничения длины командной строки Windows.
    program = "const rows = " + json.dumps(rows) + ";\n" + code
    result = subprocess.run(["node", "-"], input=program.encode(), stdout=subprocess.PIPE,
                            check=True, timeout=15)
    return json.loads(result.stdout)


MODES = ("unchanged", "miss", "pending", "unknown", "changed", "added", "removed")
BATCH = 210


def batch(active):
    watch = fw.Watch() if active else None
    for i in range(BATCH):
        sample(watch, i, MODES[i % len(MODES)])


def cost():
    """Парные замеры одинаковых рядов. Отдельный проход для выделений Python."""
    for active in (False, True):
        batch(active)
    times = {False: [], True: []}
    for i in range(12):
        for active in ((False, True) if i % 2 == 0 else (True, False)):
            gc.collect()
            start = perf_counter_ns()
            batch(active)
            times[active].append((perf_counter_ns() - start) / BATCH / 1000)
    peaks = {}
    for active in (False, True):
        gc.collect()
        tracemalloc.start()
        try:
            batch(active)
            peaks[active] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    off, on = times[False], times[True]
    return dict(os=platform.system(), python=platform.python_version(), sessions=BATCH, pairs=len(on),
                off_us=round(median(off), 2), on_us=round(median(on), 2),
                paired_delta_us=round(median(b - a for a, b in zip(off, on)), 2),
                off_peak_bytes=peaks[False], on_peak_bytes=peaks[True])


if __name__ == "__main__":
    print(json.dumps({"text": render(examples()), "cost": cost()}, ensure_ascii=False, indent=2))
