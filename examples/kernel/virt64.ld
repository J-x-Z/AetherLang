OUTPUT_ARCH(aarch64)
ENTRY(_start)
SECTIONS
{
    . = 0x40080000;
    .text : ALIGN(4096) { *(.text.boot) *(.text .text.*) }
    .rodata : ALIGN(4096) { *(.rodata .rodata.*) }
    .data : ALIGN(4096) { *(.data .data.*) }
    .bss : ALIGN(4096) { *(.bss .bss.*) *(COMMON) }
    __kernel_end = .;
    ASSERT(__kernel_end <= 0x44000000, "virt64 image exceeds 64 MiB RAM")
    /DISCARD/ : { *(.comment .note.* .eh_frame) }
}
