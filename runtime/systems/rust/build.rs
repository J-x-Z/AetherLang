use std::{env, path::PathBuf};

fn main() {
    println!("cargo:rerun-if-env-changed=AETHER_SYSTEMS_SDK");
    let root = env::var_os("AETHER_SYSTEMS_SDK")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap()).join(".."));
    let lib = root
        .join("lib")
        .canonicalize()
        .expect("missing Systems SDK lib directory");
    println!("cargo:rustc-link-search=native={}", lib.display());
    let msvc = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    let link = |name: &str| {
        let file = format!("libaether_{name}.a");
        let path = lib.join(&file);
        assert!(
            path.is_file(),
            "missing Systems SDK archive {}",
            path.display()
        );
        println!("cargo:rerun-if-changed={}", path.display());
        if msvc {
            println!("cargo:rustc-link-lib=static:+verbatim={file}");
        } else {
            println!("cargo:rustc-link-lib=static=aether_{name}");
        }
    };
    if cfg!(feature = "ir") {
        link("ir");
    }
    if cfg!(feature = "queue") {
        link("queue");
        if env::var_os("CARGO_CFG_UNIX").is_some() {
            println!("cargo:rustc-link-lib=pthread");
        }
    }
    if cfg!(feature = "devices") {
        link("devices");
        link("device");
    }
}
