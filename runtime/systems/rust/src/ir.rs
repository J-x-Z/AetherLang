//! Serialized private-memory IR and packed fields. No retained pointers.
use crate::{abi, status, Endian, Error, Result, Width};

#[derive(Clone, Copy, Debug)]
#[repr(C)]
pub struct Field {
    pub offset: u64,
    pub width: Width,
    pub alignment: u32,
    pub shift: u32,
    pub bits: u32,
    pub endian: Endian,
    signed: u32,
}

impl Field {
    pub fn new(offset: u64, width: Width, endian: Endian) -> Self {
        Self {
            offset,
            width,
            alignment: 1,
            shift: 0,
            bits: width as u32 * 8,
            endian,
            signed: 0,
        }
    }
    /// Select a two's-complement field. Read and write values are sign-extended to 64 bits.
    pub fn signed(mut self) -> Self {
        self.signed = 1;
        self
    }
    pub fn read(&self, bytes: &[u8]) -> Result<u64> {
        let mut out = 0;
        // All field accesses are validated against this slice's length in the SDK.
        unsafe {
            abi("ir", asys_abi())?;
            status(
                "ir",
                asys_field_read(self, bytes.as_ptr(), bytes.len() as u64, &mut out),
            )?;
        }
        Ok(out)
    }
    pub fn write(&self, bytes: &mut [u8], value: u64) -> Result<()> {
        unsafe {
            abi("ir", asys_abi())?;
            status(
                "ir",
                asys_field_write(self, bytes.as_mut_ptr(), bytes.len() as u64, value),
            )
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub enum Op {
    Load {
        offset: u64,
        width: Width,
        register: u8,
    },
    Store {
        offset: u64,
        width: Width,
        value: u64,
    },
    Fill {
        offset: u64,
        bytes: u32,
        value: u8,
    },
    Signal {
        bit: u8,
    },
}

#[derive(Clone, Debug, Default, Eq, PartialEq)]
#[repr(C)]
pub struct Execution {
    pub registers: [u64; 32],
    pub events: u64,
    pub executed: u32,
    pub discarded: u32,
    pub coalesced: u32,
    pub observed: u32,
}

#[repr(C)]
struct Binding {
    data: *mut u8,
    bytes: u64,
    space: u32,
    rights: u32,
}
#[repr(C)]
struct RawOp {
    offset: u64,
    value: u64,
    opcode: u32,
    binding: u32,
    width: u32,
    order: u32,
    result: u32,
    reserved: u32,
}
impl From<Op> for RawOp {
    fn from(op: Op) -> Self {
        let (opcode, offset, width, value, result) = match op {
            Op::Load {
                offset,
                width,
                register,
            } => (1, offset, width as u32, 0, u32::from(register)),
            Op::Store {
                offset,
                width,
                value,
            } => (2, offset, width as u32, value, 0),
            Op::Fill {
                offset,
                bytes,
                value,
            } => (3, offset, bytes, u64::from(value), 0),
            Op::Signal { bit } => (8, 0, 0, u64::from(bit), 0),
        };
        Self {
            offset,
            value,
            opcode,
            binding: 0,
            width,
            order: 0,
            result,
            reserved: 0,
        }
    }
}

/// Run a checked program over one private, little-endian byte slice.
/// The SDK validates the complete stream before any memory effects.
pub fn execute(memory: &mut [u8], ops: &[Op], optimize: bool) -> Result<Execution> {
    if ops.is_empty() || ops.len() > 1_048_576 {
        return Err(Error::Range);
    }
    let program: Vec<_> = ops.iter().copied().map(RawOp::from).collect();
    let binding = Binding {
        data: memory.as_mut_ptr(),
        bytes: memory.len() as u64,
        space: 0,
        rights: 3,
    };
    let mut result = Execution::default();
    // memory is exclusively borrowed. Commands and result have separate storage.
    unsafe {
        abi("ir", asys_abi())?;
        status(
            "ir",
            asys_execute(
                &binding,
                1,
                program.as_ptr(),
                program.len() as u32,
                u32::from(optimize),
                &mut result,
            ),
        )?;
    }
    Ok(result)
}

extern "C" {
    fn asys_abi() -> u32;
    fn asys_field_read(f: *const Field, p: *const u8, n: u64, value: *mut u64) -> i32;
    fn asys_field_write(f: *const Field, p: *mut u8, n: u64, value: u64) -> i32;
    fn asys_execute(
        b: *const Binding,
        count: u32,
        ops: *const RawOp,
        n: u32,
        opt: u32,
        r: *mut Execution,
    ) -> i32;
}
