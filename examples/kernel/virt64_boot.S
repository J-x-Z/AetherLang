// QEMU virt, a single CPU at EL1. The machine DTB reports PL011 at
// 0x09000000 and PSCI via HVC. No semihosting or host filesystem access.
.section .text.boot,"ax"
.global _start
_start:
    msr daifset, #15
    ldr x9, =stack_top
    mov sp, x9
    mrs x9, cpacr_el1
    orr x9, x9, #(3 << 20)
    msr cpacr_el1, x9
    isb
    ldr x0, =pages
    mov w1, #4
    bl kernel_main
    mov w19, w0
    mov w0, #'A'
    bl guest_putc
    mov w0, #'6'
    bl guest_putc
    mov w0, #'4'
    bl guest_putc
    mov w0, #' '
    bl guest_putc
    mov w20, #28
    ldr x21, =hex
1:
    lsr w0, w19, w20
    and w0, w0, #15
    ldrb w0, [x21,x0]
    bl guest_putc
    subs w20, w20, #4
    b.ge 1b
    mov w0, #10
    bl guest_putc
    movz w0, #0x8400, lsl #16
    add w0, w0, #8
    hvc #0
2:  wfi
    b 2b

.global guest_putc
guest_putc:
    mov x9, #0x09000000
3:  ldr w10, [x9, #24]
    tbnz w10, #5, 3b
    strb w0, [x9]
    ret
.section .rodata
hex: .ascii "0123456789abcdef"
.section .bss
.balign 4096
pages: .skip 16384
.balign 16
stack: .skip 32768
stack_top:
