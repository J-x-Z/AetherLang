fn main() {
    let sdk = std::env::var("AETHER_LTO_SDK").expect("set AETHER_LTO_SDK to the QueueKit directory");
    println!("cargo:rerun-if-env-changed=AETHER_LTO_SDK");
    println!("cargo:rerun-if-changed={sdk}/lib/libQueueKit.a");
    println!("cargo:rustc-link-search=native={sdk}/lib");
    println!("cargo:rustc-link-lib=static=QueueKit");
    println!("cargo:rustc-check-cfg=cfg(reference)");
}
