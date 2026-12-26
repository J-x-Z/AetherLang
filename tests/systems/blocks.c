#define _POSIX_C_SOURCE 200809L
#include <asys_blocks.h>
#include "blocks_fixture.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(x) do { if (!(x)) {fprintf(stderr,"blocks:%d: %s\n",__LINE__,#x); exit(1);} } while (0)
#ifdef AB_SDK_ONLY
#define AOT(id) NULL
enum { MODES=2 };
#else
#define AOT(id) asys_blocks_aot_##id
extern int32_t AOT(words)(ABState *,uint8_t *,uint32_t,uint64_t);
extern int32_t AOT(float)(ABState *,uint8_t *,uint32_t,uint64_t);
extern int32_t AOT(divide)(ABState *,uint8_t *,uint32_t,uint64_t);
enum { MODES=3 };
#endif
static ABProgram *program(const uint8_t *code,uint32_t length) {
    ABProgram *p=NULL;
    CHECK(!asys_blocks_new(code,length,&p,NULL) && p);
    return p;
}
#define NEW(q) program(q,(uint32_t)sizeof(q))
static int run(unsigned mode,ABProgram *p,ABCompiled native,ABState *s,void *data,uint32_t n,uint64_t budget) {
    if (mode==2) {CHECK(native); return native(s,data,n,budget);}
    return asys_blocks_run(p,s,data,n,budget,mode);
}
static uint32_t state32=0x41f2c736u;
static uint32_t random32(void) {state32=1664525u*state32+1013904223u;return state32;}
static uint32_t flags(uint64_t a,uint64_t b,uint64_t result,unsigned width,int is_sub,int logic) {
    uint32_t f=0;
    if (!__builtin_parity((unsigned char)result)) f|=AB_PF;
    if (!result) f|=AB_ZF;
    if (result>>(width-1)) f|=AB_SF;
    if (!logic) {
        if (is_sub ? a<b : result<a) f|=AB_CF;
        if (is_sub ? (a&15)<(b&15) : (a&15)+(b&15)>15) f|=AB_AF;
        __int128 x=width==64 ? (int64_t)a : (int32_t)a;
        __int128 y=width==64 ? (int64_t)b : (int32_t)b;
        __int128 r=is_sub ? x-y : x+y, limit=(__int128)1<<(width-1);
        if (r>=limit || r < -limit) f|=AB_OF;
    }
    return f;
}
static unsigned integer(void) {
    const uint8_t op[]={0x01,0x29,0x39,0x31,0x21,0x09,0x85,0x89};
    const uint64_t edge[]={0,1,15,16,0x7fffffff,0x80000000,0xffffffff,0x100000000,
                           INT64_MAX,UINT64_C(1)<<63,UINT64_MAX-1,UINT64_MAX};
    unsigned cases=0;
    for (unsigned wide=0;wide<2;++wide) for (unsigned j=0;j<sizeof(op);++j) {
        const uint8_t buf[]={0x48,op[j],0xc8,0xc3};
        ABProgram *p=program(buf+!wide,sizeof(buf)-!wide);
        uint64_t mask=wide?UINT64_MAX:UINT32_MAX;
        for (unsigned k=0;k<256;++k) {
            ABState s={0};
            uint64_t x=k<144 ? edge[k/12] : ((uint64_t)random32()<<32)|random32();
            uint64_t y=k<144 ? edge[k%12] : ((uint64_t)random32()<<32)|random32();
            s.r[0]=x;s.r[1]=y;s.flags=AB_OF|AB_CF;s.defined=AB_MASK;
            uint64_t a=x&mask,b=y&mask;
            uint64_t r=(j==0?a+b:j<=2?a-b:j==3?a^b:j==4||j==6?a&b:j==5?a|b:b)&mask;
            uint32_t f=j==7?s.flags:flags(a,b,r,wide?64:32,j==1||j==2,j>=3);
            CHECK(!asys_blocks_run(p,&s,NULL,0,2,k&1));
            CHECK(s.r[0]==((j==2||j==6)?x:r) && s.r[1]==y && s.flags==f);
            CHECK(s.defined==(j>=3 && j!=7 ? AB_MASK^AB_AF : AB_MASK));
            CHECK(s.pc==AB_DONE && s.steps==2);++cases;
        }
        asys_blocks_drop(p);
    }
    const uint8_t mul[]={0x0f,0xaf,0xc1,0xc3};
    ABProgram *p=NEW(mul);
    for (unsigned k=0;k<144;++k) {
        ABState s={0};s.r[0]=edge[k/12];s.r[1]=edge[k%12];
        int64_t r=(int64_t)(int32_t)s.r[0]*(int32_t)s.r[1];
        CHECK(!asys_blocks_run(p,&s,NULL,0,2,k&1));
        CHECK(s.r[0]==(uint32_t)r && s.defined==(AB_OF|AB_CF));
        CHECK(s.flags==(r==(int32_t)r ? 0 : (AB_CF|AB_OF)));++cases;
    }
    asys_blocks_drop(p);
    const uint8_t imm[]={0x48,0xb8,5,0,0,0,0,0,0,1,0x48,0x83,0xc0,0xff,
                         0x48,0x81,0xc0,0xf8,0xff,0xff,0xff,0xc3};
    p=NEW(imm);ABState s={0};
    CHECK(!asys_blocks_run(p,&s,NULL,0,4,0) && s.r[0]==(UINT64_C(1)<<56)-4);
    asys_blocks_drop(p);
    return cases+1;
}
static unsigned conditions(void) {
    for (unsigned cc=0;cc<16;++cc) {
        const uint8_t bytes[]={0x70+cc,1,0xc3,0xc3};
        ABProgram *p=NEW(bytes);
        for (unsigned k=0;k<32;++k) {
            unsigned c=k&1,z=(k>>1)&1,o=(k>>2)&1,s=(k>>3)&1,parity=k>>4;
            unsigned take[]={o,c,z,c||z,s,parity,s!=o,z||(s!=o)};
            ABState state={0};state.defined=AB_MASK;
            state.flags=c*AB_CF+z*AB_ZF+o*AB_OF+s*AB_SF+parity*AB_PF;
            CHECK(asys_blocks_run(p,&state,NULL,0,1,k&1)==AB_YIELD);
            CHECK(state.pc==2+(take[cc/2]^(cc&1)));
        }
        ABState empty={0};CHECK(asys_blocks_run(p,&empty,NULL,0,1,0)==AB_FLAGS);
        CHECK(!empty.pc && !empty.steps);asys_blocks_drop(p);
    }
    return 16*32;
}
static uint32_t native_words(uint32_t *q,unsigned n) {
    uint32_t x=0x12345678;
    for (unsigned i=0;i<n;++i) {q[i]+=x;x^=q[i];}
    return x;
}
static void numeric(ABProgram *p) {
    for (unsigned count=0;count<97;++count) {
        uint32_t reference[99];
        uint8_t memory[MODES][sizeof(reference)+2];
        ABState states[MODES]={0};
        for (unsigned i=0;i<99;++i) reference[i]=random32();
        for (unsigned m=0;m<MODES;++m) {
            memset(memory[m],0xcd,sizeof(memory[m]));memcpy(memory[m]+1,reference,sizeof(reference));
            states[m].r[6]=count;states[m].r[7]=1;
        }
        uint32_t x=native_words(reference,count);
        int status=AB_YIELD;
        for (unsigned k=0;status==AB_YIELD && k<1000;++k) {
            unsigned budget=k?1+random32()%13:0;
            for (unsigned m=0;m<MODES;++m) {
                int rc=run(m,p,AOT(words),&states[m],memory[m],1+count*4,budget);
                if (!m) status=rc;
                CHECK(status==rc && !memcmp(states,states+m,sizeof(ABState)));
                CHECK(!memcmp(memory[0],memory[m],sizeof(memory[m])));
            }
        }
        CHECK(status==0 && states[0].pc==AB_DONE && states[0].steps==4+count*7);
        CHECK(states[0].r[0]==x && states[0].r[7]==1+count*4 && states[0].r[6]==0);
        CHECK(!memcmp(memory[0]+1,reference,sizeof(reference)) && memory[0][0]==0xcd);
        CHECK(memory[0][sizeof(reference)+1]==0xcd);
    }
    for (unsigned m=0;m<MODES;++m) {
        ABState s={0};s.r[6]=2;
        uint32_t q[]={1,2};
        CHECK(run(m,p,AOT(words),&s,q,4,100)==AB_MEMORY);
        CHECK(s.pc==9 && s.steps==10 && s.fault_address==4 && s.fault_size==4);
        CHECK(q[0]==0x12345679 && q[1]==2);
        CHECK(run(m,p,AOT(words),&s,q,8,100)==0);
        CHECK(!s.fault_size && q[1]==3 && s.steps==18);
        s.pc=1;
        CHECK(run(m,p,AOT(words),&s,q,8,1)==AB_TARGET && s.pc==1 && s.steps==18);
        s.pc=0;s.steps=UINT64_MAX;
        CHECK(run(m,p,AOT(words),&s,q,8,1)==AB_LIMIT && s.pc==0 && s.steps==UINT64_MAX);
    }
}
static void division(void) {
    ABProgram *p=NEW(code_divide);
    for (unsigned m=0;m<MODES;++m) {
        for (unsigned k=0;k<6;++k) {
            ABState s={0};
            s.r[0]=k==2 ? 1 : 123;s.r[1]=k==0?0:7;s.r[2]=k==1?7:0;
            s.r[7]=k==4 ? 1 : 0;
            uint32_t storage=99;
            int status=run(m,p,AOT(divide),&s,&storage,4,17);
            if (k<2) {
                CHECK(status==(k?AB_OVERFLOW:AB_ZERO) && !s.steps && !s.pc);
                CHECK(s.r[0]==123 && s.r[2]==(k==1?7:0) && storage==99);
            } else if (k==2) {
                CHECK(status==AB_TRAP && s.pc==9 && s.r[0]==0 && s.r[2]==1 && s.steps==3);
            } else if (k==4) {
                CHECK(status==AB_MEMORY && s.pc==6 && storage==99 && s.steps==3);
            } else CHECK(!status && storage==17 && s.r[2]==4 && s.steps==5);
        }
    }
    asys_blocks_drop(p);
}
static void floats(void) {
    ABProgram *p=NEW(code_float);
    for (unsigned trial=0;trial<97;++trial) {
        float input[13]={0},expect[13];
        for (unsigned i=0;i<8;++i) input[i]=(float)(int32_t)random32()*0x1.005p-29f;
        memcpy(expect,input,sizeof(input));
        for (unsigned i=0;i<4;++i) {
            volatile float product=input[i]*input[i+4];
            expect[i+8]=product+input[i+4];
        }
        expect[8]-=input[4];expect[12]=input[4];
        for (unsigned m=0;m<MODES;++m) {
            ABState s={0};float data[13];
            memcpy(data,input,sizeof(data));
            CHECK(!run(m,p,AOT(float),&s,data,sizeof(data),8));
            CHECK(!memcmp(data,expect,sizeof(data)) && !memcmp(s.x,expect+8,16) && s.steps==8);
        }
    }
    for (unsigned m=0;m<MODES;++m) {
        ABState s={0};float values[13]={1,2,3,4,3,2,1,INFINITY};
        CHECK(run(m,p,AOT(float),&s,values,sizeof(values),8)==AB_FLOAT);
        CHECK(s.pc==7 && s.steps==2 && !memcmp(s.x,values,16));
        s=(ABState){0};values[7]=0x1.fffffep127f;
        CHECK(run(m,p,AOT(float),&s,values,sizeof(values),8)==AB_FLOAT && s.pc==7);
        CHECK(!memcmp(s.x,values,16));s=(ABState){0};values[7]=1;
        CHECK(run(m,p,AOT(float),&s,values,47,8)==AB_MEMORY && s.pc==17 && s.steps==5);
        CHECK(s.fault_address==32 && s.fault_size==16 && !values[8] && !values[11]);
    }
    asys_blocks_drop(p);
    const uint8_t ops[]={0x66,0x0f,0xfe,0xc1,0x66,0x0f,0xfa,0xc2,0xc3};
    p=NEW(ops);
    for (unsigned k=0;k<64;++k) {
        ABState s={0};uint32_t words[12],out[4];
        for (unsigned i=0;i<12;++i) words[i]=random32();
        memcpy(s.x,words,sizeof(words));
        CHECK(!asys_blocks_run(p,&s,NULL,0,3,k&1));memcpy(out,s.x,sizeof(out));
        for (unsigned i=0;i<4;++i) CHECK(out[i]==words[i]+words[i+4]-words[i+8]);
    }
    asys_blocks_drop(p);
}
static void invalid(void) {
    const uint8_t bad[][8]={{0x90,0xc3},{0x48},{0xeb,0xff},{0xeb,0x1e},{0x0f,0x10},
                            {0x8b,0x04,0xc3},{0x48,0xb8,0x00},{0x75,0xfe},{0xf3,0x89,0xc1,0xc3}};
    const unsigned n[]={2,1,2,2,2,3,3,2,4};
    for (unsigned i=0;i<sizeof(n)/sizeof(n[0]);++i) {
        ABProgram *p=(ABProgram*)(uintptr_t)1;
        uint32_t pc=UINT32_MAX;
        CHECK(asys_blocks_new(bad[i],n[i],&p,&pc)==((i==2||i==3||i==7)?AB_TARGET:AB_DECODE));
        CHECK(p==(ABProgram*)(uintptr_t)1 && !pc);
    }
    const uint8_t branch[]={0xeb,0xfe};ABProgram *p=NEW(branch);ABState s={0};
    CHECK(asys_blocks_run(p,&s,NULL,0,500,1)==AB_YIELD && s.pc==0 && s.steps==500);
    CHECK(asys_blocks_run(p,&s,NULL,0,0,2)==AB_INVALID);
    CHECK(asys_blocks_run(p,&s,NULL,1,0,1)==AB_INVALID);
    asys_blocks_drop(p);
    uint8_t too_large[513]={0};
    CHECK(asys_blocks_new(too_large,sizeof(too_large),&p,NULL)==AB_LIMIT);
    const uint8_t offsets[]={0x48,0x8b,0x47,0xf8,0x48,0x89,0x46,0x01,0xc3};
    p=NEW(offsets);
    uint8_t bytes[17]={1,2,3,4,5,6,7,8};
    s=(ABState){0};s.r[7]=7;
    CHECK(asys_blocks_run(p,&s,bytes,sizeof(bytes),3,0)==AB_MEMORY && s.pc==0 && !s.steps);
    s.r[7]=8;s.r[6]=UINT64_MAX;
    CHECK(asys_blocks_run(p,&s,bytes,sizeof(bytes),3,1)==AB_MEMORY && s.pc==4 && s.steps==1);
    CHECK(s.r[0]==UINT64_C(0x0807060504030201) && s.fault_address==0);
    s.r[6]=8;CHECK(!asys_blocks_run(p,&s,bytes,sizeof(bytes),3,1));
    CHECK(!memcmp(bytes,bytes+9,8));
    asys_blocks_drop(p);
}
static void eviction(void) {
    uint8_t stream[37];
    for (int i=0; i<18; ++i) {stream[2*i]=0xeb;stream[2*i+1]=0;}
    stream[36]=0xc3;
    ABProgram *p=NEW(stream);memset(stream,0,sizeof(stream));
    for (int i=0; i<5; ++i) {
        ABState s={0};CHECK(!asys_blocks_run(p,&s,NULL,0,19,1) && s.steps==19);
    }
    ABStats t;CHECK(!asys_blocks_stats(p,&t));
    CHECK(t.blocks==19 && t.edges==18 && t.evictions && t.interpreted+t.cached==95);
    CHECK(!asys_blocks_reset(p) && !asys_blocks_stats(p,&t) && !t.hits && !t.translations && !t.cached);
    asys_blocks_drop(p);
}
static uint64_t now(void) {
    struct timespec t;
    CHECK(!clock_gettime(CLOCK_MONOTONIC,&t));
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static void bench(ABProgram *p,const char *path) {
    FILE *f=fopen(path,"wx");CHECK(f);
    fprintf(f,"trial,mode,words,rounds,guest_steps,elapsed_ns,checksum,interpreted,cached,hits,translations\n");
    const char *names[]={"interpreter","cached","aot","native"};
    enum { N=8191, REPEAT=6 };
    uint32_t q[N],expected[N];
    for (unsigned trial=0; trial<10; ++trial) {
        for (unsigned i=0;i<N;++i) expected[i]=i*2654435761u+trial;
        uint32_t reference=0;
        for (unsigned r=0;r<REPEAT;++r) reference+=native_words(expected,N);
        for (unsigned j=0;j<MODES+1;++j) {
            unsigned mode=(trial+j)%(MODES+1);
            if (mode==MODES) mode=3;
            for (unsigned i=0;i<N;++i) q[i]=i*2654435761u+trial;
            uint32_t sum=0;uint64_t steps=0;
            CHECK(!asys_blocks_reset(p));
            uint64_t start=now();
            if (mode==3) {
                for (unsigned r=0;r<REPEAT;++r) sum+=native_words(q,N);
            } else {
                for (unsigned r=0;r<REPEAT;++r) {
                    ABState s={0};s.r[6]=N;
                    CHECK(run(mode,p,AOT(words),&s,q,sizeof(q),N*7+4)==0);
                    sum+=(uint32_t)s.r[0];steps+=s.steps;
                }
            }
            uint64_t elapsed=now()-start;
            CHECK(sum==reference && !memcmp(q,expected,sizeof(q)) && elapsed);
            ABStats stats;CHECK(!asys_blocks_stats(p,&stats));
            if (mode<3) CHECK(steps==REPEAT*(N*7+4));
            if (mode==1) CHECK(stats.hits && stats.translations==3 && stats.cached>stats.interpreted);
            if (mode<2) CHECK(stats.interpreted+stats.cached==steps);
            if (trial) fprintf(f,"%u,%s,%u,%u,%llu,%llu,%u,%llu,%llu,%llu,%llu\n",
                trial,names[mode],N,REPEAT,(unsigned long long)steps,(unsigned long long)elapsed,sum,
                (unsigned long long)stats.interpreted,(unsigned long long)stats.cached,
                (unsigned long long)stats.hits,(unsigned long long)stats.translations);
        }
    }
    CHECK(!fclose(f));
}
int main(int argc,char **argv) {
    CHECK(argc==2 && asys_blocks_abi()==1 && sizeof(ABState)==224);
    unsigned arithmetic=integer(),jcc=conditions();
    invalid();eviction();division();floats();
    ABProgram *p=NEW(code_words);
    ABOp decoded;ABBlock block;
    CHECK(asys_blocks_instruction(p,1,&decoded)==AB_TARGET);
    CHECK(!asys_blocks_instruction(p,24,&decoded) && decoded.op==AB_JCC && decoded.target==9);
    CHECK(!asys_blocks_block(p,1,&block) && block.start==9 && block.end==26 && block.count==7);
    numeric(p);bench(p,argv[1]);
    uint32_t q[1021],hash=0,xhash=0;
    for (unsigned i=0;i<1021;++i) q[i]=i*2654435761u+23;
    ABState s={0};s.r[6]=1021;
    CHECK(!asys_blocks_run(p,&s,(uint8_t*)q,sizeof(q),10000,1));
    for (unsigned i=0;i<1021;++i) hash=hash*31+q[i];
    asys_blocks_drop(p);
    float x[13]={-7.5f,0.25f,2.0f,-3.25f,0.75f,4.25f,-5.5f,-0.5f};
    ABState vec={0};p=NEW(code_float);
    CHECK(!asys_blocks_run(p,&vec,(uint8_t*)x,sizeof(x),8,1));
    for (unsigned i=0;i<13;++i) {uint32_t u;memcpy(&u,x+i,4);xhash=xhash*31+u;}
    asys_blocks_drop(p);
    printf("{\"modes\":%u,\"integer\":%u,\"jcc\":%u,\"resumes\":97,\"vectors\":97,"
           "\"feedback\":%u,\"hash\":%u,\"float_hash\":%u}\n",
           MODES,arithmetic,jcc,(uint32_t)s.r[0],hash,xhash);
}
