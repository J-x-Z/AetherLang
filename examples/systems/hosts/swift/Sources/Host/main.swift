import AetherSystems
import Dispatch

func check(_ ok: Bool) { precondition(ok) }
func rejected(_ body: () throws -> Void) {
    do {
        try body()
        fatalError("operation unexpectedly succeeded")
    } catch is SystemsError {
        return
    } catch {
        fatalError("unexpected error \(error)")
    }
}

var bytes = [UInt8](repeating: 0, count: 16)
let field = PackedField(offset: 1, width: .u16, order: .big, shift: 2, bits: 10, signed: true)
try field.write(UInt64(bitPattern: -7), into: &bytes)
check(try Int64(bitPattern: field.read(bytes)) == -7)
check(bytes[1...2] == [15, 228])
let program: [Instruction] = [
    .store(offset: 4, width: .u32, value: 17), .store(offset: 4, width: .u32, value: 33),
    .load(offset: 4, width: .u32, register: 1),
    .fill(offset: 8, bytes: 4, value: 0xaa), .fill(offset: 12, bytes: 4, value: 0xaa),
    .signal(bit: 63)
]
var plain = bytes
let baseline = try runPrivateIR(program, memory: &plain, optimize: false)
let result = try runPrivateIR(program, memory: &bytes)
check(plain == bytes && result.registers == baseline.registers && result.events == baseline.events)
check(result.registers[1] == 33 && result.events == 1 << 63)
check(result.discarded == 1 && result.coalesced == 1 && bytes[8...].allSatisfy { $0 == 0xaa })
let saved = bytes
rejected { _ = try runPrivateIR([.fill(offset: 0, bytes: 4, value: 0), .signal(bit: 64)], memory: &bytes) }
check(bytes == saved)

let split = try RingLayout(format: .split, size: 8, indirect: true, eventIndex: true)
let packed = try RingLayout(format: .packed, size: 8, eventIndex: true)
check(split.descriptorBytes == 128 && packed.driverBytes == 4)
rejected { _ = try MPSCChannel(capacity: 3) }
let channel = try MPSCChannel(capacity: 4)
check(try channel.push([1,2,3,4,5]) == 4)
check(try channel.push([5]) == 0)
var values = [UInt64](repeating: 0, count: 4)
check(try channel.pop(into: &values) == 4)
check(values == [1,2,3,4])
DispatchQueue.concurrentPerform(iterations: 4) { index in
    do {
        while try channel.push([UInt64(index + 6)]) == 0 {}
    } catch {
        fatalError("producer error \(error)")
    }
}
check(try channel.pop(into: &values) == 4)
check(values.sorted() == [6,7,8,9])

for kind in [DeviceKind.console, .timer, .input, .sensor, .sharedMemory, .gpu] {
    let model = try VirtualDevice(kind)
    check(try model.read(offset: 0, width: .u32) == UInt64((model.device << 16) | model.vendor))
}
let timer = try VirtualDevice(.timer)
rejected { try timer.advance(ticks: 1) }
try timer.start(features: timer.required)
try timer.write(offset: 40, width: .u64, value: 20)
try timer.advance(ticks: 19)
check(timer.pending == 0)
try timer.advance(ticks: 1)
check(try timer.read(offset: 32, width: .u64) == 20 && timer.pending == 4)
try timer.write(offset: 28, width: .u32, value: 4)
check(timer.pending == 0)
let sensor = try VirtualDevice(.sensor)
try sensor.start(features: sensor.required)
try sensor.sample(0x12345678)
check(try sensor.read(offset: 32, width: .u32) == 0x12345678)
check(try sensor.read(offset: 36, width: .u16) == 271)
print("IR=33 MPSC=4 timer=20 sensor=305419896 devices=6")
