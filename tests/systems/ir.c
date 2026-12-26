#include "asys_region.h"
#include <assert.h>
#include <inttypes.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>

static uint64_t rng=0xa614ce13379;
static uint32_t next(void){
    rng^=rng<<13; rng^=rng>>7; rng^=rng<<17;
    return (uint32_t)rng;
}
static void fields(void) {
    _Alignas(16) uint8_t store[32], copy[32], expected[32];
    for(unsigned i=0;i<4096;i++){
        uint32_t w=1u<<(i%4), bits=1+next()%(8*w);
        ASField f={next()%15,w,1,next()%(w*8-bits+1),bits,next()%2,next()%2};
        for(unsigned j=0;j<32;j++) store[j]=(uint8_t)next();
        memcpy(copy,store,32);memcpy(expected,store,32);
        uint64_t mask=UINT64_MAX>>(64-bits);
        uint64_t val=(((uint64_t)next()<<32)|next())&mask, got=0;
        if(f.is_signed && val>(mask>>1)) val|=~mask;
        for(uint32_t j=0;j<bits;j++){
            unsigned n=f.shift+j;
            unsigned at=(unsigned)f.offset+(f.endian?w-1-n/8:n/8);
            uint8_t bit=1u<<(n%8);
            if((val>>j)&1) expected[at]|=bit; else expected[at]&=~bit;
        }
        assert(!asys_field_write(&f,store,32,val));
        assert(!memcmp(store,expected,32));
        assert(!asys_field_read(&f,store,32,&got) && got==val);
        assert(asys_field_write(&f,copy,f.offset+w-1,val)==AS_RANGE);
        if(bits<64) assert(asys_field_write(&f,store,32,UINT64_C(1)<<bits)==AS_RANGE);
        assert(!memcmp(store,expected,32));
    }
    ASField bad={1,8,4,0,64,0,0};
    assert(asys_field_write(&bad,store,32,0)==AS_ALIGN);
    bad.align=1;bad.shift=1;
    assert(asys_field_write(&bad,store,32,0)==AS_INVALID);
    bad.shift=0;bad.offset=UINT64_MAX;
    assert(asys_field_write(&bad,store,32,0)==AS_RANGE);
}
static void layout(void){
    ASPart v[]={{9,0,1,0},{10,AS_AUTO_OFFSET,8,0},{4,AS_AUTO_OFFSET,4,AS_CACHE_LINE},
                {4097,AS_AUTO_OFFSET,4,AS_HOST_PAGE}};
    ASPlacement p[4];
    ASLayout s;
    assert(!asys_layout(v,4,16384,4096,128,32768,p,&s));
    assert(s.used==32768 && s.padding==32768-4120 && s.host_bytes==32768 && s.guest_bytes==32768);
    assert(s.shared_lines==1 && s.shared_host_pages==2);
    assert(p[1].offset==16 && p[2].offset==128 && p[2].charge==128 && p[3].offset==16384);
    assert(p[3].guest_bytes==8192 && p[3].host_bytes==16384);
    p[0].offset=990;s.used=780;
    assert(asys_layout(v,4,16384,4096,128,32767,p,&s)==AS_LIMIT);
    assert(p[0].offset==990 && s.used==780);
    v[3].offset=4;
    assert(asys_layout(v,4,16384,4096,128,0,p,&s)==AS_RANGE);
    v[3].offset=UINT64_MAX-16383;
    assert(asys_layout(v,4,16384,4096,128,0,p,&s)==AS_RANGE);
    v[3].offset=16383;
    assert(asys_layout(v,4,16384,4096,128,0,p,&s)==AS_ALIGN);
    assert(asys_layout(v,4,123,4096,128,0,p,&s)==AS_INVALID);
}
#define OP(K,B,A,W,V,O,R) {A,V,AS_##K,B,W,O,R,0}
static ASResult effects(unsigned opt, uint32_t *words) {
    ASBinding b[]={{(uint8_t *)words,32,AS_PRIVATE,3},{(uint8_t *)(words+8),8,AS_MMIO,3},
                   {(uint8_t *)(words+10),8,AS_SHARED,3},{(uint8_t *)(words+12),16,AS_DMA,1}};
    ASOp ops[]={OP(STORE,0,0,4,17,0,0), OP(STORE,0,0,4,33,0,0), OP(LOAD,0,0,4,0,0,1),
        OP(FILL,0,4,3,21,0,0),OP(FILL,0,7,5,21,0,0),
        OP(STORE,1,0,4,19,0,0),OP(STORE,1,0,4,37,0,0),OP(LOAD,1,0,4,0,0,2),
        OP(ASTORE,2,0,4,0xffffffffu,AS_RELEASE,0),OP(ADD,2,0,4,2,AS_ACQ_REL,3),
        OP(ALOAD,2,0,4,0,AS_ACQUIRE,4),OP(FENCE,0,0,0,0,AS_SEQ_CST,0),
        OP(SIGNAL,0,0,0,63,0,0),OP(SIGNAL,0,0,0,63,0,0),OP(LOAD,3,1,2,0,0,5)};
    ASResult r={0};
    size_t n=sizeof ops/sizeof *ops;
    ASOp ok=ops[n-1];
    ops[n-1].opcode=AS_STORE;
    assert(asys_execute(b,4,ops,n,opt,&r)==AS_PERMISSION);
    assert(!words[0] && !words[8] && !r.executed);
    ops[n-1]=ok;ops[8].order=AS_ACQUIRE;
    assert(asys_execute(b,4,ops,n,opt,&r)==AS_INVALID);
    ops[8].order=AS_RELEASE;ops[7].offset=1;
    assert(asys_execute(b,4,ops,n,opt,&r)==AS_ALIGN);
    ops[7].offset=0;
    assert(!asys_execute(b,4,ops,n,opt,&r));
    assert(r.registers[1]==33 && r.registers[2]==37 && r.registers[3]==UINT32_MAX && r.registers[4]==1);
    assert(r.events==(UINT64_C(1)<<63) && words[10]==1 && r.observed==10);
    assert(r.discarded==opt && r.coalesced==opt && r.executed==n-opt*2);
    return r;
}
static void pressure(void){
    ASWindow w={64<<20,50<<20,58<<20,8<<20,16384,1};
    ASRequest q={51412992,0,8<<20,1,0};
    ASDecision d;
    assert(!asys_admit(&w,&q,&d) && d.action==AS_OVERLAP && d.projected==59801600 && d.extra==7372800);
    q.request--;
    assert(!asys_admit(&w,&q,&d) && d.action==AS_PRESSURE);
    q.request++;q.eligible=0;
    assert(!asys_admit(&w,&q,&d) && d.action==AS_PRESSURE);
    q.eligible=1;q.overlapping=1;
    assert(!asys_admit(&w,&q,&d) && d.action==AS_PRESSURE);
    q.reserved=8<<20;
    assert(!asys_admit(&w,&q,&d) && d.action==AS_WINDOW_FULL);
    q.reserved=1;
    assert(asys_admit(&w,&q,&d)==AS_ALIGN);
    q.reserved=0;q.request=UINT64_MAX;
    assert(asys_admit(&w,&q,&d)==AS_RANGE);
}
int main(void) {
    assert(asys_abi()==1 && asys_region_abi()==1);
    fields();layout();pressure();
    uint32_t words[2][16]={{0}};
    ASResult a=effects(0,words[0]),b=effects(1,words[1]);
    assert(!memcmp(words[0],words[1],sizeof words[0]));
    assert(!memcmp(a.registers,b.registers,sizeof a.registers));
    puts("{\"fields\":4096,\"ops\":15,\"optimized\":13,\"visible\":10,\"budget\":59801600}");
}
