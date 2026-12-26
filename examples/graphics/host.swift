// Swift host for the AetherGraphics C module. All operations below have one
// serial owner. The command-line smoke test waits off the presentation path.
import AetherGraphics
import Foundation
import Metal

private struct HostError: Error, CustomStringConvertible {
    let description: String
    init(_ message: String) { description = message }
}
private func check(_ code: Int32, _ task: String) throws {
    guard code == 0 else { throw HostError("\(task) failed (\(code))") }
}
private func require<T>(_ value: T?, _ task: String) throws -> T {
    guard let value else { throw HostError(task) }
    return value
}
private func borrowed(_ object: AnyObject?) -> UnsafeMutableRawPointer? {
    object.map { Unmanaged.passUnretained($0).toOpaque() }
}
private func raw(_ p: OpaquePointer) -> UnsafeMutableRawPointer {
    UnsafeMutableRawPointer(p)
}
private func examplePixel(_ index: Int) -> UInt32 {
    UInt32(truncatingIfNeeded: UInt64(index) &* 0x8cc3117f &+ 0xa120f043)
}
private func fill(_ p: UnsafeMutableRawPointer, _ count: Int) {
    let pixels = p.assumingMemoryBound(to: UInt32.self)
    for i in 0..<count { pixels[i] = examplePixel(i) }
}

private struct Output {
    let buffer: MTLBuffer
    let groups: UInt32
    let transient: UInt64
    let metal: ag_metal_stats
    let timing: ag_metal_timing
}

// Input is tightly packed straight-alpha BGRA8, output premultiplied RGBA8.
// For the separate plan reserve room after the output for one transient.
// The caller owns readiness of external buffers and any later presentation.
private func process(msl: Data, width: UInt32, height: UInt32, epoch: UInt32,
                     device: MTLDevice? = nil, queue: MTLCommandQueue? = nil,
                     input: MTLBuffer? = nil, output: MTLBuffer? = nil,
                     fuse: Bool = true) throws -> Output {
    guard ag_graphics_abi() == 1, ag_metal_abi() == 1, epoch != 0 else { throw HostError("ABI or epoch") }
    var desc = AGImageDesc()
    try check(ag_image_init(&desc, width, height, width, height), "image dimensions")
    let words = width * height
    let bytes = UInt64(words) * 4
    let graph = try require(ag_graph_new(3, 2, 4), "frame graph")
    defer { ag_graph_drop(graph) }
    let flags = [UInt32(AG_R_IMPORT), 0, UInt32(AG_R_EXPORT)]
    for id in 1...3 {
        let result = ag_graph_resource(graph, UInt32(AG_R_IMAGE), flags[id-1], bytes, 4)
        guard result == id else { throw HostError("resource \(id) failed (\(result))") }
    }
    let operations = [UInt64(AG_READ_BGRA), UInt64(AG_PREMULTIPLY)]
    for i in 0..<2 {
        let p = UInt32(i+1)
        let id = ag_graph_pass(graph, UInt32(AG_PASS_COMPUTE), 0, UInt32(AG_P_ELEMENTWISE), operations[i])
        guard id == p else { throw HostError("pass \(p) failed (\(id))") }
        try check(ag_graph_bind(graph, p, p, UInt32(AG_READ), 1), "bind source")
        try check(ag_graph_bind(graph, p, p+1, UInt32(AG_WRITE), 3), "bind destination")
    }
    let plan = try require(ag_graph_compile(graph, fuse ? UInt32(AG_FUSE) : 0, bytes), "compile graph")
    defer { ag_plan_drop(plan) }
    guard ag_plan_count(plan) == 2, ag_plan_tag(plan, 0) == operations[0],
          ag_plan_tag(plan, 1) == operations[1],
          ag_plan_dependency(plan, 1, 2) & UInt32(AG_RAW) != 0 else { throw HostError("unexpected plan") }
    let scratch = ag_plan_bytes(plan)
    let workspace = bytes + scratch

    var opaque: OpaquePointer?
    let selected = device ?? queue?.device ?? input?.device ?? output?.device
    try withExtendedLifetime((selected, queue)) {
        try check(ag_metal_open(borrowed(selected), borrowed(queue), 4, 2, &opaque), "open Metal")
    }
    let context = try require(opaque, "Metal context")
    defer { ag_metal_release(raw(context)) }
    func buffer(_ external: MTLBuffer?, _ required: UInt64) throws -> OpaquePointer {
        var handle: OpaquePointer?
        if let external {
            guard external.length >= required else { throw HostError("short shared buffer") }
            try withExtendedLifetime(external) {
                try check(ag_metal_import(context, borrowed(external), &handle), "import shared buffer")
            }
        } else {
            try check(ag_metal_alloc(context, required, &handle), "allocate shared buffer")
        }
        return try require(handle, "buffer")
    }
    let src = try buffer(input, bytes)
    defer { ag_metal_release(raw(src)) }
    let dst = try buffer(output, workspace)
    defer { ag_metal_release(raw(dst)) }
    guard src != dst else { throw HostError("input and output alias") }
    if input == nil {
        fill(try require(ag_metal_contents(src), "input pointer"), Int(words))
    }
    let base = try require(ag_metal_contents(dst), "output pointer")
    let pool = try require(ag_pool_new(base.assumingMemoryBound(to: UInt8.self), workspace,
                                       workspace, 1, epoch), "workspace pool")
    defer { _ = ag_pool_destroy(pool) }
    var handle: UInt64 = 0
    try check(ag_pool_alloc(pool, workspace, 4, 1, &handle), "reserve workspace")
    defer { _ = ag_pool_retire(pool, handle) }
    let start = ag_pool_offset(pool, handle)
    func view(_ id: UInt32) throws -> AGView {
        var offset: UInt64 = 0
        if id == 2 {
            let relative = ag_plan_offset(plan, id)
            guard scratch >= bytes, relative <= scratch - bytes else { throw HostError("transient range") }
            offset = start + bytes + relative
        } else if id == 3 {
            offset = start
        } else if id != 1 { throw HostError("missing binding") }
        return AGView(buffer: raw(id == 1 ? src : dst), offset: UInt32(offset / 4), count: words)
    }
    var created: OpaquePointer?
    try msl.withUnsafeBytes { data in
        try check(ag_renderer_new(UInt32(AG_METAL), raw(context), data.baseAddress, UInt64(data.count),
                                  UInt32(AG_GENERIC), 0, 1, &created), "image renderer")
    }
    let renderer = try require(created, "renderer")
    defer { ag_renderer_drop(renderer) }
    var begun: OpaquePointer?
    try check(ag_metal_begin(context, &begun), "begin frame")
    let frame = try require(begun, "frame")
    defer { ag_metal_release(raw(frame)) }
    var first: UInt32 = 0
    while first < ag_plan_count(plan) {
        var last = first
        while last+1 < ag_plan_count(plan) && ag_plan_group(plan, last+1) == ag_plan_group(plan, first) {
            last += 1
        }
        // These two tags have the same order as the image compiler. Arbitrary
        // graph operations cannot in general be combined by ORing their tags.
        desc.ops = 0
        for i in first...last { desc.ops |= UInt32(ag_plan_tag(plan, i)) }
        var read = AGGraphBinding(), write = AGGraphBinding()
        try check(ag_plan_binding(plan, first, 0, &read), "plan read")
        try check(ag_plan_binding(plan, last, 1, &write), "plan write")
        var image: OpaquePointer?
        try check(ag_image_compile(&desc, UInt32(AG_FUSED), 0, &image), "compile image")
        let chain = try require(image, "image plan")
        defer { ag_image_drop(chain) }
        let views = try [view(read.resource), AGView(), view(write.resource), AGView()]
        try check(ag_renderer_encode(renderer, raw(frame), chain, nil, views), "encode group")
        first = last+1
    }
    var ticket: UInt64 = 0
    try check(ag_pool_prepare(pool, &handle, 1, 0, 1, &ticket), "prepare workspace")
    let accepted = ag_metal_submit(frame, nil, nil)
    if accepted != 0 {
        try check(ag_pool_rollback(pool, ticket), "rollback")
        throw HostError("submit failed (\(accepted))")
    }
    let committed = ag_pool_commit(pool, ticket)
    var timing = ag_metal_timing()
    let result = ag_metal_wait(frame, &timing)
    try check(committed, "commit")
    try check(ag_pool_complete(pool, 0, 1), "acknowledge workspace")
    try check(result, "execute frame")
    var stats = ag_metal_stats()
    try check(ag_metal_get_stats(context, &stats), "Metal stats")
    let object = try require(ag_metal_native(dst), "native output")
    let native = try require(Unmanaged<AnyObject>.fromOpaque(object).takeUnretainedValue() as? MTLBuffer,
                             "native output type")
    return Output(buffer: native, groups: ag_plan_groups(plan), transient: scratch, metal: stats, timing: timing)
}

private func expected(_ pixel: UInt32) -> UInt32 {
    let alpha = pixel >> 24
    func scale(_ shift: Int) -> UInt32 { (((pixel >> shift) & 255) * alpha + 127) / 255 }
    return (alpha << 24) | (scale(0) << 16) | (scale(8) << 8) | scale(16)
}

private func demo() throws {
    let args = CommandLine.arguments
    guard args.count == 2 else { throw HostError("usage: host gfx_image.metal") }
    let msl = try Data(contentsOf: URL(fileURLWithPath: args[1]))
    let width: UInt32 = 67, height: UInt32 = 35
    let count = Int(width * height)
    let device = try require(MTLCreateSystemDefaultDevice(), "no Metal device")
    let queue = try require(device.makeCommandQueue(), "host queue")
    let input = try require(device.makeBuffer(length: count*4, options: .storageModeShared), "host input")
    let output = try require(device.makeBuffer(length: count*8, options: .storageModeShared), "host output")
    fill(input.contents(), count)
    var runs = [[String: Any]]()
    for external in [false, true] {
        for fused in [false, true] {
            if external { memset(output.contents(), 0xcd, output.length) }
            let r = try process(msl: msl, width: width, height: height, epoch: UInt32(runs.count+1),
                                device: external ? device : nil, queue: external ? queue : nil,
                                input: external ? input : nil, output: external ? output : nil, fuse: fused)
            let p = r.buffer.contents().assumingMemoryBound(to: UInt32.self)
            var checksum: UInt64 = 0
            for i in 0..<count {
                guard p[i] == expected(examplePixel(i)) else { throw HostError("pixel \(i)") }
                checksum = checksum &* 31 &+ UInt64(p[i])
            }
            if external {
                guard output === r.buffer else { throw HostError("unexpected host output") }
                if fused {
                    for i in count..<2*count where p[i] != 0xcdcdcdcd { throw HostError("scratch write") }
                }
            }
            runs.append(["external": external, "fused": fused, "groups": r.groups,
                         "scratch_bytes": r.transient, "pixels": count, "checksum": checksum,
                         "dispatches": r.timing.dispatches, "gpu_ns": r.timing.gpu_ns,
                         "imports": r.metal.imports, "allocations": r.metal.allocations,
                         "submissions": r.metal.submissions, "completions": r.metal.completions,
                         "copy_bytes": r.metal.read_bytes + r.metal.write_bytes])
        }
    }
    // Reject invalid external bindings before any submission.
    let short = try require(device.makeBuffer(length: count*4-4, options: .storageModeShared), "short buffer")
    var rejected = [String]()
    for (source, reason) in [(short, "short shared buffer"), (output, "input and output alias")] {
        do {
            _ = try process(msl: msl, width: width, height: height, epoch: UInt32(5+rejected.count),
                            queue: queue, input: source, output: output)
            throw HostError("invalid buffer accepted")
        } catch let error as HostError where error.description == reason { rejected.append(reason) }
    }
    let json = try JSONSerialization.data(withJSONObject: ["runs": runs, "rejected": rejected,
                                                            "device": device.name], options: [.sortedKeys])
    print(String(decoding: json, as: UTF8.self))
}

do { try demo() } catch {
    FileHandle.standardError.write(Data("host: \(error)\n".utf8))
    exit(1)
}
