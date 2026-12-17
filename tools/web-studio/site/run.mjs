// One invocation, one fresh Worker. There are no guest bindings for files,
// clocks, sockets, DOM, graphics or arbitrary JavaScript.
import {openModule, decode, MB, bytes} from "./core.mjs";

function encode(mode, text) {
  if (mode === "main") return null;
  if (bytes(text).length > 65536) throw new Error("输入超过 64 KiB");
  if (mode === "task") return text; // The AetherLang decoder must see duplicates and invalid JSON.
  const values = JSON.parse(text);
  if (!Array.isArray(values) || !values.every(Number.isFinite))
    throw new Error("请填写有限数值组成的 JSON 数组");
  return Float64Array.from(values);
}

function display(mode, data) {
  if (mode === "main") {
    if (data.length !== 4) throw new Error("无效的 main 返回值");
    return String(new DataView(data.buffer).getInt32(0, true));
  }
  if (mode === "floats") {
    if (data.length % 8) throw new Error("结果长度不是 f64 的整数倍");
    const values = new Float64Array(data.buffer);
    return Array.from(values.subarray(0, 64)).join("\n") + (values.length > 64 ? "\n…" : "");
  }
  // Keep rendering work bounded even if a user-supplied entry point forges
  // an otherwise valid header. decode() builds one row object per batch.
  if (data.byteLength < 64 || data.byteLength % 8) throw new Error("无效的量子结果");
  const header = new Float64Array(data.buffer, 0, 8);
  if (!Number.isInteger(header[3]) || header[3] < 1 || header[3] > 1024)
    throw new Error("单次可显示 1 至 1024 条轨迹");
  const result = decode(data);
  if (result.mode !== 0) {
    const counts = result.counts || result.probabilities;
    return JSON.stringify(counts.slice(0, 64)) + (counts.length > 64 ? " …" : "");
  }
  const summary = [
    "P(0)   " + result.p0, "P(1)   " + result.p1, "⟨Z⟩    " + result.z,
    "计数    " + result.counts.join(" / "), "范数    " + result.norm
  ];
  if (result.batch > 1) summary.push("显示第 1 条，共 " + result.batch + " 条");
  if (result.amplitudes) {
    const a = result.amplitudes;
    summary.push("", "振幅    实部 / 虚部");
    for (let i = 0; i < Math.min(16, a.length); i += 2) summary.push(i / 2 + "      " + a[i] + " / " + a[i+1]);
    if (a.length > 16) summary.push("…");
  }
  return summary.join("\n");
}

self.onmessage = async ({data:{wasm, mode, text}}) => {
  try {
    const input = encode(mode, text);
    const module = await WebAssembly.compile(wasm);
    for (const {name} of WebAssembly.Module.imports(module)) {
      if (name.startsWith("aw_") && name !== "aw_log")
        throw new Error("开发台未授权 " + name + "。请在自己的 AW1 宿主中提供该能力。");
    }
    const core = await openModule(module, {budget:64 * MB, host:{log:true}});
    const start = performance.now();
    const {output, events} = core.invoke(input, {capacity:mode === "main" ? 4 : MB});
    const elapsed = performance.now() - start;
    const memory = core.memory();
    core.close();
    // AW1 publishes events only on success. Log text is displayed with
    // textContent, never interpreted as markup, code or URLs.
    const log = events.map(event => event.data).join("\n");
    const summary = log.length > 4096 ? log.slice(0, 4096) + "\n…" : log;
    const value = display(mode, output) + (summary ? "\n\n日志\n" + summary : "");
    self.postMessage({value, elapsed, peak:memory.peak});
  } catch (e) {
    self.postMessage({error:String(e.message || e).slice(0, 4096)});
  }
};
