//! Exercise the installed-style CLI. Do not mutate the test process environment.
use std::{
    fs,
    path::PathBuf,
    process::Command,
    sync::atomic::{AtomicUsize, Ordering},
};

struct Project(PathBuf);

impl Project {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "aeth-llvm-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        fs::write(
            root.join("probe.aeth"),
            "#[no_mangle] fn bump(x:i64)->i64 {x+1}\nfn main()->i32 {0}\n",
        )
        .unwrap();
        Self(root)
    }

    fn run(&self, args: &[&str], vars: &[(&str, &str)], ok: bool) -> String {
        let result = Command::new(env!("CARGO_BIN_EXE_aethc"))
            .current_dir(&self.0)
            .env_remove("AETHER_LLVM_CPU")
            .env_remove("AETHER_LLVM_VERSION")
            .envs(vars.iter().copied())
            .args(args)
            .output()
            .unwrap();
        assert_eq!(result.status.success(), ok, "{args:?} {vars:?} {result:?}");
        assert!(
            result.status.code().is_some(),
            "process crashed: {result:?}"
        );
        String::from_utf8(if ok { result.stdout } else { result.stderr }).unwrap()
    }
}

impl Drop for Project {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn llvm_output_flags_cannot_be_mixed() {
    let project = Project::new();
    for other in [
        "--emit-c",
        "--emit-ir",
        "--emit-llvm",
        "--emit-obj",
        "--strip",
    ] {
        project.run(&["probe.aeth", "--emit-bc", other], &[], false);
    }
    let diagnostic = project.run(&["probe.aeth", "--backend", "c", "--emit-bc"], &[], false);
    assert!(diagnostic.contains("--emit-bc requires --backend llvm"));
    assert!(!project.0.join("probe.bc").exists());
    // A project can still bootstrap with C despite an incompatible LLVM pin.
    fs::write(project.0.join(".aether-llvm"), "24\n").unwrap();
    project.run(&["probe.aeth", "--emit-c"], &[], true);
    assert!(project.0.join("probe.c").is_file());
}

#[cfg(not(any(feature = "llvm", feature = "llvm22", feature = "llvm23")))]
#[test]
fn llvm_unavailable_in_c_only() {
    let project = Project::new();
    assert!(project
        .run(&["--llvm-version"], &[], false)
        .contains("C-only"));
    assert!(project
        .run(
            &["probe.aeth", "--backend", "llvm", "--emit-bc"],
            &[],
            false
        )
        .contains("LLVM backend is not built"));
}

#[cfg(any(feature = "llvm", feature = "llvm22", feature = "llvm23"))]
#[test]
fn llvm_version_and_pin_precedence() {
    let p = Project::new();
    let version = p.run(&["--llvm-version"], &[], true);
    let pin = version.trim_end();
    let major = if cfg!(feature = "llvm") {
        "21"
    } else if cfg!(feature = "llvm22") {
        "22"
    } else {
        "23"
    };
    let patch = pin
        .strip_prefix(&format!("{major}.1."))
        .unwrap()
        .parse::<u32>()
        .unwrap();
    assert_eq!(pin, format!("{major}.1.{patch}"));
    assert!(p
        .run(&["--version"], &[], true)
        .contains(env!("CARGO_PKG_VERSION")));
    let file = p.0.join(".aether-llvm");
    let args = &["build", "probe.aeth", "--emit-llvm"];
    fs::write(&file, format!("{pin}\r\n")).unwrap();
    p.run(args, &[], true);
    fs::write(&file, "24\n").unwrap();
    // Discovery remains usable even when the linked version cannot compile the project.
    assert_eq!(p.run(&["--llvm-version"], &[], true), version);
    assert!(p.run(args, &[], false).contains(pin));
    p.run(args, &[("AETHER_LLVM_VERSION", major)], true);
    let previous = p.0.join("probe.ll");
    fs::write(&previous, "unchanged").unwrap();
    fs::write(&file, major).unwrap();
    let different_patch = format!("{major}.1.{}", patch + 1);
    assert!(p
        .run(args, &[("AETHER_LLVM_VERSION", &different_patch)], false)
        .contains(pin));
    for invalid in ["23.1", "+23", " 23", "023", "23.1.08", "23\r", "23\n\n", ""] {
        fs::write(&file, invalid).unwrap();
        assert!(p.run(args, &[], false).contains(".aether-llvm"));
    }
    fs::remove_file(&file).unwrap();
    fs::create_dir(&file).unwrap();
    assert!(p.run(args, &[], false).contains(".aether-llvm"));
    assert_eq!(fs::read_to_string(previous).unwrap(), "unchanged");
}

#[cfg(any(feature = "llvm", feature = "llvm22", feature = "llvm23"))]
#[test]
fn llvm_target_layout_cpu_and_emission() {
    let p = Project::new();
    for (target, machine) in [
        (
            "x86_64-unknown-linux-gnu",
            [0x7f, b'E', b'L', b'F'].as_slice(),
        ),
        ("aarch64-pc-windows-gnu", [0x64, 0xaa].as_slice()),
    ] {
        for opt in ["-O0", "-O2"] {
            p.run(
                &["probe.aeth", "--emit-llvm", "--target", target, opt],
                &[],
                true,
            );
            let ir = fs::read_to_string(p.0.join("probe.ll")).unwrap();
            assert!(
                ir.contains(&format!("target triple = \"{target}\"")),
                "{ir}"
            );
            assert!(ir.contains("target datalayout = \"e-"), "{ir}");
            p.run(
                &["probe.aeth", "--emit-bc", "--target", target, opt],
                &[],
                true,
            );
            assert!(fs::read(p.0.join("probe.bc"))
                .unwrap()
                .starts_with(b"BC\xc0\xde"));
            p.run(
                &["probe.aeth", "--emit-obj", "--target", target, opt],
                &[],
                true,
            );
            assert!(fs::read(p.0.join("probe.o")).unwrap().starts_with(machine));
        }
    }
    let target = if cfg!(target_arch = "aarch64") {
        "x86_64-unknown-linux-gnu"
    } else {
        "aarch64-unknown-linux-gnu"
    };
    let args = &["probe.aeth", "--emit-llvm", "--target", target];
    for invalid in ["native", "-bad", "bad,cpu"] {
        assert!(p
            .run(args, &[("AETHER_LLVM_CPU", invalid)], false)
            .contains("AETHER_LLVM_CPU"));
    }
    let cpu = if target.starts_with("x86_64") {
        "haswell"
    } else {
        "cortex-a53"
    };
    p.run(args, &[("AETHER_LLVM_CPU", cpu)], true);
    let ir = fs::read_to_string(p.0.join("probe.ll")).unwrap();
    assert!(ir.contains(&format!("\"target-cpu\"=\"{cpu}\"")), "{ir}");
    p.run(
        &["probe.aeth", "--emit-llvm"],
        &[("AETHER_LLVM_CPU", "native")],
        true,
    );
}

#[cfg(any(feature = "llvm", feature = "llvm22", feature = "llvm23"))]
#[test]
fn llvm_integer_to_pointer_uses_source_sign_and_target_width() {
    let p = Project::new();
    fs::write(
        p.0.join("address.aeth"),
        r#"
        #[no_mangle] fn signed(x:i8)->*u8 { x as *u8 }
        #[no_mangle] fn unsigned(x:u8)->*u8 { x as *u8 }
        fn main()->i32 {
            if (signed(-1) as u64) != ((-1 as i64) as *u8) as u64 {return 1;}
            if (unsigned(255) as u64) != 255 {return 2;}
            return 0;
        }
    "#,
    )
    .unwrap();
    for (target, width) in [
        ("x86_64-unknown-linux-gnu", 64),
        ("wasm32-unknown-unknown", 32),
    ] {
        p.run(
            &["address.aeth", "--emit-llvm", "-O0", "--target", target],
            &[],
            true,
        );
        let ir = fs::read_to_string(p.0.join("address.ll")).unwrap();
        for ext in ["sext", "zext"] {
            assert!(
                ir.lines().any(|line| line.contains(&format!("{ext} i8 "))
                    && line.ends_with(&format!(" to i{width}"))),
                "{ir}"
            );
        }
        assert!(!ir.contains("inttoptr i8 "), "{ir}");
    }
    for opt in ["-O0", "-O2"] {
        let exe = if cfg!(windows) {
            "address.exe"
        } else {
            "address"
        };
        p.run(&["build", "address.aeth", opt, "-o", exe], &[], true);
        assert_eq!(
            Command::new(p.0.join(exe)).status().unwrap().code(),
            Some(0)
        );
    }
}
