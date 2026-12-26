//! Native multi-producer FIFO, unique consumer and VirtIO ring sizing.
use crate::{abi, status, Error, Result};
use std::{ffi::c_void, ptr::NonNull, sync::Arc};

#[derive(Clone, Copy, Debug)]
#[repr(u32)]
pub enum Format {
    Split = 1,
    Packed = 2,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct RingLayout {
    pub descriptor_bytes: u64,
    pub driver_bytes: u64,
    pub device_bytes: u64,
    pub driver_offset: u64,
    pub device_offset: u64,
    pub payload_offset: u64,
}

pub fn layout(format: Format, size: u32, indirect: bool, event_idx: bool) -> Result<RingLayout> {
    let flags = u32::from(indirect) | (u32::from(event_idx) << 1);
    let mut result = RingLayout::default();
    unsafe {
        abi("queue", aq_abi())?;
        status("queue", aq_layout(format as u32, size, flags, &mut result))?;
    }
    Ok(result)
}

pub fn capabilities() -> Result<u32> {
    unsafe {
        abi("queue", aq_abi())?;
        Ok(aq_capabilities())
    }
}

struct Shared {
    raw: NonNull<c_void>,
}
// SAFETY: only a native AQ_MPSC channel can be constructed. Producers may
// call aq_push concurrently. No code can duplicate the consumer or call pop
// without borrowing it exclusively. Every call holds a strong reference.
unsafe impl Send for Shared {}
unsafe impl Sync for Shared {}
impl Drop for Shared {
    fn drop(&mut self) {
        unsafe { aq_channel_drop(self.raw.as_ptr()) }
    }
}

#[derive(Clone)]
pub struct Producer(Arc<Shared>);
pub struct Consumer(Arc<Shared>);

pub fn channel(capacity: u32) -> Result<(Producer, Consumer)> {
    if !capacity.is_power_of_two() || capacity > 1_048_576 {
        return Err(Error::InvalidCapacity);
    }
    if capabilities()? & 32 == 0 {
        return Err(Error::Unsupported);
    }
    let ptr = unsafe { aq_channel_new(capacity, 2) };
    let inner = Arc::new(Shared {
        raw: NonNull::new(ptr).ok_or(Error::Allocation)?,
    });
    Ok((Producer(inner.clone()), Consumer(inner)))
}

fn accepted(count: i32) -> Result<usize> {
    if count < 0 {
        status("queue", count)?;
    }
    Ok(count as usize)
}

impl Producer {
    /// Returns the accepted prefix. A zero result means retry or back off.
    pub fn push(&self, values: &[u64]) -> Result<usize> {
        if values.is_empty() {
            return Ok(0);
        }
        let len = u32::try_from(values.len()).map_err(|_| Error::Range)?;
        accepted(unsafe { aq_push(self.0.raw.as_ptr(), values.as_ptr(), len) })
    }
}

impl Consumer {
    /// Only the returned prefix is overwritten. An empty queue returns zero.
    pub fn pop(&mut self, values: &mut [u64]) -> Result<usize> {
        if values.is_empty() {
            return Ok(0);
        }
        let len = u32::try_from(values.len()).map_err(|_| Error::Range)?;
        accepted(unsafe { aq_pop(self.0.raw.as_ptr(), values.as_mut_ptr(), len) })
    }
}

extern "C" {
    fn aq_abi() -> u32;
    fn aq_capabilities() -> u32;
    fn aq_layout(format: u32, size: u32, features: u32, out: *mut RingLayout) -> i32;
    fn aq_channel_new(capacity: u32, mode: u32) -> *mut c_void;
    fn aq_channel_drop(channel: *mut c_void);
    fn aq_push(channel: *mut c_void, values: *const u64, count: u32) -> i32;
    fn aq_pop(channel: *mut c_void, values: *mut u64, count: u32) -> i32;
}
