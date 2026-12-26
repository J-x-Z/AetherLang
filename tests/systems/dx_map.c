#include "workflow.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int32_t aether_map_v1(uint32_t **buffers,uint32_t *lengths,uint32_t count,uint32_t start,uint32_t lanes);
static uint32_t input[WORDS],bg[WORDS],dst[WORDS];

int main(int argc,char **argv) {
    assert(argc==2);
    int mode=atoi(argv[1]);
    uint32_t params[32]={0};
    uint32_t *data[]={params,input,bg,dst};
    uint32_t lengths[]={32,WORDS,WORDS,WORDS};
    uint32_t sizes[]={0,1,7,63,64,65,255,323,COUNT};
    for (unsigned k=0;k<sizeof(sizes)/sizeof(*sizes);k++) {
        uint32_t n=sizes[k];
        params[0]=n;
        params[1]=mode==1?3:0x84821049u+k;
        params[2]=0xffabdc00u^k;params[3]=0xef77aaaau;
        for (unsigned j=0;j<WORDS;j++) {
            input[j]=0x7edccbc3u*(j+k);bg[j]=0xffaaba37u*(j-k);dst[j]=0xa51d1234u;
        }
        assert(!aether_map_v1(data,lengths,4,0,((n+63)/64)*64));
        for (unsigned j=0;j<WORDS;j++) {
            uint32_t v=0xa51d1234u;
            if (j<n) {
                if (mode==2) v=clamp_pixel(input[j],params[1]);
                else if (mode==3) v=((input[j]^0xffffffffu)+(bg[j]<<3))%13u;
                else v=mix_pixel(input[j],bg[j],params,j);
            }
            assert(dst[j]==v);
        }
    }
    lengths[1]=COUNT-1;
    assert(aether_map_v1(data,lengths,4,0,COUNT)==5);
    if (mode==1) {
        lengths[1]=WORDS;
        params[1]=4;
        memset(dst,0,sizeof(dst));
        assert(aether_map_v1(data,lengths,4,0,COUNT)==5);
        for (unsigned i=0;i<WORDS;i++) assert(!dst[i]);
    }
    printf("mode=%d lengths=9 bounds=checked\n",mode);
    return 0;
}
