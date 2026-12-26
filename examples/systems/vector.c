/* Snapshot queue entries whose producer has already relinquished ownership.
   Drop addresses and retain the length, flags and next index of each entry.
   In a real ring, split a wrap into two contiguous calls under the same lease. */
#include "asys_vector.h"
#include <stdio.h>

int main(void) {
    uint8_t queue[5][16] = {
        {11,0,0,0,0,0,0,0,64,0,0,0,1,0,1,0},
        {12,0,0,0,0,0,0,0,32,0,0,0,1,0,2,0},
        {13,0,0,0,0,0,0,0,16,0,0,0,1,0,3,0},
        {14,0,0,0,0,0,0,0, 8,0,0,0,1,0,4,0},
        {15,0,0,0,0,0,0,0, 4,0,0,0,0,0,0,0}
    };
    uint8_t summary[5][8];
    ASVSpan src = {(uint8_t *)queue, sizeof queue, 11,3,0, AS_READ|ASV_CPU_READY,1};
    ASVSpan dst = {(uint8_t *)summary, sizeof summary, 12,1,0, AS_WRITE|ASV_CPU_READY,1};
    ASVJob job = {5,3,1, ASV_DESCRIPTOR,ASV_AUTO,0,0,0,0};
    ASVReport report;
    int rc = asys_vector_run(&src, &dst, &job, &report);
    if (rc || report.target_bytes != sizeof summary) return 1;
    for (unsigned i=0; i<5; ++i) {
        for (unsigned j=0; j<8; ++j)
            if (summary[i][j] != queue[i][j+8]) return 2;
    }
    printf("5 queue entries -> 40 bytes, path %u\n", report.path);
    return 0;
}
