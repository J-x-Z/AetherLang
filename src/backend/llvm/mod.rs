//! LLVM backend. The selected C API is isolated in compat.
#![allow(unused_imports, dead_code)]

mod compat;
mod llvm_codegen;

pub use compat::{linked_version, target_triple};
pub use llvm_codegen::LLVMCodeGen;

#[test]
fn linked_llvm_matches_selected_feature() {
    let (major, minor, _) = linked_version();
    assert_eq!((major, minor), (compat::SELECTED_MAJOR, 1));
}
