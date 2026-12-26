import CAetherSystems
import Foundation

public enum RingFormat: UInt32, Sendable {
    case split = 1, packed = 2
}

public struct RingLayout: Sendable {
    public let descriptorBytes, driverBytes, deviceBytes: UInt64
    public let driverOffset, deviceOffset, payloadOffset: UInt64

    public init(format: RingFormat, size: UInt32, indirect: Bool = false, eventIndex: Bool = false) throws {
        try requireABI("queue", aq_abi())
        let flags = (indirect ? UInt32(AQ_INDIRECT) : 0) | (eventIndex ? UInt32(AQ_EVENT_IDX) : 0)
        var layout = AQLayout()
        try checked("queue", aq_layout(format.rawValue, size, flags, &layout))
        descriptorBytes = layout.descriptor_bytes
        driverBytes = layout.driver_bytes
        deviceBytes = layout.device_bytes
        driverOffset = layout.driver_offset
        deviceOffset = layout.device_offset
        payloadOffset = layout.payload_offset
    }
}

/// AQ_MPSC permits concurrent producers. A dedicated lock ensures only one
/// native consumer can run, even when the Swift reference is shared.
public final class MPSCChannel: @unchecked Sendable {
    private let channel: OpaquePointer
    private let consumer = NSLock()

    public static func capabilities() throws -> UInt32 {
        try requireABI("queue", aq_abi())
        return aq_capabilities()
    }

    public init(capacity: UInt32) throws {
        guard capacity.nonzeroBitCount == 1, capacity <= 1_048_576 else {
            throw SystemsError.invalidCapacity
        }
        guard try Self.capabilities() & UInt32(AQ_CAP_MPSC) != 0 else { throw SystemsError.unsupported }
        guard let ptr = aq_channel_new(capacity, UInt32(AQ_MPSC)) else { throw SystemsError.allocation }
        channel = ptr
    }
    deinit { aq_channel_drop(channel) }

    /// Returns the number accepted. Retry only the unsent suffix.
    public func push(_ values: [UInt64]) throws -> Int {
        guard !values.isEmpty else { return 0 }
        guard let n = UInt32(exactly: values.count) else { throw SystemsError.range }
        defer { withExtendedLifetime(self) {} }
        let count = values.withUnsafeBufferPointer { aq_push(channel, $0.baseAddress, n) }
        if count < 0 { throw SystemsError.status(component: "queue", code: count) }
        return Int(count)
    }

    /// Only the returned prefix is updated. Zero means no values are ready.
    public func pop(into values: inout [UInt64]) throws -> Int {
        guard !values.isEmpty else { return 0 }
        guard let n = UInt32(exactly: values.count) else { throw SystemsError.range }
        consumer.lock()
        defer { consumer.unlock() }
        let count = values.withUnsafeMutableBufferPointer { aq_pop(channel, $0.baseAddress, n) }
        if count < 0 { throw SystemsError.status(component: "queue", code: count) }
        return Int(count)
    }
}
