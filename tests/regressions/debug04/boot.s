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

.text
.global memcpy
memcpy:
    mov x3, x0
    cbz x2, 2f
1:
    ldrb w4, [x1], #1
    strb w4, [x3], #1
    subs x2, x2, #1
    b.ne 1b
2:
    ret
