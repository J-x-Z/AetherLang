// Only project assets and in-memory files. Never forward source or arguments
// to a service. Load the larger compiler only after semantic checking passes.
async function asset(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(path + " returned HTTP " + response.status);
  return new Uint8Array(await response.arrayBuffer());
}

async function build({source, script, checkOnly}) {
  const decoder = new TextDecoder("utf-8", {fatal:true});
  self.postMessage({stage:"check"});
  const [{compileFrontend}, module, stdlib] = await Promise.all([
    import("./frontend.mjs"), asset("compiler.wasm").then(bytes => WebAssembly.compile(bytes)),
    asset("stdlib.json")
  ]);
  const c = compileFrontend(module, source, script, JSON.parse(decoder.decode(stdlib)));
  if (checkOnly) return {c:c.slice()};
  const text = decoder.decode(c);
  const request = /^int32_t aether_run\(\w+\*\s+\w+\)\s*\{/m.test(text);
  const main = !request && /^int aw_main\(void\)\{/m.test(text);
  if (!request && !main)
    throw new Error("Expected fn main() or a WebRequest entry point");
  self.postMessage({stage:"load"});
  importScripts("toolchain.js");
  const [tc, abi, allowed] = await Promise.all([
    self.clangWasmToolchain.createToolchain({baseUrl:new URL("./assets/", self.location.href).href}),
    asset(main ? "main.o" : "request.o"), asset("allowed.txt")
  ]);
  try {
    const r = tc.runtime;
    async function run(tool, args) {
      const mod = await r.getModule(r.assetUrls[tool]);
      const result = await tc.captureCompilerOutput(() => r.run(mod, true, ...args));
      if (result.error) throw new Error(result.raw?.slice(0, 4096) || result.error.message);
    }
    self.postMessage({stage:"compile"});
    tc.addFile("unit.c", c);
    tc.addFile("abi.o", abi);
    tc.addFile("allowed.txt", allowed);
    const dir = r.compilerConfig.resourceDir;
    await run("clang", ["clang", "-cc1", "-triple", "wasm32-unknown-unknown", "-emit-obj",
      "-disable-free", "-isysroot", "/", "-resource-dir", dir, "-internal-isystem", dir + "/include",
      "-x", "c", "-target-cpu", "mvp", "-std=gnu11", "-O2", "-ffreestanding", "-fno-builtin",
      "-ffp-contract=off", "-fvisibility=hidden", "-ffunction-sections", "-fdata-sections",
      "unit.c", "-o", "program.o"]);
    self.postMessage({stage:"link"});
    await run("lld", ["wasm-ld", "--no-entry", "--export-memory", "--initial-memory=2097152",
      "--max-memory=67108864", "-z", "stack-size=1048576", "--gc-sections", "--fatal-warnings",
      "--strip-all", "--allow-undefined-file=allowed.txt", "program.o", "abi.o", "-o", "output.wasm"]);
    const wasm = Uint8Array.from(r.memfs.getFileContents("output.wasm"));
    if (!wasm.length || wasm.length > 8 * 1024 * 1024) throw new Error("Invalid WebAssembly output size");
    return {main, c:c.slice(), wasm};
  } finally {
    tc.dispose?.();
  }
}

self.onmessage = async ({data}) => {
  try {
    const result = await build(data);
    self.postMessage(result, [result.c.buffer, ...(result.wasm ? [result.wasm.buffer] : [])]);
  } catch (error) {
    self.postMessage({error:String(error.message || error).slice(0, 32768)});
  }
};
