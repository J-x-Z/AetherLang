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
#ifdef AETHER_ABI_NORMAL_RAM
    // Only for testing hosted AAPCS64 objects. With the MMU disabled
    // AArch64 treats data accesses as Device and faults on unaligned LDUR Q.
    // Identity map virt peripherals as Device and the RAM block as Normal.
    ldr x9, =0xff00
    msr mair_el1, x9
    ldr x9, =0x80993519  // 39-bit TTBR0, 4 KiB, inner-shareable WBWA, EPD1
    msr tcr_el1, x9
    ldr x9, =abi_l1
    msr ttbr0_el1, x9
    dsb sy
    isb
    tlbi vmalle1
    dsb sy
    isb
    mrs x9, sctlr_el1
    orr x9, x9, #1
    msr sctlr_el1, x9
    isb
#endif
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
#ifdef AETHER_ABI_NORMAL_RAM
.balign 4096
abi_l1:
    .quad 0x0040000000000401  // Device-nGnRnE, UXN
    .quad 0x0000000040000705  // Normal, inner-shareable, AF, index 1
    .zero 510*8
#endif
.section .bss
.balign 4096
pages: .skip 16384
.balign 16
stack: .skip 32768
stack_top:
