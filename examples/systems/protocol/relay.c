// One output path seeds the chain. Two paths decode, advance by 1 ns and encode.
#include "protocol.h"
#include <stdio.h>
#include <string.h>
static const uint8_t samples[8]={0,127,128,255,19,0,74,204};

int main(int argc,char **argv) {
    if (argc!=2 && argc!=3) return 2;
    APProfile profile=ap_guest_profile();
    APMeta meta={UINT64_C(0x1122334455667788),0,AP_FINAL,0};
    ap_guest_msg_audio_buffer audio={ap_handle(7,9),UINT64_C(4294967296),48000,2,1,2};
    uint8_t input[512],output[512];
    const uint8_t *payload=samples;
    uint32_t n=0;
    if (argc==3) {
        FILE *f=fopen(argv[1],"rb");
        if (!f) return 3;
        size_t len=fread(input,1,sizeof input,f);
        if (fclose(f) || len==sizeof input) return 4;
        APFrame decoded;
        if (ap_guest_decode_audio_buffer(&profile,input,(uint32_t)len,&audio,&decoded)) return 5;
        if (decoded.tail_bytes!=sizeof samples || memcmp(decoded.tail,samples,sizeof samples) ||
            audio.f_track!=ap_handle(7,9) || audio.f_channels!=2 || audio.f_frames!=2) return 6;
        meta=decoded.meta;
        payload=decoded.tail;
        ++audio.f_time_ns;
    }
    if (ap_guest_encode_audio_buffer(&profile,&meta,&audio,payload,sizeof samples,output,sizeof output,&n)) return 7;
    FILE *f=fopen(argv[argc-1],"wb");
    if (!f) return 8;
    size_t written=fwrite(output,1,n,f);
    return fclose(f)!=0 || written!=n;
}
