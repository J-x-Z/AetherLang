// The only native x86-64 reference programs in this experiment.
// SysV ABI. All data lengths and buffer sizes are fixed by the C harness.
#if defined(__APPLE__)
#define EXTERNAL(sym) _##sym
#else
#define EXTERNAL(sym) sym
#endif
.text
.globl EXTERNAL(blocks_words)
.globl EXTERNAL(blocks_words_end)
EXTERNAL(blocks_words):
    movl $0x12345678, %eax
    testl %esi, %esi
    jz 2f
1:
    movl (%rdi), %ecx
    addl %eax, %ecx
    xorl %ecx, %eax
    movl %ecx, (%rdi)
    addq $4, %rdi
    subl $1, %esi
    jnz 1b
2:
    ret
EXTERNAL(blocks_words_end):

.globl EXTERNAL(blocks_float)
.globl EXTERNAL(blocks_float_end)
EXTERNAL(blocks_float):
    movups (%rdi), %xmm0
    movups 16(%rdi), %xmm1
    mulps %xmm1, %xmm0
    addps %xmm1, %xmm0
    subss %xmm1, %xmm0
    movups %xmm0, 32(%rdi)
    movss %xmm1, 48(%rdi)
    ret
EXTERNAL(blocks_float_end):
#if !defined(__APPLE__)
.section .note.GNU-stack,"",@progbits
#endif
