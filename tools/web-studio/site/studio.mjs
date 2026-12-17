const $ = id => document.getElementById(id);
const source = $("source"), input = $("input"), example = $("example");
const drafts = new Map();
const stages = {
  check:"正在检查源码与 Web 能力…", load:"正在加载本地工具链…",
  compile:"正在生成 wasm32 目标文件…", link:"正在链接 AW1…", run:"正在隔离运行…"
};
let samples, current, worker, deadline, binary, generated;
const encoder = new TextEncoder();
function size(n) { return (n / 1024).toFixed(1) + " KiB"; }
function show(state, message, value = "", stats = "") {
  $("status").dataset.state = state;
  $("status").textContent = message;
  $("value").textContent = value;
  $("stats").textContent = stats;
}
function controls() {
  const busy = !!worker;
  for (const el of [example, $("check"), $("run"), $("save")]) el.disabled = busy;
  input.readOnly = source.readOnly = busy;
  $("stop").disabled = !busy;
  $("c").disabled = busy || !generated;
  $("wasm").disabled = busy || !binary;
  $("run").textContent = binary ? "▶　运行" : "▶　编译运行";
}
function finish(...args) {
  clearTimeout(deadline);
  worker?.terminate();
  worker = null;
  controls();
  show(...args);
}
function failure(message) {
  try {
    const {location:loc, message:detail, code} = JSON.parse(message);
    if (loc && detail) {
      if (loc.file === "/" + $("filename").textContent) {
        const lines = source.value.split("\n");
        const offset = lines.slice(0, loc.line - 1).join("\n").length +
          (loc.line > 1 ? 1 : 0) + loc.utf16_column;
        source.focus();
        source.setSelectionRange(offset, offset + Math.max(1, loc.end_utf16_column - loc.utf16_column));
      }
      finish("error", code + " · " + loc.file + " · 第 " + loc.line + " 行，第 " + loc.column + " 列", detail);
      return;
    }
  } catch {}
  finish("error", "未完成", String(message));
}
function cursor() {
  if (source.value.length > 65536) {
    $("cursor").textContent = "源码超过 64 KiB";
    return;
  }
  const lines = source.value.slice(0, source.selectionStart).split("\n");
  $("cursor").textContent = lines.length + " 行 " + (lines.at(-1).length + 1) +
    " 列　·　" + encoder.encode(source.value).length + " B";
}
function edited() {
  binary = generated = null;
  controls();
  cursor();
  show("ready", "等待运行", samples[current].hint);
}
function select() {
  if (current) drafts.set(current, {source:source.value, input:input.value});
  current = example.value;
  const sample = samples[current];
  const draft = drafts.get(current) || sample;
  source.value = draft.source;
  input.value = draft.input || "";
  $("filename").textContent = sample.script ? "main.ath" : "main.aeth";
  $("inputs").hidden = sample.mode === "main";
  $("input-label").textContent = sample.mode === "task" ? "量子任务 · JSON" : "五个观测值和迭代步数";
  $("kind").textContent = sample.mode === "task" ? "测量结果" :
    sample.mode === "floats" ? "斜率、截距、均方误差、步数" : "main 返回值";
  source.setSelectionRange(0, 0);
  source.scrollTop = source.scrollLeft = 0;
  edited();
}
function start(path, message, timeout, done, type) {
  const active = worker = new Worker(path, {type});
  controls();
  deadline = setTimeout(() => {
    if (worker === active) finish("timeout", "已超时，工作线程已终止");
  }, timeout);
  active.onerror = e => {
    e.preventDefault();
    if (worker === active) failure(e.message || "无法加载工作线程");
  };
  active.onmessage = ({data}) => {
    if (worker !== active) return;
    if (data.stage) return show(data.stage, stages[data.stage]);
    if (data.error) return failure(data.error);
    clearTimeout(deadline);
    active.terminate();
    worker = null;
    try { done(data); } catch (e) { failure(e.message); }
  };
  active.postMessage(message);
}
function execute(compilation) {
  const sample = samples[current];
  if (!binary.main && sample.mode === "main")
    throw new Error("当前示例要求 main()。可切换 Fit 或 Lab 编辑 WebRequest 程序。");
  const mode = binary.main ? "main" : sample.mode;
  if (mode !== "main" && (input.value.length > 65536 || encoder.encode(input.value).length > 65536))
    throw new Error("输入超过 64 KiB");
  show("run", stages.run);
  start("./run.mjs", {wasm:binary.wasm, text:input.value, mode}, 5000, data => {
    const stats = [compilation, "执行 " + data.elapsed.toFixed(2) + " ms",
      "模块 " + size(binary.wasm.length), "堆高水位 " + size(data.peak)].join("　·　");
    finish("ok", "已完成", data.value, stats);
  }, "module");
}
function build(checkOnly) {
  if (worker || !samples) return;
  try {
    if (binary && !checkOnly) return execute("复用已编译模块");
    if (source.value.length > 65536 || encoder.encode(source.value).length > 65536) throw new Error("源码超过 64 KiB");
    const t = performance.now();
    show("check", stages.check);
    start("./build.js", {source:source.value, script:samples[current].script, checkOnly}, 120000, result => {
      generated = result.c;
      const cost = Math.round(performance.now() - t) + " ms";
      if (checkOnly) return finish("checked", "检查通过", "已生成 " + size(generated.length) + " 的 C 源码。", cost);
      binary = {main:result.main, wasm:result.wasm};
      execute("加载与编译 " + cost);
    }, "classic");
  } catch (e) { failure(e.message); }
}
function save(name, content, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([content], {type}));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
$("check").onclick = () => build(true);
$("run").onclick = () => build(false);
$("stop").onclick = () => finish("cancelled", "已停止，工作线程已终止");
$("save").onclick = () => save($("filename").textContent, source.value, "text/plain");
$("c").onclick = () => save("program.c", generated, "text/plain");
$("wasm").onclick = () => save("program.wasm", binary.wasm, "application/wasm");
example.onchange = select;
source.oninput = edited;
input.oninput = () => show("ready", "输入已更新，等待运行");
source.onselect = source.onclick = source.onkeyup = cursor;
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
    e.preventDefault();
    build(false);
  }
});
try {
  const response = await fetch("./examples.json");
  if (!response.ok) throw new Error(response.status);
  samples = await response.json();
  source.disabled = false;
  select();
} catch {
  show("error", "无法加载示例。请通过 HTTP 或 HTTPS 打开完整目录。");
}
