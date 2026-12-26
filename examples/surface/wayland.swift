import CAW_wayland

@main
struct Sync {
    static func main() {
        let client = AWProtocol.open(side: UInt32(AW_CLIENT), capacity: 4)!
        let server = AWProtocol.open(side: UInt32(AW_SERVER), capacity: 4)!
        defer { aw_close(server); aw_close(client) }
        var display = AWRef()
        precondition(aw_lookup(client, 1, &display) == 0)
        var storage = [UInt8](repeating: 0, count: 64)
        storage.withUnsafeMutableBufferPointer { buf in
            var output = AWOutput()
            output.data = buf.baseAddress
            output.capacity = UInt32(buf.count)
            precondition(awp_wayland_wl_display_request_sync(client, &display, &output, 2) == 0)
            var message = AWEvent()
            precondition(aw_decode(server, buf.baseAddress, output.size, nil, 0, &message) == 0)
            precondition(message.index == AWProtocol.id_wl_display_request_sync)
            precondition(message.args.0.value == 2)
        }
    }
}
