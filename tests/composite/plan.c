/* Standalone ABI and explanation example. The numbers are modeled costs. */
#include "ac_plan.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

_Static_assert(sizeof(ACPConfig)==120 && sizeof(ACPNode)==24 && sizeof(ACPCandidate)==72 &&
               sizeof(ACPTransfer)==24 && sizeof(ACPChoice)==40 && sizeof(ACPResult)==80, "ABI 1");
int main(void) {
    assert(acp_abi()==1);
    ACPConfig cfg={0};
    ACPNode v[]={{ACP_X,ACP_X,0,0,1024},{0,ACP_Y,0,0,1024}};
    ACPCandidate options[]={
        {0,1,ACP_CPU,7,0,1,0,1,30,10,0,0,0},
        {0,2,ACP_METAL,3,0,1,0,1,5,20,0,0,0},
        {1,1,ACP_CPU,7,0,1,0,1,30,10,0,0,0},
        {1,2,ACP_METAL,3,0,1,0,1,5,20,0,0,0},
        {0,3,ACP_METAL,1,0,1,0,2,1,10,0,0,0}
    };
    ACPTransfer transfer[9]={0};
    for (unsigned i=0;i<9;++i) transfer[i].fixed_ns=10;
    ACPChoice out[2];
    ACPResult r;
    assert(acp_filter(&cfg,v,2,options+4)==ACP_UNVERIFIED);
    assert(acp_plan(&cfg,v,2,options,5,transfer,NULL,out,&r)==ACP_OK);
    assert(r.rejected==1 && r.cost==40 && r.transfers==3 && r.peak==3092);
    assert(out[0].id==2 && out[1].id==2 && out[1].finish_ns==30);
    char text[1024];
    assert(acp_explain(&r,out,2,text,5)==ACP_BUFFER && !text[0]);
    int length=acp_explain(&r,out,2,text,sizeof text);
    assert(length>0 && strlen(text)==(size_t)length && strstr(text,"Metal"));
    fputs(text,stdout);
    cfg.memory_limit=2000;
    ACPResult saved=r;
    assert(acp_plan(&cfg,v,2,options,5,transfer,NULL,out,&r)==ACP_NO_PLAN);
    assert(!memcmp(&saved,&r,sizeof r));
    return 0;
}
