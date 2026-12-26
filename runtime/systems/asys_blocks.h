#ifndef AETHER_SYSTEMS_BLOCKS_H
#define AETHER_SYSTEMS_BLOCKS_H
/* ASB1. Finite x86-64 arithmetic fixtures on a little-endian host.
   This ABI accepts neither executable images nor native host addresses. */
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define AB_DONE UINT32_MAX
#define AB_MAX_CODE 512u
#define AB_MAX_DATA 16777216u
enum { AB_INTERPRET=0, AB_CACHED=1 };
enum {
    AB_OK=0, AB_YIELD=1, AB_INVALID=-1, AB_DECODE=-2, AB_TARGET=-3,
    AB_MEMORY=-4, AB_ZERO=-5, AB_OVERFLOW=-6, AB_TRAP=-7, AB_FLAGS=-8,
    AB_FLOAT=-9, AB_LIMIT=-10, AB_NOMEM=-11
};
enum { AB_RAX=0, AB_RCX, AB_RDX, AB_RBX, AB_RSP, AB_RBP, AB_RSI, AB_RDI };
enum { AB_CF=1, AB_PF=4, AB_AF=16, AB_ZF=64, AB_SF=128, AB_OF=2048, AB_MASK=2261 };
enum {
    AB_MOV=1, AB_ADD, AB_SUB, AB_CMP, AB_XOR, AB_AND, AB_OR, AB_TEST, AB_MUL, AB_DIV,
    AB_LOAD, AB_STORE, AB_XLOAD, AB_XSTORE, AB_FADD, AB_FSUB, AB_FMUL, AB_PADD, AB_PSUB,
    AB_JCC, AB_JMP, AB_RET, AB_UD
};
typedef struct ABProgram ABProgram;
typedef struct {
    uint64_t r[8];                /* guest registers, never host pointers */
    float x[32];                  /* XMM0..7, lane zero first */
    uint32_t pc, flags, defined;  /* byte address, bits, mask of valid bits */
    uint32_t fault_size;
    uint64_t fault_address, steps;
} ABState;
typedef struct {
    uint32_t pc, next, target, op, dst, src, width, reserved;
    uint64_t imm;
} ABOp;
typedef struct {
    uint32_t start, end, count, fall, taken, reserved;
    uint64_t visits;
} ABBlock;
typedef struct {
    uint32_t bytes, instructions, blocks, edges;
    uint64_t interpreted, cached, translations, hits, evictions;
} ABStats;
typedef int32_t (*ABCompiled)(ABState *, uint8_t *data, uint32_t size, uint64_t budget);

uint32_t asys_blocks_abi(void);
/* Decode and validate the complete byte stream and copy it into private memory.
   On failure *out is unchanged. Optional bad_pc names the rejected instruction. */
int32_t asys_blocks_new(const uint8_t *code, uint32_t n, ABProgram **out, uint32_t *bad_pc);
void asys_blocks_drop(ABProgram *program);
int32_t asys_blocks_instruction(const ABProgram *program, uint32_t pc, ABOp *out);
int32_t asys_blocks_block(const ABProgram *program, uint32_t id, ABBlock *out);
int32_t asys_blocks_stats(const ABProgram *program, ABStats *out);
int32_t asys_blocks_reset(ABProgram *program); /* reset visits, cache and counters */
/* One serial owner per program. Zero-initialize state before a new run. Data
   must be live and separate from state and code. AB_YIELD preserves the next
   instruction. A fault preserves the faulting PC and every prior commit. */
int32_t asys_blocks_run(ABProgram *program, ABState *state, uint8_t *data,
                        uint32_t size, uint64_t budget, uint32_t mode);
#ifdef __cplusplus
}
#endif
#endif
