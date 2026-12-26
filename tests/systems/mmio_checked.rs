// Scalar checked control. This test-owned object also backs the C control.
// It never aliases the opaque runtime's AVDevice type.
#![no_std]
#[path = "bank/device.rs"]
mod bank;

#[repr(C)]
pub struct CBank {
    layout: u64,
    phase: u32,
    slot: [u64; 64],
}

#[no_mangle]
pub unsafe extern "C" fn mmio_rust(
    d: *mut CBank,
    addr: u64,
    width: u32,
    write: u32,
    bytes: *mut u8,
) -> i32 {
    let off = addr.wrapping_sub(bank::addr_r0);
    if off >= 256 {
        return -2;
    }
    if d.is_null() || bytes.is_null() || write > 1 {
        return -1;
    }
    if (*d).layout != bank::LAYOUT {
        return -10;
    }
    if (off & 3) != 0 || width != 4 {
        return -2;
    }
    if (*d).phase != 2 {
        return -11;
    }
    let index = (off / 4) as usize;
    if write == 1 {
        (*d).slot[index] = u32::from_le(bytes.cast::<u32>().read_unaligned()) as u64;
    } else {
        bytes.cast::<u32>().write_unaligned(((*d).slot[index] as u32).to_le());
    }
    0
}
