//! The only selection point for LLVM C bindings. These are distinct native
//! ABIs even where the Rust declarations match. Never mix their handles.
#[cfg(any(
    all(feature = "llvm", feature = "llvm22"),
    all(feature = "llvm", feature = "llvm23"),
    all(feature = "llvm22", feature = "llvm23")
))]
compile_error!("select exactly one LLVM version with --no-default-features --features llvm21, llvm22 or llvm23");

#[cfg(feature = "llvm")]
pub(super) use llvm_sys as api;
#[cfg(all(feature = "llvm22", not(feature = "llvm")))]
pub(super) use llvm_sys_22 as api;
#[cfg(all(feature = "llvm23", not(any(feature = "llvm", feature = "llvm22"))))]
pub(super) use llvm_sys_23 as api;

use crate::utils::{Error, Result};
use api::analysis::*;
use api::core::*;
use api::prelude::*;
use api::target::*;
use api::target_machine::*;
use api::transforms::pass_builder::*;
use std::ffi::{c_char, CStr, CString};
use std::ptr;

// LLVM 24 needs its own binding and versioned audit of the C entry points
// below. A newer libLLVM must not fall through to a 23.x ABI.
pub(super) const SELECTED_MAJOR: u32 = if cfg!(feature = "llvm") {
    21
} else if cfg!(feature = "llvm22") {
    22
} else {
    23
};

pub fn linked_version() -> (u32, u32, u32) {
    let (mut major, mut minor, mut patch) = (0, 0, 0);
    unsafe { LLVMGetVersion(&mut major, &mut minor, &mut patch) };
    (major, minor, patch)
}

fn verify_pin(pin: &str, actual: (u32, u32, u32)) -> Result<()> {
    let numeric = |piece: &str| {
        (!piece.is_empty()
            && !(piece.len() > 1 && piece.starts_with('0'))
            && piece.bytes().all(|b| b.is_ascii_digit()))
        .then(|| piece.parse::<u32>().ok())
        .flatten()
    };
    let pieces: Vec<_> = pin.split('.').map(numeric).collect();
    let (major, minor, patch) = actual;
    match pieces.as_slice() {
        [Some(a)] if *a == major => Ok(()),
        [Some(a), Some(b), Some(c)] if (*a, *b, *c) == actual => Ok(()),
        [Some(_)] | [Some(_), Some(_), Some(_)] => Err(Error::CodeGen(format!(
            "LLVM {pin} requested, this seed compiler links LLVM {major}.{minor}.{patch}"
        ))),
        _ => Err(Error::CodeGen(
            "expected an LLVM major or MAJOR.MINOR.PATCH in AETHER_LLVM_VERSION or .aether-llvm"
                .into(),
        )),
    }
}

fn requested_version() -> Result<Option<String>> {
    use std::io::Read;
    if let Some(value) = std::env::var_os("AETHER_LLVM_VERSION").filter(|v| !v.is_empty()) {
        return value
            .into_string()
            .map(Some)
            .map_err(|_| Error::CodeGen("AETHER_LLVM_VERSION must contain ASCII digits".into()));
    }
    let path = std::path::Path::new(".aether-llvm");
    match path.metadata() {
        Ok(info) if info.is_file() => {}
        Ok(_) => return Err(Error::CodeGen(".aether-llvm must be a regular file".into())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound && !path.is_symlink() => {
            return Ok(None)
        }
        Err(e) => return Err(Error::CodeGen(format!("checking .aether-llvm: {e}"))),
    }
    let file = std::fs::File::open(path)
        .map_err(|e| Error::CodeGen(format!("opening .aether-llvm: {e}")))?;
    // Bound this read even for a malformed local file.
    let mut pin = String::new();
    file.take(33)
        .read_to_string(&mut pin)
        .map_err(|e| Error::CodeGen(format!("reading .aether-llvm: {e}")))?;
    if pin.len() > 32 {
        return Err(Error::CodeGen("invalid .aether-llvm length".into()));
    }
    if pin.ends_with('\n') {
        pin.pop();
        if pin.ends_with('\r') {
            pin.pop();
        }
    }
    Ok(Some(pin))
}

fn valid_cpu(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 63
        && name.as_bytes()[0].is_ascii_alphanumeric()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
}

fn native_target(triple: &str) -> bool {
    let arch = triple.split('-').next().unwrap_or_default();
    let host = std::env::consts::ARCH;
    let same_arch = arch == host
        || (host == "aarch64" && arch == "arm64")
        || (host == "x86" && matches!(arch, "i386" | "i586" | "i686"));
    same_arch
        && triple
            .split('-')
            .any(|component| match std::env::consts::OS {
                "macos" => component.starts_with("macos") || component.starts_with("darwin"),
                os => component == os,
            })
}

pub(super) fn selected_cpu(triple: &str) -> Result<CString> {
    let Some(value) = std::env::var_os("AETHER_LLVM_CPU").filter(|v| !v.is_empty()) else {
        return Ok(c"generic".to_owned());
    };
    let value = value
        .into_string()
        .map_err(|_| Error::CodeGen("AETHER_LLVM_CPU must be ASCII".into()))?;
    if !valid_cpu(&value) {
        return Err(Error::CodeGen(
            "AETHER_LLVM_CPU must match [A-Za-z0-9][A-Za-z0-9_.-]{0,62}".into(),
        ));
    }
    if value != "native" {
        return Ok(CString::new(value).unwrap());
    }
    if !native_target(triple) {
        return Err(Error::CodeGen(format!(
            "AETHER_LLVM_CPU=native cannot be used for cross target '{triple}'"
        )));
    }
    let host = unsafe { message(LLVMGetHostCPUName(), "") };
    if !valid_cpu(&host) {
        return Err(Error::CodeGen(
            "LLVM did not identify a valid host CPU".into(),
        ));
    }
    Ok(CString::new(host).unwrap())
}

pub(super) unsafe fn cpu_attribute(function: LLVMValueRef, cpu: &CStr) {
    if cpu != c"generic" {
        LLVMAddTargetDependentFunctionAttr(function, c"target-cpu".as_ptr(), cpu.as_ptr());
    }
}

fn check_version() -> Result<()> {
    let (major, minor, patch) = linked_version();
    if (major, minor) != (SELECTED_MAJOR, 1) {
        return Err(Error::CodeGen(format!(
            "LLVM {SELECTED_MAJOR}.1 bindings loaded LLVM {major}.{minor}.{patch}"
        )));
    }
    if let Some(pin) = requested_version()? {
        verify_pin(&pin, (major, minor, patch))?;
    }
    Ok(())
}

// LLVM message strings, LLVMErrorRef messages and memory buffers each have
// their own release API. Release even an empty verifier message on success.
unsafe fn message(raw: *mut c_char, fallback: &str) -> String {
    if raw.is_null() {
        return fallback.to_owned();
    }
    let value = CStr::from_ptr(raw).to_string_lossy().into_owned();
    LLVMDisposeMessage(raw);
    value
}

pub fn target_triple(target: &str) -> Result<String> {
    if target != "native" {
        return Ok(target.to_owned());
    }
    let triple = unsafe { message(LLVMGetDefaultTargetTriple(), "") };
    if triple.is_empty() {
        return Err(Error::CodeGen("LLVM did not report a native target".into()));
    }
    Ok(triple)
}

pub(super) fn init_targets() {
    // Registration mutates the process-wide registry, not the private context.
    static REGISTER: std::sync::Once = std::sync::Once::new();
    REGISTER.call_once(|| unsafe {
        LLVM_InitializeAllTargetInfos();
        LLVM_InitializeAllTargets();
        LLVM_InitializeAllTargetMCs();
        LLVM_InitializeAllAsmParsers();
        LLVM_InitializeAllAsmPrinters();
    });
}

pub(super) unsafe fn initialize_target(
    module: LLVMModuleRef,
    triple: &str,
    opt_level: u8,
    cpu: &CStr,
) -> Result<(LLVMTargetMachineRef, LLVMTargetDataRef)> {
    check_version()?;
    init_targets();
    let strict = crate::backend::system_attributes::bare_aarch64(triple);
    // Linux hosted toolchains commonly link PIE. Keep freestanding defaults.
    let relocation = if triple.split('-').any(|part| part == "linux") {
        LLVMRelocMode::LLVMRelocPIC
    } else {
        LLVMRelocMode::LLVMRelocDefault
    };
    let name = CString::new(triple).map_err(|_| Error::CodeGen("invalid target triple".into()))?;
    let mut target = ptr::null_mut();
    let mut error = ptr::null_mut();
    if LLVMGetTargetFromTriple(name.as_ptr(), &mut target, &mut error) != 0 {
        return Err(Error::CodeGen(message(error, "LLVM target lookup failed")));
    }
    let level = match opt_level {
        0 => LLVMCodeGenOptLevel::LLVMCodeGenLevelNone,
        1 => LLVMCodeGenOptLevel::LLVMCodeGenLevelLess,
        2 => LLVMCodeGenOptLevel::LLVMCodeGenLevelDefault,
        _ => LLVMCodeGenOptLevel::LLVMCodeGenLevelAggressive,
    };
    let features = if strict { c"+strict-align" } else { c"" };
    let machine = LLVMCreateTargetMachine(
        target,
        name.as_ptr(),
        cpu.as_ptr(),
        features.as_ptr(),
        level,
        relocation,
        LLVMCodeModel::LLVMCodeModelDefault,
    );
    if machine.is_null() {
        return Err(Error::CodeGen(format!(
            "cannot create LLVM target machine for '{triple}'"
        )));
    }
    let data = LLVMCreateTargetDataLayout(machine);
    if data.is_null() {
        LLVMDisposeTargetMachine(machine);
        return Err(Error::CodeGen(format!(
            "no LLVM data layout for '{triple}'"
        )));
    }
    // Set both before ABI classification and all pass pipelines, including O0.
    LLVMSetTarget(module, name.as_ptr());
    LLVMSetModuleDataLayout(module, data);
    Ok((machine, data))
}

pub(super) unsafe fn verify(module: LLVMModuleRef) -> Result<()> {
    let mut error = ptr::null_mut();
    if LLVMVerifyModule(
        module,
        LLVMVerifierFailureAction::LLVMReturnStatusAction,
        &mut error,
    ) != 0
    {
        return Err(Error::CodeGen(message(error, "LLVM verification failed")));
    }
    if !error.is_null() {
        LLVMDisposeMessage(error);
    }
    Ok(())
}

unsafe fn run_passes(
    module: LLVMModuleRef,
    machine: LLVMTargetMachineRef,
    passes: &CStr,
) -> Result<()> {
    let options = LLVMCreatePassBuilderOptions();
    let error = LLVMRunPasses(module, passes.as_ptr(), machine, options);
    LLVMDisposePassBuilderOptions(options);
    if !error.is_null() {
        let raw = api::error::LLVMGetErrorMessage(error);
        let detail = CStr::from_ptr(raw).to_string_lossy().into_owned();
        api::error::LLVMDisposeErrorMessage(raw);
        return Err(Error::CodeGen(format!(
            "LLVM optimization failed: {detail}"
        )));
    }
    Ok(())
}

pub(super) unsafe fn optimize(
    module: LLVMModuleRef,
    machine: LLVMTargetMachineRef,
    level: u8,
) -> Result<()> {
    // A whole-array load/store can exhaust x86 instruction selection even
    // without optimization. Use the same new-PM function adapter at every level.
    let pipeline = match level {
        0 => c"function(memcpyopt)",
        1 => c"function(memcpyopt),default<O1>",
        2 => c"function(memcpyopt),default<O2>",
        _ => c"function(memcpyopt),default<O3>",
    };
    run_passes(module, machine, pipeline)?;
    verify(module)
}

unsafe fn take_buffer(raw: LLVMMemoryBufferRef) -> Result<Vec<u8>> {
    if raw.is_null() {
        return Err(Error::CodeGen("LLVM returned no output buffer".into()));
    }
    let len = LLVMGetBufferSize(raw);
    let start = LLVMGetBufferStart(raw).cast::<u8>();
    if start.is_null() || len == 0 || len > isize::MAX as usize {
        LLVMDisposeMemoryBuffer(raw);
        return Err(Error::CodeGen("invalid LLVM output buffer".into()));
    }
    let bytes = std::slice::from_raw_parts(start, len).to_vec();
    LLVMDisposeMemoryBuffer(raw);
    Ok(bytes)
}

pub(super) unsafe fn bitcode(module: LLVMModuleRef) -> Result<Vec<u8>> {
    take_buffer(api::bit_writer::LLVMWriteBitcodeToMemoryBuffer(module))
}

pub(super) unsafe fn object(
    module: LLVMModuleRef,
    machine: LLVMTargetMachineRef,
) -> Result<Vec<u8>> {
    let mut buffer = ptr::null_mut();
    let mut error = ptr::null_mut();
    if LLVMTargetMachineEmitToMemoryBuffer(
        machine,
        module,
        LLVMCodeGenFileType::LLVMObjectFile,
        &mut error,
        &mut buffer,
    ) != 0
    {
        return Err(Error::CodeGen(message(
            error,
            "LLVM object emission failed",
        )));
    }
    take_buffer(buffer)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn llvm_cpu_and_version_boundaries() {
        for ok in [
            "generic",
            "native",
            "apple-m4",
            "x86-64-v3",
            "cortex-a53",
            &"a".repeat(63),
        ] {
            assert!(valid_cpu(ok), "{ok}");
        }
        for bad in [
            "",
            " ",
            ".foo",
            "-x",
            "_x",
            "a,b",
            "a\n",
            "α",
            &"a".repeat(64),
        ] {
            assert!(!valid_cpu(bad), "{bad}");
        }
        for good in ["23", "23.1.8"] {
            verify_pin(good, (23, 1, 8)).unwrap();
        }
        for bad in ["24", "23.1", "23.1.7", "٢٣", "23.1.8.0", "23\n"] {
            assert!(verify_pin(bad, (23, 1, 8)).is_err(), "{bad}");
        }
    }

    #[test]
    fn llvm_pass_error_is_recoverable_and_bitcode_retains_target() {
        unsafe {
            let ctx = LLVMContextCreate();
            let module = LLVMModuleCreateWithNameInContext(c"roundtrip".as_ptr(), ctx);
            let triple = "x86_64-unknown-linux-gnu";
            let (machine, layout) = initialize_target(module, triple, 2, c"generic").unwrap();
            let error = run_passes(module, machine, c"no-such-aether-pass").unwrap_err();
            assert!(error.to_string().contains("no-such-aether-pass"));
            for level in 0..=3 {
                optimize(module, machine, level).unwrap();
            }
            let bytes = bitcode(module).unwrap();
            let buffer = LLVMCreateMemoryBufferWithMemoryRangeCopy(
                bytes.as_ptr().cast(),
                bytes.len(),
                c"probe.bc".as_ptr(),
            );
            let mut parsed = ptr::null_mut();
            let status = api::bit_reader::LLVMParseBitcodeInContext2(ctx, buffer, &mut parsed);
            LLVMDisposeMemoryBuffer(buffer);
            assert_eq!(status, 0);
            verify(parsed).unwrap();
            assert_eq!(
                CStr::from_ptr(LLVMGetTarget(parsed)).to_bytes(),
                triple.as_bytes()
            );
            let parsed_layout = CStr::from_ptr(LLVMGetDataLayoutStr(parsed));
            assert!(!parsed_layout.is_empty());
            assert_eq!(parsed_layout, CStr::from_ptr(LLVMGetDataLayoutStr(module)));
            LLVMDisposeModule(parsed);
            LLVMDisposeModule(module);
            LLVMDisposeTargetData(layout);
            LLVMDisposeTargetMachine(machine);
            LLVMContextDispose(ctx);
        }
    }
}
