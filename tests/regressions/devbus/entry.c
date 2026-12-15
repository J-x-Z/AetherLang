#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern int32_t kernel_main(uint8_t *, uint32_t);
void guest_putc(uint8_t c) { putchar(c); }

int main(void) {
    uint8_t *pages = aligned_alloc(4096, 4*4096);
    if (!pages) return 90;
    memset(pages, 0xad, 4*4096);
    if (kernel_main(pages, 3)!=1 || kernel_main(pages + 1, 4)!=1) return 91;
    int result = kernel_main(pages, 4);
    free(pages);
    return result;
}
