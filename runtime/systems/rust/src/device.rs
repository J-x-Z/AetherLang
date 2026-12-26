//! Generated devices. The model is serialized, and MMIO offsets are relative
//! to the selected device. No physical address or borrowed RAM enters this API.
use crate::{abi, status, Error, Result, Width};
use std::{ffi::c_void, ptr::NonNull};

#[derive(Clone, Copy, Debug)]
pub enum Kind {
    Console,
    Timer,
    Input,
    Sensor,
    SharedMemory,
    Gpu,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct Spec {
    pub base: u64,
    pub span: u64,
    pub features: u64,
    pub required: u64,
    pub aperture: u64,
    pub version: u32,
    pub vendor: u32,
    pub device: u32,
    pub class_code: u32,
    pub revision: u32,
    pub irq: u32,
    pub depth: u32,
    pub endian: u32,
}

type Create = unsafe extern "C" fn(*mut *mut c_void) -> i32;
type Dispatch = unsafe extern "C" fn(*mut c_void, u64, u32, u32, *mut u8) -> i32;

macro_rules! models {
    ($($kind:ident => ($create:ident, $mmio:ident)),+ $(,)?) => {
        extern "C" {
            $(
                fn $create(out: *mut *mut c_void) -> i32;
                fn $mmio(device: *mut c_void, addr: u64, width: u32, write: u32, data: *mut u8) -> i32;
            )+
        }
        fn model(kind: Kind) -> (Create, Dispatch) {
            match kind { $(Kind::$kind => ($create, $mmio)),+ }
        }
    }
}
models! {
    Console => (avd_console_new, avd_console_mmio),
    Timer => (avd_timer_new, avd_timer_mmio),
    Input => (avd_input_new, avd_input_mmio),
    Sensor => (avd_sensor_new, avd_sensor_mmio),
    SharedMemory => (avd_shared_mem_new, avd_shared_mem_mmio),
    Gpu => (avd_gpu_new, avd_gpu_mmio),
}

pub struct Device {
    raw: NonNull<c_void>,
    dispatch: Dispatch,
    spec: Spec,
    count: u32,
    layout: u64,
}
impl Drop for Device {
    fn drop(&mut self) {
        // No ticket-borrowing operation or raw handle escapes this wrapper.
        unsafe {
            asdev_close(self.raw.as_ptr());
        }
    }
}

impl Device {
    pub fn open(kind: Kind) -> Result<Self> {
        let (create, dispatch) = model(kind);
        let mut raw = std::ptr::null_mut();
        unsafe {
            abi("device", asdev_abi())?;
            status("device", create(&mut raw))?;
        }
        let mut device = Self {
            raw: NonNull::new(raw).ok_or(Error::Allocation)?,
            dispatch,
            spec: Spec::default(),
            count: 0,
            layout: 0,
        };
        unsafe {
            status(
                "device",
                asdev_caps(raw, &mut device.spec, &mut device.count, &mut device.layout),
            )?;
        }
        Ok(device)
    }
    pub fn spec(&self) -> &Spec {
        &self.spec
    }
    pub fn layout(&self) -> u64 {
        self.layout
    }
    pub fn register_count(&self) -> u32 {
        self.count
    }

    pub fn start(&mut self, features: u64) -> Result<()> {
        status("device", unsafe {
            asdev_start(self.raw.as_ptr(), features)
        })
    }
    pub fn advance(&mut self, ticks: u64) -> Result<()> {
        status("device", unsafe { asdev_advance(self.raw.as_ptr(), ticks) })
    }
    pub fn offer(&mut self, value: u64) -> Result<()> {
        status("device", unsafe { asdev_offer(self.raw.as_ptr(), value) })
    }
    pub fn sample(&mut self, value: u64) -> Result<()> {
        status("device", unsafe { asdev_sample(self.raw.as_ptr(), value) })
    }
    pub fn pending(&self) -> u32 {
        unsafe { asdev_pending(self.raw.as_ptr()) }
    }

    fn access(&mut self, offset: u64, width: Width, write: bool, data: &mut [u8; 8]) -> Result<()> {
        let addr = self.spec.base.checked_add(offset).ok_or(Error::Range)?;
        let start = if self.spec.endian == 0 {
            0
        } else {
            8 - width as usize
        };
        // The dispatcher copies exactly width bytes and never retains the array.
        status("device", unsafe {
            (self.dispatch)(
                self.raw.as_ptr(),
                addr,
                width as u32,
                u32::from(write),
                data[start..].as_mut_ptr(),
            )
        })
    }
    pub fn read(&mut self, offset: u64, width: Width) -> Result<u64> {
        let mut bytes = [0; 8];
        self.access(offset, width, false, &mut bytes)?;
        Ok(if self.spec.endian == 0 {
            u64::from_le_bytes(bytes)
        } else {
            u64::from_be_bytes(bytes)
        })
    }
    pub fn write(&mut self, offset: u64, width: Width, value: u64) -> Result<()> {
        if width != Width::U64 && value >> (width as u32 * 8) != 0 {
            return Err(Error::Range);
        }
        let mut bytes = if self.spec.endian == 0 {
            value.to_le_bytes()
        } else {
            value.to_be_bytes()
        };
        self.access(offset, width, true, &mut bytes)
    }
}

extern "C" {
    fn asdev_abi() -> u32;
    fn asdev_close(device: *mut c_void) -> i32;
    fn asdev_caps(device: *mut c_void, spec: *mut Spec, count: *mut u32, layout: *mut u64) -> i32;
    fn asdev_start(device: *mut c_void, features: u64) -> i32;
    fn asdev_advance(device: *mut c_void, ticks: u64) -> i32;
    fn asdev_offer(device: *mut c_void, value: u64) -> i32;
    fn asdev_sample(device: *mut c_void, value: u64) -> i32;
    fn asdev_pending(device: *mut c_void) -> u32;
}
