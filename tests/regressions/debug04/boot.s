.section .text.start,"ax"
.global _start
_start:
    ldr x0, =0x43fff000
    mov sp, x0
    mov x0, xzr
    mov x1, xzr
    mov x29, xzr
    mov x30, xzr
    bl main
.global done
done:
    wfi
    b done
