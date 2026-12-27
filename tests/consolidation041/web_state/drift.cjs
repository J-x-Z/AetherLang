// Real Chromium. Compare strict execution on the same device. The stopping
// step depends on FP32 rounding, so do not hard-code a tick across machines.
const {serve,launch,host} = require('../../web/harness.cjs');
const {build} = require('../../web/workloads.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

async function observe(browser, dir, task) {
  const server = await serve(dir);
  try {
    const ctx = await host(browser, server.origin);
    try {
      await ctx.page.goto(server.origin + '/_empty');
      const record = await ctx.page.evaluate(async task => {
        const {createAether} = await import('./aether.js');
        const app = await createAether({backend:'webgpu', allowFallback:false});
        const r = {gpu:app.diagnostics().gpu, norm:[]};
        try {
          for (let i=0; i<200; ++i) {
            const prev = i ? app.snapshot().slice() : null;
            try {
              const step = await app.step(task);
              if (step.metrics.selected !== 'webgpu' || step.metrics.fallback ||
                  !Number.isFinite(step.norm)) throw Error('invalid GPU result');
              r.norm.push(step.norm);
            } catch (err) {
              if (!prev || err.code !== 'NUMERIC') throw err;
              r.error = err.code;
              r.attempt = i+1;
              r.tick = app.diagnostics().tick;
              const after = app.snapshot();
              r.rollback = prev.length > 0 && prev.length === after.length &&
                           prev.every((b,j) => b === after[j]);
              app.reset();
              const first = await app.step(task);
              r.reopen = first.metrics.selected === 'webgpu' && !first.metrics.fallback &&
                         first.norm === r.norm[0];
              break;
            }
          }
        } finally {
          await app.dispose();
        }
        return r;
      }, task);
      record.manifest = crypto.createHash('sha256')
        .update(fs.readFileSync(path.join(dir, 'manifest.json'))).digest('hex');
      return record;
    } finally {
      await ctx.finish();
    }
  } finally {
    server.close();
  }
}

async function main() {
  const [out,before,after] = process.argv.slice(2);
  assert(out && before && after, 'drift.cjs REPORT OLD_LAB NEW_LAB');
  const task = {...build(16), output:'checkpoint', shots:128};
  const browser = await launch('chromium');
  const observations = [];
  try {
    for (const dir of [before,after]) observations.push(await observe(browser,dir,task));
    fs.writeFileSync(out, JSON.stringify({task, browser:browser.version(), observations},null,2),
                     {flag:'wx'});
  } finally {
    await browser.close();
  }
  for (const r of observations) {
    assert(r.gpu && !r.gpu.isFallbackAdapter);
    if (r.error) assert(r.rollback && r.reopen && r.attempt === r.tick+1 && r.tick === r.norm.length);
    else assert.equal(r.norm.length, 200);
    console.log(r.manifest, r.norm.length, r.norm.at(-1), r.error ?? 'no rejection within 200');
  }
  assert.equal(observations[0].attempt, observations[1].attempt);
  assert.deepEqual(observations[0].norm, observations[1].norm);
}
main().catch(e => { console.error(e); process.exitCode=1; });
