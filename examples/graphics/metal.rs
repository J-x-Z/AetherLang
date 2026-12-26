// Pass the trusted Metal source emitted from metal.aeth. See docs/GFX_METAL.md.
mod ag_metal;
use ag_metal::*;
use std::ffi::CStr;
use std::ptr::null_mut;

struct Owned<T>(*mut T);
impl<T> Drop for Owned<T> {
    fn drop(&mut self) {
        unsafe { ag_metal_release(self.0.cast()) }
    }
}

fn check(status: i32) -> Result<(), String> {
    if status == AG_METAL_OK {
        Ok(())
    } else {
        let reason = unsafe { CStr::from_ptr(ag_metal_strerror(status)) };
        Err(reason.to_string_lossy().into_owned())
    }
}

fn main() -> Result<(), String> {
    const N: u32 = 73;
    let path = std::env::args_os()
        .nth(1)
        .ok_or("usage: metal example.metal")?;
    let bytes = std::fs::read(path).map_err(|e| e.to_string())?;
    let mut context = Owned(null_mut());
    let mut kernel = Owned(null_mut());
    let mut buffer = Owned(null_mut());
    let mut frame = Owned(null_mut());
    let value: u32 = 23;
    let mut params = [0u32; AG_METAL_PARAMS];
    params[0] = 3;
    let mut timing = Timing::default();
    let mut stats = Stats::default();
    unsafe {
        if ag_metal_abi() != AG_METAL_ABI {
            return Err("incompatible Metal ABI".into());
        }
        check(ag_metal_open(null_mut(), null_mut(), 4, 2, &mut context.0))?;
        check(ag_metal_specialize(
            context.0,
            bytes.as_ptr().cast(),
            bytes.len() as u64,
            AG_METAL_ASYNC,
            &value,
            1,
            &mut kernel.0,
        ))?;
        // CPU initialization can overlap pipeline compilation. End the mutable
        // borrow before recording any GPU operation against the shared buffer.
        check(ag_metal_alloc(context.0, u64::from(N) * 8, &mut buffer.0))?;
        {
            let data = ag_metal_contents(buffer.0).cast::<u32>();
            if data.is_null() {
                return Err("cannot map input".into());
            }
            for i in 0..N {
                data.add(i as usize).write(i * 7);
            }
        }
        let source = View {
            buffer: buffer.0,
            offset: 0,
            count: N,
        };
        let output = View {
            offset: N,
            ..source
        };
        if ag_metal_pipeline_wait(kernel.0, null_mut()) != AG_METAL_OK {
            return Err(CStr::from_ptr(ag_metal_pipeline_error(kernel.0))
                .to_string_lossy()
                .into_owned());
        }
        check(ag_metal_begin(context.0, &mut frame.0))?;
        check(ag_metal_dispatch(
            frame.0,
            kernel.0,
            params.as_ptr(),
            source,
            source,
            output,
            N,
            64,
        ))?;
        check(ag_metal_submit(frame.0, None, null_mut()))?;
        check(ag_metal_wait(frame.0, &mut timing))?;
        let data = ag_metal_contents(buffer.0).cast::<u32>();
        if data.is_null() {
            return Err("cannot map output".into());
        }
        for i in 0..N {
            if data.add((N + i) as usize).read() != i * 7 / params[0] + value {
                return Err(format!("mismatch at {i}"));
            }
        }
        check(ag_metal_get_stats(context.0, &mut stats))?;
    }
    println!(
        "checked={N} dispatches={} payload_copy_bytes={} gpu_ns={}",
        timing.dispatches,
        stats.read_bytes + stats.write_bytes,
        timing.gpu_ns
    );
    Ok(())
}
