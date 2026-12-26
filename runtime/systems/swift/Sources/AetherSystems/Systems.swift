import CAetherSystems

public enum SystemsError: Error, Equatable, Sendable {
    case abi(component: String, actual: UInt32)
    case status(component: String, code: Int32)
    case invalidCapacity, unsupported, allocation, range
}

func requireABI(_ component: String, _ actual: UInt32) throws {
    if actual != 1 { throw SystemsError.abi(component: component, actual: actual) }
}

func checked(_ component: String, _ status: Int32) throws {
    if status != 0 { throw SystemsError.status(component: component, code: status) }
}

public enum WordWidth: UInt32, Sendable {
    case u8 = 1, u16 = 2, u32 = 4, u64 = 8
}

public enum ByteOrder: UInt32, Sendable {
    case little = 0, big = 1
}

public func systemsIRVersion() -> UInt32 { asys_abi() }
