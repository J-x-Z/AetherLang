#include "workflow.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#ifdef NDEBUG
#error assertions required
#endif

static void reject(unsigned index,ADXOp op,int status,unsigned at) {
    ADXOp input[OPS];
    ADXPacket out[CAPACITY],orig[CAPACITY];
    ADXResource state[VIEWS];
    memcpy(input,commands,sizeof(input));
    memcpy(state,initial,sizeof(state));
    memset(out,0xa5,sizeof(out));memcpy(orig,out,sizeof(out));
    input[index]=op;
    ADXReport r;
    assert(adx_lower(state,VIEWS,constants,BLOCKS,PIPES,input,OPS,out,CAPACITY,&r)==status);
    assert(r.at==at && !memcmp(out,orig,sizeof(out)) && !memcmp(state,initial,sizeof(state)));
}
int main(void) {
    assert(adx_abi()==1);
    assert(sizeof(ADXPacket)==32 && sizeof(ADXOp)==24);
    ADXResource views[VIEWS];
    ADXPacket out[CAPACITY]={0};
    ADXReport r;
    memcpy(views,initial,sizeof(views));
    assert(!adx_lower(views,VIEWS,constants,BLOCKS,PIPES,commands,OPS,NULL,0,&r));
    assert(r.at==OPS && r.packets==13 && r.dispatches==4 && r.variants==2);
    assert(r.binds==3 && r.elided==2 && r.barriers==3 && r.submits==3);
    assert(!memcmp(views,initial,sizeof(views)));
    assert(adx_lower(views,VIEWS,constants,BLOCKS,PIPES,commands,OPS,out,12,&r)==ADX_SPACE);
    assert(!memcmp(views,initial,sizeof(views)) && !out[0].op);
    assert(!adx_lower(views,VIEWS,constants,BLOCKS,PIPES,commands,OPS,out,CAPACITY,&r));
    assert(views[TEMP].state==ADX_SRV && views[RESULT].state==ADX_SRV && views[FINAL].pending_uav);
    assert(out[0].op==1 && out[0].a==SPECIALIZED && out[1].op==5 && out[1].e==COUNT);
    assert(out[2].op==4 && out[3].op==5 && out[5].op==6 && out[6].a==GENERIC);
    assert(out[10].a==CLAMP && out[11].b==RESULT && out[11].c==RESULT);
    reject(0,(ADXOp){ADX_PSO,0,2,1,32,7},ADX_INVALID,0);
    reject(0,(ADXOp){ADX_PSO,0,3,1,1,7},ADX_FALLBACK,0);
    reject(1,(ADXOp){ADX_CBV,3,0,0,0,0},ADX_BOUNDS,1);
    reject(2,(ADXOp){ADX_READ,0,5,0,0,0},ADX_BOUNDS,2);
    reject(2,(ADXOp){ADX_READ,2,1,0,0,0},ADX_FALLBACK,2);
    reject(5,(ADXOp){ADX_WRITE,0,0,0,0,0},ADX_STATE,6);
    reject(6,(ADXOp){ADX_DISPATCH,GROUPS+1,1,1,0,0},ADX_BOUNDS,6);
    reject(6,(ADXOp){ADX_DISPATCH,GROUPS,2,1,0,0},ADX_FALLBACK,6);
    reject(7,(ADXOp){ADX_FENCE,RESULT,0,0,0,0},ADX_HAZARD,8);
    reject(9,(ADXOp){ADX_TRANSITION,TEMP,ADX_SRV,ADX_UAV,0,0},ADX_STATE,9);
    reject(9,(ADXOp){ADX_TRANSITION,TEMP,ADX_UAV,0x400,0,0},ADX_FALLBACK,9);
    reject(9,(ADXOp){ADX_FENCE,ADX_NONE,0,0,0,0},ADX_STATE,16);
    reject(11,(ADXOp){ADX_CBV,0,0,0,0,0},ADX_STATE,16);
    reject(23,(ADXOp){ADX_NATIVE,4,5,6,7,8},ADX_FALLBACK,23);
    reject(24,(ADXOp){65535,0,0,0,0,0},ADX_FALLBACK,24);
    memcpy(views,initial,sizeof(views));
    views[TEMP].words=COUNT-1;
    assert(adx_lower(views,VIEWS,constants,BLOCKS,PIPES,commands,OPS,out,CAPACITY,&r)==ADX_BOUNDS);
    memcpy(views,initial,sizeof(views));views[TEMP].pending_uav=1;
    assert(adx_lower(views,VIEWS,constants,BLOCKS,PIPES,commands,OPS,out,CAPACITY,&r)==ADX_HAZARD);
    /* The native-only middle list remains intact. Simulate a host state
     * refresh with no changed resources before compiling the next list. */
    ADXOp middle[]={{ADX_NATIVE,91,23,45,0,0}, {ADX_EXECUTE,0,0,0,0,0}};
    uint32_t span;
    memcpy(views,initial,sizeof(views));
    assert(!adx_next(views,VIEWS,constants,BLOCKS,PIPES,commands,OPS,out,CAPACITY,&r,&span));
    assert(span==11 && r.packets==6 && out[5].flags==0 && views[TEMP].state==ADX_SRV);
    ADXResource saved[VIEWS];memcpy(saved,views,sizeof(saved));
    assert(adx_next(views,VIEWS,constants,BLOCKS,PIPES,middle,2,out,CAPACITY,&r,&span)==ADX_FALLBACK);
    assert(span==2 && middle[0].a==91 && !memcmp(views,saved,sizeof(saved)));
    assert(!adx_next(views,VIEWS,constants,BLOCKS,PIPES,commands+11,OPS-11,out,CAPACITY,&r,&span));
    assert(span==8 && r.dispatches==1 && views[RESULT].state==ADX_SRV);
    assert(adx_next(views,VIEWS,constants,BLOCKS,PIPES,commands,10,out,CAPACITY,&r,&span)==ADX_STATE);
    assert(!span);
    puts("DX command states, missing barriers, variant guards, command boundaries and rollback passed");
    return 0;
}
