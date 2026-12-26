#![no_std]

#[no_mangle]
pub extern "C" fn aq_step(v: u32, op: u32) -> u32 {
    if op == 17 { return v.rotate_left(11).wrapping_mul(1664525).wrapping_add(1013904223); }
    if op == 5 { return v.swap_bytes(); }
    v ^ op
}
