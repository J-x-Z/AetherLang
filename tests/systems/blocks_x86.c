// Link only the fixed, handwritten functions in blocks_x86.S. No file data
// is used as code. Report the assembler's code bytes and numeric observations.
#include <stdint.h>
#include <stdio.h>
#include <string.h>
extern uint32_t blocks_words(uint32_t *,uint32_t);
extern void blocks_float(float *);
extern const unsigned char blocks_words_end[], blocks_float_end[];
static void code(const void *fn,const void *end) {
    uintptr_t start=(uintptr_t)fn, finish=(uintptr_t)end;
    if (start>=finish || finish-start>512) return;
    for (uintptr_t i=start;i<finish;++i) printf("%02x",*(const unsigned char *)i);
}
int main(void) {
    uint32_t q[1021], hash=0, xhash=0;
    float x[13]={-7.5f,0.25f,2.0f,-3.25f,0.75f,4.25f,-5.5f,-0.5f};
    for (uint32_t i=0;i<1021;++i) q[i]=i*2654435761u+23;
    uint32_t feedback=blocks_words(q,1021);
    for (uint32_t i=0;i<1021;++i) hash=hash*31+q[i];
    blocks_float(x);
    for (uint32_t i=0;i<13;++i) {uint32_t u;memcpy(&u,x+i,4);xhash=xhash*31+u;}
    printf("{\"words\":\"");code((const void*)blocks_words,blocks_words_end);
    printf("\",\"float\":\"");code((const void*)blocks_float,blocks_float_end);
    printf("\",\"feedback\":%u,\"hash\":%u,\"float_hash\":%u}\n",feedback,hash,xhash);
}
