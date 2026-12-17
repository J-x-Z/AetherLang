// A single-use WASI instance sees only the editor buffer, a read-only
// standard library and a bounded output. User modules never receive WASI.
import {WASI, File, Directory, PreopenDirectory, OpenFile, ConsoleStdout, wasi} from "./wasi/index.js";

const encoder = new TextEncoder();
const input = text => new File(encoder.encode(text), {readonly:true});
const MAX_C = 8 * 1024 * 1024;

// The stock memory file reallocates on each write. Reserve the maximum
// once and collect sequential writes without a growing chain of copies.
class Output extends File {
  path_open() {
    const handle = new OpenFile(this);
    const buffer = new Uint8Array(MAX_C);
    handle.fd_write = chunk => {
      const pos = this.data.length;
      if (pos + chunk.length > MAX_C) throw new Error("Generated C exceeds 8 MiB");
      buffer.set(chunk, pos);
      this.data = buffer.subarray(0, pos + chunk.length);
      handle.file_pos = BigInt(this.data.length);
      return {ret:0, nwritten:chunk.length};
    };
    return {ret:0, fd_obj:handle};
  }
}

export function compileFrontend(module, source, script, library) {
  if (encoder.encode(source).length > 65536 || source.includes("\0"))
    throw new Error("Expected at most 64 KiB of source without NUL bytes");
  const out = new Output(new Uint8Array());
  const roots = new Map([
    ["stdlib", new Directory(new Map(Object.entries(library).map(([name, text]) => [name, input(text)])))],
    [script ? "main.ath" : "main.aeth", input(source)], ["program.c", out]
  ]);
  let log = "";
  const decoder = new TextDecoder();
  const stream = new ConsoleStdout(chunk => {
    if (log.length < 32768) log += decoder.decode(chunk, {stream:true}).slice(0, 32768 - log.length);
  });
  const argv = script ? ["aether-web", "script"] : ["aether-web"];
  const host = new WASI(argv, [], [new OpenFile(input("")), stream, stream, new PreopenDirectory("/", roots)],
                        {debug:false});
  const api = {...host.wasiImport};
  let instance;
  // browser_wasi_shim 0.4.2 reports zero rights on regular descriptors.
  // libc tests these before doing any stdio. Advertise only our VFS rights.
  const position = wasi.RIGHTS_FD_TELL | wasi.RIGHTS_FD_SEEK | wasi.RIGHTS_FD_FILESTAT_GET;
  api.fd_fdstat_get = (fd, ptr) => {
    const code = host.wasiImport.fd_fdstat_get(fd, ptr);
    if (code) return code;
    const view = new DataView(instance.exports.memory.buffer);
    const node = host.fds[fd];
    if (node instanceof OpenFile) {
      const access = node.file === out ? wasi.RIGHTS_FD_WRITE : wasi.RIGHTS_FD_READ;
      view.setBigUint64(ptr + 8, BigInt(position | access), true);
    } else if (node instanceof PreopenDirectory) {
      view.setBigUint64(ptr + 8, BigInt(wasi.RIGHTS_PATH_OPEN | wasi.RIGHTS_PATH_FILESTAT_GET), true);
      view.setBigUint64(ptr + 16, BigInt(position | wasi.RIGHTS_FD_READ | wasi.RIGHTS_FD_WRITE), true);
    }
    return 0;
  };
  instance = new WebAssembly.Instance(module, {wasi_snapshot_preview1:api});
  const status = host.start(instance);
  if (status || !out.data.length)
    throw new Error(log.trim() || "The compiler could not emit C");
  return out.data;
}
