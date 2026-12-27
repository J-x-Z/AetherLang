// Freestanding wasm32. All pointers exposed to the embedder are offsets.
#include "abi.h"
#include <stddef.h>
_Static_assert(sizeof(WebRequest)==56, "AW1 layout");
#define EXPORT(n) __attribute__((export_name(#n))) uint32_t n
#define ALIGN(n) (((n)+15u)&~15u)
#define PAGE 65536u
extern unsigned char __heap_base;
static uint32_t end, ceiling, high, live, ticket, last, phase, error;
static WebRequest request;
enum { NEW, IDLE, STAGED, RUNNING, READY, CLOSED };

void *memset(void *d,int v,size_t n) {
    unsigned char *out=d;
    size_t i=0;
#ifndef __wasm_simd128__
    // MVP has unaligned i64 loads/stores but no bulk memory operations.
    // Use inline copies to keep byte alignment and avoid libc recursion.
    uint64_t word=(unsigned char)v*UINT64_C(0x0101010101010101);
    for(;n-i>=8;i+=8)__builtin_memcpy_inline(out+i,&word,8);
#endif
    for(;i<n;i++)out[i]=(unsigned char)v;
    return d;
}
static void *copy_forward(void *d,const void *s,size_t n) {
    unsigned char *out=d;
    const unsigned char *in=s;
    size_t i=0;
#ifndef __wasm_simd128__
    for(;n-i>=8;i+=8) {
        // memmove also uses this path when the destination precedes the
        // source. Read the entire word before writing overlapping bytes.
        uint64_t word;
        __builtin_memcpy_inline(&word,in+i,8);
        __builtin_memcpy_inline(out+i,&word,8);
    }
#endif
    for(;i<n;i++)out[i]=in[i];
    return d;
}
void *memcpy(void *d,const void *s,size_t n) {
    return copy_forward(d,s,n);
}
void *memmove(void *d,const void *s,size_t n) {
    if ((uintptr_t)d<=(uintptr_t)s) return copy_forward(d,s,n);
    unsigned char *out=d;
    const unsigned char *in=s;
    while(n) {n--;out[n]=in[n];}
    return d;
}
int memcmp(const void *x,const void *y,size_t n) {
    const unsigned char *a=x,*b=y;
    for(size_t i=0;i<n;i++) if(a[i]!=b[i])return (int)a[i]-b[i];
    return 0;
}
size_t strlen(const char *s){size_t n=0;while(s[n])n++;return n;}
int strncmp(const char *x,const char *y,size_t n){
    const unsigned char *a=(const unsigned char *)x,*b=(const unsigned char *)y;
    for(size_t i=0;i<n;i++) if(a[i]!=b[i]||!a[i])return (int)a[i]-b[i];
    return 0;
}
int strcmp(const char *x,const char *y){return strncmp(x,y,SIZE_MAX);}
double sqrt(double x){return __builtin_sqrt(x);}
double fabs(double x){return __builtin_fabs(x);}
double floor(double x){return __builtin_floor(x);}
double ceil(double x){return __builtin_ceil(x);}

// The freestanding target has IEEE binary64 but no libc or floating-point
// status flags. Preserve the sign of an equal target (including -0), and
// take one representable step even across zero, subnormals and infinity.
double nextafter(double x,double toward) {
    if (x!=x || toward!=toward) return x+toward;
    if (x==toward) return toward;
    union { double value; uint64_t bits; } u={.value=x};
    if (x==0) u.bits=(toward<0 ? UINT64_C(1)<<63 : 0) | 1;
    else if ((toward>x)==(x>0)) u.bits++;
    else u.bits--;
    return u.value;
}

// Adjacent blocks coalesce in both directions. The free list contains
// offsets into linear memory and stays valid across memory.grow.
typedef struct Block {uint32_t size,back;struct Block *next,*prev;} Block;
static Block *holes, *tail;
#define BUSY 1u
#define SIZE(b) ((b)->size&~15u)
static void unlink_hole(Block *b) {
    if(b->prev)b->prev->next=b->next;
    else holes=b->next;
    if(b->next)b->next->prev=b->prev;
}
static void insert_hole(Block *b){
    b->next=holes;b->prev=0;if(holes)holes->prev=b;holes=b;
}
static Block *following(Block *b){return (Block *)((uint8_t*)b+SIZE(b));}
void *malloc(size_t n){
    if(!ceiling || n>ceiling-32u)return NULL;
    uint32_t size=ALIGN(n?n:1)+16;
    Block *b=holes;
    while(b && b->size<size)b=b->next;
    if(b){
        unlink_hole(b);
        if(b->size>=size+32){
            uint32_t remaining=b->size-size;
            b->size=size;
            Block *rest=following(b);
            rest->size=remaining;rest->back=size;
            following(rest)->back=remaining;
            insert_hole(rest);
        }
    }else{
        if(size>ceiling-end)return NULL;
        uint32_t goal=end+size, pages=(goal+PAGE-1)/PAGE;
        size_t old=__builtin_wasm_memory_size(0);
        if (pages>old && __builtin_wasm_memory_grow(0,pages-old)==(size_t)-1)return NULL;
        b=(Block*)(uintptr_t)end;
        b->back=tail?SIZE(tail):0;
        b->size=size;
        end=goal;tail=b;
        if(end>high)high=end;
    }
    live+=b->size;b->size|=BUSY;return b+1;
}
void free(void *p){
    if(!p)return;
    uintptr_t pos=(uintptr_t)p;
    if((pos&15u) || pos<ALIGN((uintptr_t)&__heap_base)+16u || pos>=end)__builtin_trap();
    Block *b=(Block*)p-1;
    if(!(b->size&BUSY)||SIZE(b)<32 || SIZE(b)>end-(uintptr_t)b)__builtin_trap();
    b->size=SIZE(b);live-=b->size;
    if(b->back){
        Block *before=(Block*)((uint8_t*)b-b->back);
        if(!(before->size&BUSY)){
            unlink_hole(before);before->size+=b->size;b=before;
        }
    }
    if((uintptr_t)following(b)==end) {
        end=(uintptr_t)b;
        tail=b->back?(Block*)((uint8_t*)b-b->back):NULL;
        return;
    }
    Block *after=following(b);
    if(!(after->size&BUSY)){
        unlink_hole(after);b->size+=after->size;
    }
    following(b)->back=b->size;
    insert_hole(b);
}
void *calloc(size_t n,size_t w){
    if(n && w>SIZE_MAX/n)return NULL;
    void *p=malloc(n*w);
    if(p)memset(p,0,n*w);
    return p;
}
void *realloc(void *p,size_t n){
    if(!p)return malloc(n);
    if(!n){free(p);return NULL;}
    Block *b=(Block*)p-1;
    size_t used=SIZE(b)-16;
    if(n<=used)return p;
    void *out=malloc(n);
    if(out){memcpy(out,p,used);free(p);}
    return out;
}
EXPORT(aw_abi)(void){return 1;}
EXPORT(aw_init)(uint32_t version,uint32_t budget){
    if(version!=1)return AW_VERSION;
    if(phase!=NEW)return AW_CLOSED;
    end=ALIGN((uintptr_t)&__heap_base);
    if(budget<__builtin_wasm_memory_size(0)*PAGE || budget>536870912u ||
       budget%PAGE || budget<=end+32)return AW_LIMIT;
    ceiling=budget;high=end;phase=IDLE;return 0;
}
EXPORT(aw_begin)(uint32_t id,uint32_t n,uint32_t prior,uint32_t cap){
    if(phase==NEW||phase==CLOSED)return AW_CLOSED;
    if(phase!=IDLE || !id || id<=last)return AW_STALE;
    if(n>1048576u || prior>ceiling || cap>ceiling || !cap ||
       (uint64_t)ALIGN(n)+ALIGN(prior)+cap>ceiling)return AW_LIMIT;
    uint8_t *input=calloc(1,ALIGN(n)+ALIGN(prior)+cap);
    if(!input)return AW_LIMIT;
    request=(WebRequest){.input=input,.length=n,.prior=input+ALIGN(n),.previous=prior,
        .output=input+ALIGN(n)+ALIGN(prior),.capacity=cap,.budget=ceiling};
    last=id;ticket=id;phase=STAGED;error=0;return 0;
}
EXPORT(aw_input)(uint32_t id){return id==ticket && phase==STAGED?(uintptr_t)request.input:0;}
EXPORT(aw_prior)(uint32_t id){return id==ticket && phase==STAGED?(uintptr_t)request.prior:0;}
EXPORT(aw_execute)(uint32_t id,uint32_t op,uint32_t seed,uint32_t tick,uint32_t first,uint32_t items){
    if(id!=ticket || phase!=STAGED)return AW_STALE;
    request.op=op;request.seed=seed;request.tick=tick;request.first=first;request.items=items;
    phase=RUNNING;
    WebRequest local=request;
    error=(uint32_t)aether_run(&local);
    if(local.written>request.capacity || local.saved>request.capacity-local.written)error=AW_LIMIT;
    if(!error){request.written=local.written;request.saved=local.saved;}
    phase=READY;return error;
}
EXPORT(aw_output)(uint32_t id){return id==ticket&&phase==READY&&!error?(uintptr_t)request.output:0;}
EXPORT(aw_written)(uint32_t id){return id==ticket&&phase==READY?request.written:0;}
EXPORT(aw_saved)(uint32_t id){return id==ticket&&phase==READY?request.saved:0;}
EXPORT(aw_error)(void){return error;}
EXPORT(aw_peak)(void){return high;}
EXPORT(aw_live)(void){return live;}
EXPORT(aw_release)(uint32_t id){
    if(id!=ticket || (phase!=STAGED && phase!=READY))return AW_STALE;
    free(request.input);ticket=0;phase=IDLE;request=(WebRequest){0};return 0;
}
EXPORT(aw_cancel)(uint32_t id){return phase==STAGED?aw_release(id):AW_STALE;}
EXPORT(aw_close)(void){
    if(phase!=IDLE)return AW_STALE;
    phase=CLOSED;ceiling=0;
    return live?AW_CORRUPT:0;
}
