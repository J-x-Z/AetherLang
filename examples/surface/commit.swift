import AP_surface
import Foundation

@main
struct CommitExample {
    static func main() throws {
        let profile = ap_surface_profile()
        for path in CommandLine.arguments.dropFirst() {
            let bytes = try Data(contentsOf: URL(fileURLWithPath: path))
            let (v, meta, tail) = try ap_surface_msg_commit.decoded(Array(bytes), profile)
            precondition(v.f_session == bytes[56..<64].reversed().reduce(UInt64(0), { ($0 << 8) | UInt64($1) }) && tail.count == Int(v.f_damage_count)*16)
            let out = try v.encoded(profile, meta, tail: tail)
            precondition(out.elementsEqual(bytes))
        }
    }
}
