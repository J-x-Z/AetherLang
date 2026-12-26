//! Lifetime-bound views over AW ABI 1. No per-message allocation or implicit
//! descriptor ownership. Link libaether_wayland and the generated protocol.c.
use std::{
    ffi::c_void,
    marker::PhantomData,
    ptr::{self, NonNull},
};

pub const MORE: i32 = 1;
pub const NEED_FDS: i32 = 2;
const SIZE: i32 = -2;
#[repr(u32)]
#[derive(Copy, Clone)]
pub enum Side {
    Client = 1,
    Server = 2,
}

#[repr(C)]
pub struct Schema {
    _private: [u8; 0],
}
#[repr(C)]
#[derive(Default, Debug, Copy, Clone, PartialEq, Eq)]
pub struct Object {
    pub id: u32,
    pub generation: u32,
    pub iface: u32,
    pub version: u32,
}
#[repr(C)]
#[derive(Copy, Clone, Default)]
struct RawArg {
    value: u32,
    size: u32,
    data: *const u8,
    version: u32,
    generation: u32,
}
#[repr(C)]
struct RawOutput {
    data: *mut u8,
    capacity: u32,
    size: u32,
    fd_count: u32,
    fds: [i32; 32],
}
/// A borrowed list of scalar argument bit patterns for a generated message.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct WordSpan<'a> {
    index: u32,
    count: u32,
    values: *const u32,
    _borrow: PhantomData<&'a [u32]>,
}
impl<'a> WordSpan<'a> {
    pub fn new(index: u32, values: &'a [u32]) -> Result<Self, i32> {
        if values.len() > 32 {
            return Err(SIZE);
        }
        Ok(Self { index, count: values.len() as u32, values: values.as_ptr(), _borrow: PhantomData })
    }
}
#[repr(C)]
struct RawEvent {
    message: *const c_void,
    sender: Object,
    index: u32,
    size: u32,
    fd_count: u32,
    count: u32,
    args: [RawArg; 32],
}

extern "C" {
    fn aw_open(p: *const Schema, side: u32, n: u32) -> *mut c_void;
    fn aw_close(c: *mut c_void);
    fn aw_lookup(c: *mut c_void, id: u32, out: *mut Object) -> i32;
    fn aw_encode(
        c: *mut c_void,
        p: *const Schema,
        id: u32,
        sender: *const Object,
        args: *const RawArg,
        n: u32,
        out: *mut RawOutput,
    ) -> i32;
    fn aw_encode_words(
        c: *mut c_void,
        p: *const Schema,
        sender: *const Object,
        spans: *const WordSpan<'_>,
        n: u32,
        out: *mut RawOutput,
    ) -> i32;
    fn aw_decode(
        c: *mut c_void,
        src: *const u8,
        n: u32,
        fds: *const i32,
        nfds: u32,
        out: *mut RawEvent,
    ) -> i32;
}

#[derive(Clone, Copy)]
pub struct Binding<'a> {
    pub id: u32,
    pub version: u32,
    pub name: &'a str,
}
pub enum Arg<'a> {
    Word(u32),
    Text(Option<&'a str>),
    Object(Option<Object>),
    Bind(Binding<'a>),
    Array(&'a [u8]),
}
fn size(n: usize) -> Result<u32, i32> {
    u32::try_from(n).map_err(|_| SIZE)
}
impl Arg<'_> {
    fn raw(&self) -> Result<RawArg, i32> {
        let mut r = RawArg::default();
        let bytes = match *self {
            Self::Word(v) => {
                r.value = v;
                None
            }
            Self::Text(s) => s.map(str::as_bytes),
            Self::Array(b) => Some(b),
            Self::Object(v) => {
                let other = v.unwrap_or_default();
                r.value = other.id;
                r.version = other.version;
                r.generation = other.generation;
                None
            }
            Self::Bind(b) => {
                r.value = b.id;
                r.version = b.version;
                Some(b.name.as_bytes())
            }
        };
        if let Some(b) = bytes {
            r.data = b.as_ptr();
            r.size = size(b.len())?;
        }
        Ok(r)
    }
}

pub struct Output {
    pub size: usize,
    count: usize,
    descriptors: [i32; 32],
}
impl Output {
    /// Numeric descriptors borrowed from the sender. No close or duplication.
    pub fn fds(&self) -> &[i32] {
        &self.descriptors[..self.count]
    }
}

pub struct Event<'a> {
    raw: RawEvent,
    pub ignored: bool,
    _borrow: PhantomData<(&'a [u8], &'a [i32])>,
}
pub struct Argument<'a> {
    pub value: u32,
    pub generation: u32,
    pub version: u32,
    pub bytes: Option<&'a [u8]>,
}
impl<'a> Event<'a> {
    pub fn sender(&self) -> Object {
        self.raw.sender
    }
    pub fn index(&self) -> u32 {
        self.raw.index
    }
    pub fn size(&self) -> usize {
        self.raw.size as usize
    }
    pub fn fd_count(&self) -> usize {
        self.raw.fd_count as usize
    }
    pub fn count(&self) -> usize {
        self.raw.count as usize
    }
    pub fn arg(&self, i: usize) -> Option<Argument<'a>> {
        if i >= self.count() {
            return None;
        }
        let a = self.raw.args[i];
        // Non-null spans belong to the immutable byte slice passed to decode.
        let bytes = if a.data.is_null() {
            None
        } else {
            Some(unsafe { std::slice::from_raw_parts(a.data, a.size as usize) })
        };
        Some(Argument {
            value: a.value,
            generation: a.generation,
            version: a.version,
            bytes,
        })
    }
}

pub struct Connection {
    inner: NonNull<c_void>,
    schema: *const Schema,
}
impl Drop for Connection {
    fn drop(&mut self) {
        unsafe { aw_close(self.inner.as_ptr()) }
    }
}
impl Connection {
    /// # Safety
    /// Pass the immutable, static schema produced by this ABI's compiler.
    /// Use the generated safe open function in application code.
    pub unsafe fn open(p: *const Schema, side: Side, n: u32) -> Result<Self, i32> {
        let raw = unsafe { aw_open(p, side as u32, n) };
        let inner = NonNull::new(raw).ok_or(-1)?;
        Ok(Self { inner, schema: p })
    }
    pub fn lookup(&self, id: u32) -> Result<Object, i32> {
        let mut r = Object::default();
        let rc = unsafe { aw_lookup(self.inner.as_ptr(), id, &mut r) };
        if rc == 0 {
            Ok(r)
        } else {
            Err(rc)
        }
    }
    pub fn encode(
        &mut self,
        index: u32,
        sender: Object,
        args: &[Arg<'_>],
        out: &mut [u8],
    ) -> Result<Output, i32> {
        if args.len() > 32 {
            return Err(SIZE);
        }
        let mut raw = [RawArg::default(); 32];
        for (dst, a) in raw.iter_mut().zip(args) {
            *dst = a.raw()?;
        }
        let mut result = RawOutput {
            data: out.as_mut_ptr(),
            capacity: size(out.len())?,
            size: 0,
            fd_count: 0,
            fds: [0; 32],
        };
        let rc = unsafe {
            aw_encode(
                self.inner.as_ptr(),
                self.schema,
                index,
                &sender,
                raw.as_ptr(),
                args.len() as u32,
                &mut result,
            )
        };
        if rc != 0 {
            return Err(rc);
        }
        Ok(Output {
            size: result.size as usize,
            count: result.fd_count as usize,
            descriptors: result.fds,
        })
    }
    /// Encode a FIFO of scalar messages for one object. The runtime checks
    /// all descriptors before emitting the first byte. Returns bytes used.
    pub fn encode_words(
        &mut self,
        sender: Object,
        spans: &[WordSpan<'_>],
        out: &mut [u8],
    ) -> Result<usize, i32> {
        let mut result = RawOutput {
            data: out.as_mut_ptr(),
            capacity: size(out.len())?,
            size: 0,
            fd_count: 0,
            fds: [0; 32],
        };
        let rc = unsafe {
            aw_encode_words(
                self.inner.as_ptr(),
                self.schema,
                &sender,
                spans.as_ptr(),
                size(spans.len())?,
                &mut result,
            )
        };
        if rc != 0 {
            return Err(rc);
        }
        Ok(result.size as usize)
    }
    /// Consume exactly one frame. Success may still carry a discarded late event.
    /// On an incomplete frame keep both the bytes and the descriptors for retry.
    pub fn decode<'a>(&mut self, data: &'a [u8], fds: &'a [i32]) -> Result<Event<'a>, i32> {
        let mut raw = RawEvent {
            message: ptr::null(),
            sender: Object::default(),
            index: 0,
            size: 0,
            fd_count: 0,
            count: 0,
            args: [RawArg::default(); 32],
        };
        let rc = unsafe {
            aw_decode(
                self.inner.as_ptr(),
                data.as_ptr(),
                size(data.len())?,
                fds.as_ptr(),
                size(fds.len())?,
                &mut raw,
            )
        };
        match rc {
            0 | 3 => Ok(Event {
                raw,
                ignored: rc == 3,
                _borrow: PhantomData,
            }),
            other => Err(other),
        }
    }
}
