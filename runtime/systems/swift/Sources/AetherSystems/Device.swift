import CAetherSystems

public enum DeviceKind: Sendable {
    case console, timer, input, sensor, sharedMemory, gpu

    fileprivate var entry: (AVCreate, AVDispatch) {
        switch self {
        case .console: return (avd_console_new, avd_console_mmio)
        case .timer: return (avd_timer_new, avd_timer_mmio)
        case .input: return (avd_input_new, avd_input_mmio)
        case .sensor: return (avd_sensor_new, avd_sensor_mmio)
        case .sharedMemory: return (avd_shared_mem_new, avd_shared_mem_mmio)
        case .gpu: return (avd_gpu_new, avd_gpu_mmio)
        }
    }
}

/// One serialized host owns this model. Offsets are relative to its virtual
/// register bank. These methods do not map or dereference physical addresses.
public final class VirtualDevice {
    private let handle: OpaquePointer
    private let dispatch: AVDispatch
    public let base, span, features, required, aperture, layout: UInt64
    public let version, vendor, device, classCode, revision, irq, depth, registerCount: UInt32
    public let order: ByteOrder

    public init(_ kind: DeviceKind) throws {
        try requireABI("device", asdev_abi())
        let (create, access) = kind.entry
        var ptr: OpaquePointer?
        try checked("device", create(&ptr))
        guard let p = ptr else { throw SystemsError.allocation }
        var spec = AVSpec()
        var count: UInt32 = 0
        var signature: UInt64 = 0
        do {
            try checked("device", asdev_caps(p, &spec, &count, &signature))
            guard let endian = ByteOrder(rawValue: spec.endian) else { throw SystemsError.unsupported }
            order = endian
        } catch {
            _ = asdev_close(p)
            throw error
        }
        handle = p
        dispatch = access
        base = spec.base
        span = spec.span
        features = spec.features
        required = spec.required
        aperture = spec.aperture
        layout = signature
        version = spec.version
        vendor = spec.vendor
        device = spec.device
        classCode = spec.class_code
        revision = spec.revision
        irq = spec.irq
        depth = spec.depth
        registerCount = count
    }
    deinit { _ = asdev_close(handle) }

    public func start(features: UInt64) throws { try checked("device", asdev_start(handle, features)) }
    public func advance(ticks: UInt64) throws { try checked("device", asdev_advance(handle, ticks)) }
    public func offer(_ value: UInt64) throws { try checked("device", asdev_offer(handle, value)) }
    public func sample(_ value: UInt64) throws { try checked("device", asdev_sample(handle, value)) }
    public var pending: UInt32 { asdev_pending(handle) }

    private func access(_ offset: UInt64, _ width: WordWidth, _ write: Bool, _ value: UInt64) throws -> UInt64 {
        let (address, overflow) = base.addingReportingOverflow(offset)
        guard !overflow else { throw SystemsError.range }
        var data = order == .little ? value.littleEndian : value.bigEndian
        let start = order == .little ? 0 : 8 - Int(width.rawValue)
        try withUnsafeMutableBytes(of: &data) { p in
            let bytes = p.bindMemory(to: UInt8.self)
            try checked("device", dispatch(handle, address, width.rawValue, write ? 1 : 0,
                                           bytes.baseAddress!.advanced(by: start)))
        }
        return order == .little ? UInt64(littleEndian: data) : UInt64(bigEndian: data)
    }

    public func read(offset: UInt64, width: WordWidth) throws -> UInt64 {
        try access(offset, width, false, 0)
    }

    public func write(offset: UInt64, width: WordWidth, value: UInt64) throws {
        guard value >> (width.rawValue * 8) == 0 else { throw SystemsError.range }
        _ = try access(offset, width, true, value)
    }
}
