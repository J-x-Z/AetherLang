//! Raw Rust bindings for gfx_metal.h ABI 1 on macOS. The host chooses the
//! library at link time. Every non-null owned handle needs one release.
#![allow(dead_code)]
use std::ffi::{c_char, c_void};

pub const AG_METAL_ABI: u32 = 1;
pub const AG_METAL_PARAMS: usize = 32;
pub const AG_METAL_MAX_DISPATCHES: u32 = 256;
pub const AG_METAL_MAX_CONSTANTS: u32 = 32;
pub const AG_METAL_OK: i32 = 0;
pub const AG_METAL_PENDING: i32 = 1;
pub const AG_METAL_BUSY: i32 = 2;
pub const AG_METAL_ARGUMENT: i32 = -1;
pub const AG_METAL_DEVICE: i32 = -2;
pub const AG_METAL_MEMORY: i32 = -3;
pub const AG_METAL_COMPILE: i32 = -4;
pub const AG_METAL_BOUNDS: i32 = -5;
pub const AG_METAL_ALIAS: i32 = -6;
pub const AG_METAL_STATE: i32 = -7;
pub const AG_METAL_GPU: i32 = -8;
pub const AG_METAL_FAULT: i32 = -9;
pub const AG_METAL_UNSUPPORTED: i32 = -10;
pub const AG_METAL_ASYNC: u32 = 1;
pub const AG_METAL_GROUP64: u32 = 2;

pub enum Context {}
pub enum Pipeline {}
pub enum Buffer {}
pub enum Frame {}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct View {
    pub buffer: *mut Buffer,
    pub offset: u32,
    pub count: u32,
}

#[repr(C)]
pub struct Caps {
    pub registry_id: u64,
    pub max_buffer_bytes: u64,
    pub recommended_bytes: u64,
    pub allocated_bytes: u64,
    pub headroom_bytes: u64,
    pub unified: u32,
    pub max_group: u32,
    pub max_group_memory: u32,
    pub max_frames: u32,
    pub cache_capacity: u32,
    pub name: [c_char; 128],
    pub fingerprint: [c_char; 65],
}

#[repr(C)]
pub struct PipelineInfo {
    pub compile_ns: u64,
    pub static_group_bytes: u64,
    pub execution_width: u32,
    pub max_group: u32,
    pub required_group: u32,
    pub constants: u32,
    pub key: [c_char; 65],
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Timing {
    pub gpu_ns: u64,
    pub queue_ns: u64,
    pub elapsed_ns: u64,
    pub parameter_bytes: u64,
    pub metadata_bytes: u64,
    pub dispatches: u32,
    pub fault_dispatch: u32,
    pub fault: u32,
    pub status: i32,
    pub native_error: i64,
}

#[repr(C)]
#[derive(Default)]
pub struct Stats {
    pub cache_hits: u64,
    pub cache_misses: u64,
    pub cache_evictions: u64,
    pub compile_ns: u64,
    pub compile_errors: u64,
    pub allocations: u64,
    pub imports: u64,
    pub live_bytes: u64,
    pub peak_bytes: u64,
    pub metadata_allocations: u64,
    pub writes: u64,
    pub write_bytes: u64,
    pub reads: u64,
    pub read_bytes: u64,
    pub submissions: u64,
    pub completions: u64,
    pub dispatches: u64,
    pub parameter_bytes: u64,
    pub metadata_bytes: u64,
    pub failures: u64,
    pub backpressure: u64,
    pub gpu_ns: u64,
    pub queue_ns: u64,
    pub in_flight: u32,
    pub peak_frames: u32,
    pub cache_entries: u32,
    pub compiling: u32,
}

pub type Callback = Option<unsafe extern "C" fn(*mut c_void, *const Timing)>;

unsafe extern "C" {
    pub fn ag_metal_abi() -> u32;
    pub fn ag_metal_strerror(status: i32) -> *const c_char;
    pub fn ag_metal_open(
        device: *mut c_void,
        queue: *mut c_void,
        cache_capacity: u32,
        max_frames: u32,
        out: *mut *mut Context,
    ) -> i32;
    pub fn ag_metal_get_caps(c: *mut Context, out: *mut Caps) -> i32;
    pub fn ag_metal_get_stats(c: *mut Context, out: *mut Stats) -> i32;
    pub fn ag_metal_release(handle: *mut c_void);
    pub fn ag_metal_prepare(
        c: *mut Context,
        msl: *const c_void,
        bytes: u64,
        flags: u32,
        out: *mut *mut Pipeline,
    ) -> i32;
    pub fn ag_metal_specialize(
        c: *mut Context,
        msl: *const c_void,
        bytes: u64,
        flags: u32,
        values: *const u32,
        count: u32,
        out: *mut *mut Pipeline,
    ) -> i32;
    pub fn ag_metal_pipeline_poll(k: *mut Pipeline, out: *mut PipelineInfo) -> i32;
    pub fn ag_metal_pipeline_wait(k: *mut Pipeline, out: *mut PipelineInfo) -> i32;
    pub fn ag_metal_pipeline_error(k: *mut Pipeline) -> *const c_char;
    pub fn ag_metal_alloc(c: *mut Context, bytes: u64, out: *mut *mut Buffer) -> i32;
    pub fn ag_metal_import(c: *mut Context, native: *mut c_void, out: *mut *mut Buffer) -> i32;
    pub fn ag_metal_native(b: *mut Buffer) -> *mut c_void;
    pub fn ag_metal_contents(b: *mut Buffer) -> *mut c_void;
    pub fn ag_metal_length(b: *mut Buffer) -> u64;
    pub fn ag_metal_read(b: *mut Buffer, offset: u64, dst: *mut c_void, bytes: u64) -> i32;
    pub fn ag_metal_write(b: *mut Buffer, offset: u64, src: *const c_void, bytes: u64) -> i32;
    pub fn ag_metal_begin(c: *mut Context, out: *mut *mut Frame) -> i32;
    pub fn ag_metal_dispatch(
        f: *mut Frame,
        k: *mut Pipeline,
        params: *const u32,
        src: View,
        base: View,
        out: View,
        pixels: u32,
        group: u32,
    ) -> i32;
    pub fn ag_metal_submit(f: *mut Frame, callback: Callback, user: *mut c_void) -> i32;
    pub fn ag_metal_poll(f: *mut Frame, out: *mut Timing) -> i32;
    pub fn ag_metal_wait(f: *mut Frame, out: *mut Timing) -> i32;
    pub fn ag_metal_frame_error(f: *mut Frame) -> *const c_char;
    pub fn ag_metal_from_surface(
        b: *mut Buffer,
        offset: u64,
        surface: *mut c_void,
        surface_offset: u64,
        bytes: u64,
    ) -> i32;
    pub fn ag_metal_to_surface(
        b: *mut Buffer,
        offset: u64,
        surface: *mut c_void,
        surface_offset: u64,
        bytes: u64,
    ) -> i32;
}
