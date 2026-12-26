//! Typed, ownership-aware access to a local Systems SDK. No third-party crates.
#![deny(unsafe_op_in_unsafe_fn)]

#[cfg(feature = "devices")]
pub mod device;
#[cfg(feature = "ir")]
pub mod ir;
#[cfg(feature = "queue")]
pub mod queue;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    Abi {
        component: &'static str,
        actual: u32,
    },
    Status {
        component: &'static str,
        code: i32,
    },
    InvalidCapacity,
    Unsupported,
    Allocation,
    Range,
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Aether Systems {self:?}")
    }
}
impl std::error::Error for Error {}
pub type Result<T> = std::result::Result<T, Error>;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u32)]
pub enum Width {
    U8 = 1,
    U16 = 2,
    U32 = 4,
    U64 = 8,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u32)]
pub enum Endian {
    Little = 0,
    Big = 1,
}

fn abi(component: &'static str, actual: u32) -> Result<()> {
    if actual != 1 {
        Err(Error::Abi { component, actual })
    } else {
        Ok(())
    }
}

fn status(component: &'static str, code: i32) -> Result<()> {
    if code != 0 {
        Err(Error::Status { component, code })
    } else {
        Ok(())
    }
}
