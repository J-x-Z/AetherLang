// Exercise the actual static directory, with no server-side compiler or GPU.
const {serve, host, matrix, write} = require("./harness.cjs");
const assert = require("node:assert/strict");
const {readFileSync, mkdtempSync, rmSync} = require("node:fs");
const {join, resolve} = require("node:path");
const {createHash} = require("node:crypto");
const {execFileSync} = require("node:child_process");
const {tmpdir} = require("node:os");

const [dir, report] = process.argv.slice(2);
const root = resolve(__dirname, "../..");
const digest = data => createHash("sha256").update(data).digest("hex");

function reference(name) {
  const tmp = mkdtempSync(join(tmpdir(), "studio-reference-"));
  try {
    const target = join(tmp, "program.c");
    execFileSync(process.env.WEB_COMPILER || "aethc-native",
      ["build", join(root, "examples/web", name + ".aeth"), "--sysroot", root,
       "--backend", "c", "--target", "web", "--emit-c", "-o", target]);
    return digest(readFileSync(target));
  } finally { rmSync(tmp, {recursive:true, force:true}); }
}

async function main() {
  const want = {fit:reference("fit"), lab:reference("lab")};
  const server = await serve(dir);
  try {
    const rows = await matrix(async browser => {
      const h = await host(browser, server.origin);
      const p = h.page;
      const calls = [];
      h.ctx.on("request", req => calls.push([req.method(), req.url()]));
      const status = () => p.locator("#status").getAttribute("data-state");
      const out = () => p.locator("#value").textContent();
      const builders = () => h.events.requests.filter(url => url.endsWith("/build.js")).length;
      const clang = () => h.events.requests.some(url => /assets\/|toolchain\.js/.test(url));
      const wait = async (state, timeout = 45000) => {
        await p.waitForSelector("#example:enabled", {timeout});
        assert.equal(await status(), state, (await p.locator("#status").textContent()) + " " + (await out()));
      };
      const click = async (id = "run", state = "ok") => {
        await p.click("#" + id);
        await wait(state);
      };
      const download = async id => {
        const [d] = await Promise.all([p.waitForEvent("download"), p.click("#" + id)]);
        const data = readFileSync(await d.path());
        await d.delete();
        return data;
      };
      await p.goto(server.origin + "/");
      await wait("ready");
      assert(!clang() && builders() === 0);
      assert(!h.events.requests.some(url => url.endsWith(".wasm")));
      const original = await p.inputValue("#source");
      const capability = 'extern "C" {fn fork()->i32;}\nfn hidden()->i32 { fork() }\nfn main()->i32 { hidden() }';
      await p.fill("#source", capability);
      await click("check", "error");
      assert.match(await out(), /EWEB01.*fork/);
      assert.match(await out(), /main -> hidden/);
      await p.fill("#source", capability.replace("{ hidden() }", "{ 7 }"));
      await click("check", "checked");
      await p.fill("#source", "fn main()->i32 {\n    missing()\n}");
      await click("run", "error");
      assert.match(await p.locator("#status").textContent(), /第 2 行，第 5 列/);
      assert.equal(await p.locator("#source").evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd)), "missing");
      await p.fill("#source", "界".repeat(22000));
      await click("run", "error");
      assert.match(await out(), /64 KiB/);
      assert(!clang());
      await p.fill("#source", original);
      await click();
      assert.equal(await out(), "5050");
      assert(clang());
      assert.equal((await download("save")).toString(), original);
      const wasm = await download("wasm");
      assert(WebAssembly.validate(wasm));
      assert.deepEqual(WebAssembly.Module.imports(new WebAssembly.Module(wasm)), []);
      await p.fill("#source", original.replace("sum_to(100)", "sum_to(10)"));
      assert(await p.isDisabled("#wasm"));
      await click();
      assert.equal(await out(), "55");
      await p.selectOption("#example", "script");
      await click();
      assert.equal(await out(), "55");
      await p.fill("#source", (await p.inputValue("#source")).replace("i < 10", "i < 12"));
      await click();
      assert.equal(await out(), "144");
      await p.selectOption("#example", "fit");
      await click();
      assert.equal(digest(await download("c")), want.fit);
      const [w, b, loss] = (await out()).split("\n").map(Number);
      assert(Math.abs(w - 2) < 1e-12 && Math.abs(b + .5) < 1e-6 && loss < 1e-12);
      const before = builders();
      await p.fill("#input", "x".repeat(65537));
      await click("run", "error");
      assert.match(await out(), /64 KiB/);
      await p.fill("#input", "[0,0,0,0,0,16]");
      await click();
      assert.equal(await out(), "0\n0\n0\n16");
      assert.equal(builders(), before);
      await p.selectOption("#example", "lab");
      await click();
      assert.equal(digest(await download("c")), want.lab);
      assert.match(await out(), /P\(1\)\s+0\.499999/);
      const task = JSON.parse(await p.inputValue("#input"));
      task.program.gates = [{op:"x",q:[0]}];
      await p.fill("#input", JSON.stringify(task));
      await click();
      assert.match(await out(), /P\(1\)\s+1\n/);
      await p.fill("#input", '{"version":1,"version":1}');
      await click("run", "error");
      await p.selectOption("#example", "core");
      assert.match(await p.inputValue("#source"), /sum_to\(10\)/);
      // Cancel during compilation and while the guest is spinning. No
      // late result is allowed to revive a prior Worker or module.
      await p.evaluate(() => {
        document.querySelector("#run").click();
        document.querySelector("#stop").click();
      });
      await wait("cancelled");
      await p.fill("#source", "fn main()->i32 { while true {} 0 }");
      await p.click("#run");
      await p.waitForSelector("#status[data-state=run]");
      await p.click("#stop");
      await wait("cancelled");
      await click("run", "timeout");
      await p.fill("#source", "fn main()->i32 { 21*2 }");
      await click();
      assert.equal(await out(), "42");
      const text = '<img src=/unexpected>';
      await p.fill("#source", 'use web_host::*;\nfn main()->i32 { aw_log("' + text + '",' + text.length + ') }');
      await click();
      assert.equal(await out(), text.length + "\n\n日志\n" + text);
      assert(!h.events.requests.includes("/unexpected"));
      await p.fill("#source", 'use web_host::*;\nfn main()->i32 { aw_request("hello",5) }');
      await click("run", "error");
      assert.match(await out(), /未授权 aw_request/);
      await p.setViewportSize({width:375, height:740});
      assert(await p.evaluate(() => document.body.scrollWidth <= innerWidth));
      assert(calls.length && calls.every(([method,url]) => method === "GET" &&
        (url.startsWith("blob:") || (new URL(url).origin === server.origin && !new URL(url).search))));
      await h.finish();
      return {wasm:wasm.length, matched:Object.keys(want), compilationCancelled:true,
              executionCancelled:true, timeoutRecovered:true, localTextOnly:true,
              hostRequestsDenied:true, externalRequests:h.events.external.length};
    });
    write(report, {compilerOutputSHA256:want, rows});
  } finally {
    server.close();
  }
}
main().catch(error => {console.error(error); process.exitCode = 1;});
