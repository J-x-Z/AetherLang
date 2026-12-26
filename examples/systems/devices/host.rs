// Compile next to the generated console device.rs.
mod device;
use device::*;
fn main() {
    let mut d = core::ptr::null_mut();
    assert_ne!(LAYOUT, 0);
    unsafe {
        assert_eq!(avd_console_new(&mut d), 0);
        assert_eq!(asdev_start(d, 1), 0);
        let mut v = 0u32.to_le_bytes();
        assert_eq!(avd_console_mmio(d, addr_free, size_free, 0, v.as_mut_ptr()), 0);
        assert_eq!(u32::from_le_bytes(v), 32);
        let mut byte = b'R';
        assert_eq!(avd_console_mmio(d, addr_write, size_write, 1, &mut byte), 0);
        assert_eq!(avd_console_mmio(d, addr_free, size_free, 0, v.as_mut_ptr()), 0);
        assert_eq!(u32::from_le_bytes(v), 31);
        assert_eq!(asdev_close(d), 0);
    }
    println!("console 32 31");
}
