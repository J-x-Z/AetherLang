#include "protocol.hpp"
#include <array>
#include <fstream>
int main(int argc,char **argv) {
    if (argc!=3) return 2;
    using Codec=ap_guest::audio_buffer_codec;
    const auto profile=ap_guest::profile();
    Codec::value_type audio{};
    std::array<uint8_t,512> src{},dst{};
    std::ifstream in(argv[1],std::ios::binary);
    if (!in) return 3;
    in.read(reinterpret_cast<char *>(src.data()),src.size());
    if (!in.eof() || in.bad()) return 4;
    APFrame f{};
    if (Codec::decode(profile,src.data(),static_cast<uint32_t>(in.gcount()),audio,f)) return 5;
    if (f.tail_bytes!=8 || f.tail[2]!=128 || audio.f_sample_rate!=48000) return 6;
    ++audio.f_time_ns;
    uint32_t n=0;
    if (Codec::encode(profile,f.meta,audio,f.tail,f.tail_bytes,dst.data(),dst.size(),n)) return 7;
    std::ofstream out(argv[2],std::ios::binary);
    out.write(reinterpret_cast<const char *>(dst.data()),n);
    out.close();
    return out.fail();
}
