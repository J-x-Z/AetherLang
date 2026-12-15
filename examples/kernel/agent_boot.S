#include "multiboot64.inc"

boot_main64:
    test $15, %rsp
    jne .Lbad
    lea pages(%rip), %rdi
    mov $3, %esi
    call kernel_main
    cmp $1, %eax
    jne .Lbad
    lea pages(%rip), %rdi
    mov $4, %esi
    call kernel_main
    test %eax, %eax
    jnz .Lbad
    mov $0x10, %eax
    jmp .Lexit
.Lbad:
    add $0x20, %eax
.Lexit:
    outl %eax, $0xf4
    hlt

.global guest_putc
guest_putc:
    mov $0x3fd, %dx
1:  inb %dx, %al
    test $0x20, %al
    jz 1b
    mov $0x3f8, %dx
    mov %dil, %al
    outb %al, %dx
    ret

.section .bss
.balign 4096
pages: .skip 4 * 4096
