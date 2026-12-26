// Three arithmetic instructions. ECX comes from the caller. There is no data area.
#include "asys_blocks.h"
#include <stdio.h>
int main(void) {
    const uint8_t add[] = {0xb8, 0xff, 0xff, 0xff, 0x7f, 0x01, 0xc8, 0xc3};
    ABProgram *p = NULL;
    if (asys_blocks_abi()!=1 || asys_blocks_new(add,sizeof(add),&p,NULL)) return 1;
    ABState s = {0};
    s.r[AB_RCX] = 1;
    int rc = asys_blocks_run(p,&s,NULL,0,3,AB_CACHED);
    asys_blocks_drop(p);
    printf("result=%llu overflow=%d steps=%llu\n",(unsigned long long)s.r[AB_RAX],
           (s.flags & AB_OF)!=0,(unsigned long long)s.steps);
    return rc || s.r[AB_RAX]!=0x80000000u || !(s.flags&AB_OF);
}
