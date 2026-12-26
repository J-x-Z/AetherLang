#include "asys_ir.h"
#include <stdio.h>

int main(void) {
    uint8_t data[3] = {0};
    ASField field = {1,2,1,2,10,AS_BE,1};
    uint64_t value = 0;
    if (asys_abi() != ASYS_ABI ||
        asys_field_write(&field, data, sizeof data, (uint64_t)-7) ||
        asys_field_read(&field, data, sizeof data, &value) ||
        data[1] != 15 || data[2] != 228 || value != (uint64_t)-7) return 1;
    puts("packed=-7");
    return 0;
}
