import CAetherSystems

/// A packed field with bit positions counted from the decoded low bit.
/// Signed reads and writes use a sign-extended UInt64 bit pattern.
public struct PackedField: Sendable {
    public let offset: UInt64
    public let width: WordWidth
    public let order: ByteOrder
    public let alignment: UInt32
    public let shift: UInt32
    public let bits: UInt32
    public let signed: Bool

    public init(offset: UInt64, width: WordWidth, order: ByteOrder,
                alignment: UInt32 = 1, shift: UInt32 = 0, bits: UInt32? = nil, signed: Bool = false) {
        self.offset = offset
        self.width = width
        self.order = order
        self.alignment = alignment
        self.shift = shift
        self.bits = bits ?? width.rawValue * 8
        self.signed = signed
    }

    private var field: ASField {
        ASField(offset: offset, width: width.rawValue, align: alignment, shift: shift,
                bits: bits, endian: order.rawValue, is_signed: signed ? 1 : 0)
    }

    public func read(_ bytes: [UInt8]) throws -> UInt64 {
        try requireABI("ir", asys_abi())
        var value: UInt64 = 0
        var f = field
        try bytes.withUnsafeBufferPointer { p in
            try checked("ir", asys_field_read(&f, p.baseAddress, UInt64(p.count), &value))
        }
        return value
    }

    public func write(_ value: UInt64, into bytes: inout [UInt8]) throws {
        try requireABI("ir", asys_abi())
        var f = field
        try bytes.withUnsafeMutableBufferPointer { p in
            try checked("ir", asys_field_write(&f, p.baseAddress, UInt64(p.count), value))
        }
    }
}

public enum Instruction: Sendable {
    case load(offset: UInt64, width: WordWidth, register: UInt8)
    case store(offset: UInt64, width: WordWidth, value: UInt64)
    case fill(offset: UInt64, bytes: UInt32, value: UInt8)
    case signal(bit: UInt8)

    fileprivate var encoded: ASOp {
        var op = ASOp()
        switch self {
        case let .load(offset, width, register):
            op.opcode = UInt32(AS_LOAD)
            op.offset = offset
            op.width = width.rawValue
            op.result = UInt32(register)
        case let .store(offset, width, value):
            op.opcode = UInt32(AS_STORE)
            op.offset = offset
            op.width = width.rawValue
            op.value = value
        case let .fill(offset, bytes, value):
            op.opcode = UInt32(AS_FILL)
            op.offset = offset
            op.width = bytes
            op.value = UInt64(value)
        case let .signal(bit):
            op.opcode = UInt32(AS_SIGNAL)
            op.value = UInt64(bit)
        }
        return op
    }
}

public struct Execution: Sendable {
    public let registers: [UInt64]
    public let events: UInt64
    public let executed, discarded, coalesced, observed: UInt32
}

/// Execute a single private-memory program. The runtime validates all
/// instructions before changing memory. No Swift buffer escapes this call.
public func runPrivateIR(_ instructions: [Instruction], memory: inout [UInt8],
                         optimize: Bool = true) throws -> Execution {
    try requireABI("ir", asys_abi())
    guard (1...1_048_576).contains(instructions.count) else { throw SystemsError.range }
    var result = ASResult()
    let ops = instructions.map(\.encoded)
    try memory.withUnsafeMutableBufferPointer { p in
        var binding = ASBinding(data: p.baseAddress, bytes: UInt64(p.count),
                                space: UInt32(AS_PRIVATE), rights: UInt32(AS_READ_WRITE))
        try ops.withUnsafeBufferPointer { q in
            try checked("ir", asys_execute(&binding, 1, q.baseAddress, UInt32(q.count),
                                           optimize ? 1 : 0, &result))
        }
    }
    let registers = withUnsafeBytes(of: &result.registers) { Array($0.bindMemory(to: UInt64.self)) }
    return Execution(registers: registers, events: result.events, executed: result.executed,
                     discarded: result.discarded, coalesced: result.coalesced, observed: result.observed)
}
