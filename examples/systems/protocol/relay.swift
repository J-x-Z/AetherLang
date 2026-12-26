import Foundation
import AP_guest

@main
struct AudioRelay {
    static func main() throws {
        let args = CommandLine.arguments
        precondition(args.count == 3)
        let profile = ap_guest_profile()
        let input = try Data(contentsOf: URL(fileURLWithPath: args[1]))
        let message = try ap_guest_msg_audio_buffer.decoded(Array(input), profile)
        var audio = message.0
        precondition(audio.f_channels == 2 && message.2 == [0,127,128,255,19,0,74,204])
        audio.f_time_ns += 1
        let bytes = try audio.encoded(profile, message.1, tail: message.2)
        try Data(bytes).write(to: URL(fileURLWithPath: args[2]))
    }
}
