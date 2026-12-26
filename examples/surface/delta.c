/* Acknowledged, lossless updates over an in-process packet handoff. */
#include "adelta.h"
#include <stdio.h>
#include <string.h>

int main(void) {
    uint32_t pixels[64*32] = {0};
    ADeltaView image = {pixels,64*32,0,0,0,64}, decoded;
    ADeltaConfig cfg = {1,42,1,1024*1024,64,32,0,ADELTA_EDITOR,0,0,ADELTA_TX,1};
    ADelta *tx = NULL, *rx = NULL;
    int result = 1;
    if (adelta_new(&cfg,&tx)) goto done;
    cfg.role=ADELTA_RX;
    if (adelta_new(&cfg,&rx)) goto done;
    for (uint64_t i=1;i<=3;i++) {
        ADeltaFrame frame={i,0,0};
        ADeltaPacket packet;
        ADeltaStats stats;
        if (i==2) pixels[123]=0xff00ff00;
        if (adelta_encode(tx,&frame,&image,NULL,0,&packet,&stats)) goto done;
        int accepted=adelta_decode(rx,&packet,NULL,NULL)==ADELTA_OK;
        if (adelta_finish(tx,i,accepted) || !accepted) goto done;
        if (adelta_view(rx,&decoded) || memcmp(decoded.pixels,pixels,sizeof pixels)) goto done;
        printf("mode=%u bytes=%llu\n",stats.mode,(unsigned long long)stats.wire_bytes);
    }
    result=0;
done:
    adelta_drop(rx);
    adelta_drop(tx);
    return result;
}
