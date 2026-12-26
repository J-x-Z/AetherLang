#if canImport(Darwin)
import Darwin
#else
import Glibc
#endif
#if REFERENCE
func aq_version() -> UInt32 { 1 }
func aq_step(_ x: UInt32, _ op: UInt32) -> UInt32 {
    ((x << 11) | (x >> 21)) &* 1664525 &+ 1013904223
}
func aq_transform(_ p: UnsafeMutablePointer<UInt32>?, _ n: UInt32, _ salt: UInt32) {
    let words = UnsafeMutableBufferPointer(start: p, count: Int(n))
    for i in words.indices {
        words[i] = (words[i] ^ salt).byteSwapped &+ UInt32(i) &* 33
    }
}
#else
import QueueKit
#endif
func now() -> UInt64 {
    var t = timespec()
    precondition(clock_gettime(CLOCK_MONOTONIC, &t) == 0)
    return UInt64(t.tv_sec) &* 1000000000 &+ UInt64(t.tv_nsec)
}
precondition(aq_version() == 1)
let args = CommandLine.arguments
let seed: UInt32 = args.count > 1 ? UInt32(args[1])! : 23
let count: UInt32 = args.count > 2 ? UInt32(args[2])! : 250000
let rounds: UInt32 = args.count > 3 ? UInt32(args[3])! : 128
var q = (0..<8191).map { seed ^ (UInt32($0) &* 2654435761) }
var x = seed
let t0 = now()
for i in 0..<count { x = aq_step(x ^ i, 17) }
let t1 = now()
q.withUnsafeMutableBufferPointer { words in
    for r in 0..<rounds { aq_transform(words.baseAddress, UInt32(words.count), seed &+ r) }
}
let t2 = now()
let hash = q.reduce(UInt32(0)) { $0 &* 31 &+ $1 }
print(71017, x, hash, t1-t0, t2-t1)
