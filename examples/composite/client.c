// Link the model generated from pixels.aeth with --functions swizzle,blend --symbol demo.
#include "demo.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
static uint32_t expected(uint32_t x,uint32_t y) {
    uint32_t sum=0;
    for(unsigned j=0;j<4;j++) {
        unsigned from=j==0?2:j==2?0:j;
        uint32_t a=(x>>(8*from))&255u, b=(y>>(8*j))&255u;
        sum|=((a+b)/2)<<(8*j);
    }
    return sum;
}
int main(int argc,char **argv) {
    enum { N=4097 };
    uint32_t pixels[N],other[N];
    int32_t error=0,why=0;
    ACBOptions options={64u<<20,0,0,NULL,NULL};
    if(argc==3) {options.metal_provider=argv[1];options.vulkan_provider=argv[2];}
    ACBSession *s=acb_open(&demo,N,&options,&error);
    if(!s) {fprintf(stderr,"open failed (%d)\n",error);return 1;}
    for(uint32_t i=0;i<N;i++) {pixels[i]=i*0x0103070bu;other[i]=i+0xff10cf00u;}
    int32_t status=acb_run(s,pixels,other,pixels,N);
    int selection=acb_selection(s,&why);
    ACXStats stats={0};
    int detail=acb_stats(s,&stats);
    acb_close(s);
    if(status || detail) {fprintf(stderr,"run failed (%d, %d)\n",status,detail);return 2;}
    for(uint32_t i=0;i<N;i++) if(pixels[i]!=expected(i*0x0103070bu,other[i])) return 3;
    printf("matched=%u selection=%d reason=%d scratch=%" PRIu64 "\n",N,selection,why,stats.scratch_bytes);
    return 0;
}
