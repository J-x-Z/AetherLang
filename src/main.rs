//! AetherLang compiler driver: one frontend for checking and building.
mod asm_template;
mod intrinsics;
mod frontend;
mod middle;
mod backend;
mod types;
mod utils;
mod stdlib;
mod ai_ir;
mod feedback;
mod lsp;
mod script;
mod driver_output;

use clap::{Parser, Subcommand, ValueEnum};
use std::{fs, path::{Path, PathBuf}, process::{self, Command}};
use frontend::{resolve::{ModuleSearch, Resolver}, session::{Session, Diagnostic}};
use middle::{ir_gen::IRGenerator, optimize::Optimizer, ir_printer::print_ir};
use backend::CCodeGen;
use driver_output::{write, OutputFile};
#[cfg(any(feature = "llvm", feature = "llvm22", feature = "llvm23"))]
use backend::codegen::CodeGen;

#[derive(Clone, Copy, Debug, ValueEnum)]
enum Backend { C, Llvm }

#[derive(Clone, Copy, Debug, ValueEnum)]
enum ErrorFormat { Human, Json }

#[derive(Parser, Debug)]
#[command(name = "aethc", version, about = "AetherLang compiler",
          after_help = "For graphics, use aether-graphics plan|inspect|replay or devicec core|metal|metal-render|metal-pixel|vulkan SOURCE OUTPUT.\nSystems SDK tools: aether-vdevice, aether-protocol, aether-blocks, aether-dx, aether-profile.\nSurface SDK tools: aether-protocol wayland check|compat|generate, aether-transport, aether-input.")]
struct Cli {
    #[command(subcommand)]
    command: Option<Commands>,
    /// Print the linked LLVM version as MAJOR.MINOR.PATCH
    #[arg(long, exclusive = true)]
    llvm_version: bool,
    #[arg(value_name = "FILE")]
    input: Option<PathBuf>,
    /// Output file (also applies to --emit-ir and --emit-c)
    #[arg(short, long, global = true)]
    output: Option<PathBuf>,
    #[arg(long, global = true, conflicts_with_all = ["emit_ir", "emit_obj", "emit_llvm"])]
    emit_c: bool,
    #[arg(long, global = true, conflicts_with_all = ["emit_obj", "emit_llvm"])]
    emit_ir: bool,
    /// Emit an object file without linking
    #[arg(long, global = true)]
    emit_obj: bool,
    /// Emit verified LLVM IR after optimization (requires the LLVM backend)
    #[arg(long, global = true, conflicts_with = "emit_obj")]
    emit_llvm: bool,
    /// Emit verified LLVM bitcode after optimization (requires the LLVM backend)
    #[arg(long, alias = "emit-bitcode", global = true,
          conflicts_with_all = ["emit_c", "emit_ir", "emit_llvm", "emit_obj"])]
    emit_bc: bool,
    #[arg(short = 'O', default_value_t = 0, global = true, value_parser = clap::value_parser!(u8).range(0..=3))]
    opt_level: u8,
    /// Strip a hosted executable at link time (macOS, Linux or MinGW)
    #[arg(long, global = true)]
    strip: bool,
    #[arg(long, value_enum, default_value = default_backend(), global = true)]
    backend: Backend,
    #[arg(long, default_value = "native", global = true)]
    target: String,
    #[arg(long, global = true)]
    linker_script: Option<PathBuf>,
    /// Additional module search directory (repeatable)
    #[arg(short = 'I', long = "module-path", global = true)]
    module_paths: Vec<PathBuf>,
    /// Bind a module name to an exact .aeth source file (repeatable)
    #[arg(long = "module", value_name = "NAME=FILE", global = true)]
    modules: Vec<String>,
    /// Installation prefix containing stdlib/ or lib/aetherlang/stdlib/
    #[arg(long, global = true)]
    sysroot: Option<PathBuf>,
    /// C compiler/linker executable; defaults to CC, then clang/gcc/cc
    #[arg(long, global = true)]
    cc: Option<PathBuf>,
    #[arg(short, long, global = true)]
    quiet: bool,
    /// Diagnostic output format (stable codes and UTF-8 spans in JSON mode)
    #[arg(long, value_enum, default_value = "human", global = true)]
    error_format: ErrorFormat,
    /// Additional native object or archive to link (repeatable)
    #[arg(long, global = true)]
    link_object: Vec<PathBuf>,
    /// Native library name passed to the linker (repeatable)
    #[arg(short = 'l', long, global = true)]
    link_library: Vec<String>,
}

#[derive(Subcommand, Debug)]
enum Commands {
    /// Compile and link a source file (.aeth or .ath)
    Build { input: PathBuf },
    /// Parse, resolve imports and type-check without generating code
    Check { input: PathBuf },
    /// Emit resolved symbols and references as JSON
    Symbols { input: PathBuf },
    /// Serve the Language Server Protocol over stdin/stdout
    Lsp,
    Version,
}

fn default_backend() -> &'static str { if cfg!(any(feature = "llvm", feature = "llvm22", feature = "llvm23")) { "llvm" } else { "c" } }

fn main() {
    env_logger::init();
    let mut cli = Cli::parse();
    // LLVM's target machine treats a three-part arch-os-abi as
    // arch-vendor-os, silently emitting ELF for a Windows request.
    if let Some((arch, suffix)) = cli.target.split_once('-') {
        if arch == "aarch64" && suffix == "w64-windows-gnu" {
            cli.target = "aarch64-pc-windows-gnu".into();
        } else if matches!(suffix, "windows-gnu" | "windows-msvc" | "windows-gnullvm") {
            cli.target = format!("{arch}-pc-{suffix}");
        } else if matches!(suffix, "linux-gnu" | "linux-musl") {
            cli.target = format!("{arch}-unknown-{suffix}");
        }
    }
    let format = cli.error_format;
    // Debug visitors have large stack frames. Legal postfix chains can still
    // reach the depth limit, and the Windows main stack can be as small as 1 MiB.
    // Reserve address space for this invocation, never change host limits.
    let result = if cfg!(any(debug_assertions, windows)) {
        std::thread::Builder::new()
            .name("aethc".into())
            .stack_size(if cfg!(debug_assertions) { 64 << 20 } else { 8 << 20 })
            .spawn(move || run(&cli))
            .map_err(|err| Diagnostic::from(format!("cannot start compiler worker: {err}")))
            .and_then(|worker| worker.join().unwrap_or_else(|panic| std::panic::resume_unwind(panic)))
    } else {
        run(&cli)
    };
    if let Err(error) = result {
        match format {
            ErrorFormat::Human => eprintln!("error: {}", error.render()),
            ErrorFormat::Json => eprintln!("{}", serde_json::to_string(&error).expect("serializable diagnostic")),
        }
        process::exit(1);
    }
}

fn run(cli: &Cli) -> Result<(), Diagnostic> {
    if cli.llvm_version {
        #[cfg(any(feature = "llvm", feature = "llvm22", feature = "llvm23"))]
        {
            let (major, minor, patch) = backend::llvm::linked_version();
            println!("{major}.{minor}.{patch}");
            return Ok(());
        }
        #[cfg(not(any(feature = "llvm", feature = "llvm22", feature = "llvm23")))]
        return Err("LLVM is unavailable in this C-only build".into());
    }
    if cli.strip && (cli.emit_ir || cli.emit_llvm || cli.emit_bc || cli.emit_obj || cli.emit_c ||
        cli.linker_script.is_some() || !matches!(&cli.command, None | Some(Commands::Build { .. }))) {
        return Err("--strip requires a hosted executable build".into());
    }
    let llvm_backend = matches!(cli.backend, Backend::Llvm) && !cli.emit_c && !cli.emit_ir;
    let (input, check) = match &cli.command {
        Some(Commands::Build { input }) => (input, false),
        Some(Commands::Check { input }) => (input, true),
        Some(Commands::Lsp) => return lsp::serve(module_search(cli)?, cli.target.clone(), llvm_backend).map_err(Diagnostic::from),
        Some(Commands::Symbols { input }) => (input, true),
        Some(Commands::Version) => { println!("aethc {}", env!("CARGO_PKG_VERSION")); return Ok(()); }
        None => (cli.input.as_ref().ok_or("no input file; use aethc build <FILE> or aethc check <FILE>")?, false),
    };
    let source = fs::read_to_string(input).map_err(|e| format!("{}: {e}", input.display()))?;
    let symbols = matches!(cli.command, Some(Commands::Symbols { .. }));
    let session = Session::parse_for_target(input, source, module_search(cli)?, Default::default(), &cli.target, symbols)?;
    let facts = session.check(&cli.target, llvm_backend)?;
    if symbols {
        println!("{}", serde_json::to_string(&frontend::symbols::SymbolIndex::new(&session, Some(&facts))).expect("serializable symbols"));
        return Ok(());
    }
    if check {
        if !cli.quiet && matches!(cli.error_format, ErrorFormat::Human) { println!("Checked {}", input.display()); }
        return Ok(());
    }
    let resolver = &session.resolver;
    let mut ir = IRGenerator::new(input.file_stem().and_then(|s| s.to_str()).unwrap_or("module"))
        .with_semantic_facts(facts)
        .generate(&session.program).map_err(|e| session.diagnostic(&e))?;
    if cli.opt_level > 0 { Optimizer::new().optimize(&mut ir); }
    if cli.emit_ir {
        let output = cli.output.clone().unwrap_or_else(|| input.with_extension("ir"));
        protect_sources(&resolver, &output)?;
        write(&output, print_ir(&ir).as_bytes())?;
        if !cli.quiet { println!("IR: {}", output.display()); }
        return Ok(());
    }
    let output = cli.output.clone().unwrap_or_else(|| {
        if cli.emit_c { input.with_extension("c") }
        else if cli.emit_obj { input.with_extension("o") }
        else if cli.emit_llvm { input.with_extension("ll") }
        else if cli.emit_bc { input.with_extension("bc") }
        else { input.with_extension(if cfg!(windows) { "exe" } else { "" }) }
    });
    protect_sources(&resolver, &output)?;
    if (cli.emit_llvm || cli.emit_bc) && matches!(cli.backend, Backend::C) {
        let flag = if cli.emit_bc { "--emit-bc" } else { "--emit-llvm" };
        return Err(format!("{flag} requires --backend llvm").into());
    }
    let target = effective_target(&cli.target)?;
    if cli.strip && target.macos_deployment.is_none() && !is_linux_target(&target.triple)
        && !is_mingw_target(&target.triple) {
        return Err("--strip requires a macOS, Linux or MinGW executable link".into());
    }
    if cli.emit_c || matches!(cli.backend, Backend::C) {
        let c = CCodeGen::new(&target.triple).generate_source(&ir).map_err(|e| e.to_string())?;
        if cli.emit_c { write(&output, c.as_bytes())?; }
        else {
            let temp = OutputFile::temporary("c", c.as_bytes())?;
            native_compile(cli, &target, &temp.path, &output, cli.emit_obj, &ir)?;
        }
    } else {
        #[cfg(any(feature = "llvm", feature = "llvm22", feature = "llvm23"))]
        {
            let triple = backend::llvm::target_triple(&target.triple).map_err(|e| e.to_string())?;
            let mut codegen = backend::llvm::LLVMCodeGen::new(&triple).with_opt_level(cli.opt_level);
            if cli.emit_llvm {
                let text = codegen.generate_llvm_ir(&ir).map_err(|e| e.to_string())?;
                write(&output, text.as_bytes())?;
            } else if cli.emit_bc {
                let bytes = codegen.generate_bitcode(&ir).map_err(|e| e.to_string())?;
                write(&output, &bytes)?;
            } else {
                let bytes = codegen.generate(&ir).map_err(|e| e.to_string())?;
                if cli.emit_obj { write(&output, &bytes)?; }
                else {
                    let temp = OutputFile::temporary("o", &bytes)?;
                    native_compile(cli, &target, &temp.path, &output, false, &ir)?;
                }
            }
        }
        #[cfg(not(any(feature = "llvm", feature = "llvm22", feature = "llvm23")))]
        return Err("LLVM backend is not built. Use --backend c or rebuild with --no-default-features --features llvm21, llvm22 or llvm23".into());
    }
    if !cli.quiet { println!("Output: {}", output.display()); }
    Ok(())
}

fn module_search(cli: &Cli) -> Result<ModuleSearch, String> {
    let mut search = search_paths(cli)?;
    for specification in &cli.modules { search.add_module(specification)?; }
    Ok(search)
}

fn search_paths(cli: &Cli) -> Result<ModuleSearch, String> {
    let mut paths = ModuleSearch::default();
    let windows = intrinsics::windows_target(&cli.target);
    // An explicit stdlib path must select the same adapters as --sysroot.
    // Do not search arbitrary application subdirectories named windows.
    let mut add_library = |library: PathBuf| {
        paths.add_root(library, windows);
    };
    cli.module_paths.iter().cloned().for_each(&mut add_library);
    if let Some(env) = std::env::var_os("AETHER_PATH") {
        std::env::split_paths(&env).for_each(&mut add_library);
    }
    let library_at = |prefix: &Path| {
        [prefix.join("stdlib"), prefix.join("lib/aetherlang/stdlib")]
            .into_iter().find(|path| path.is_dir())
    };
    if let Some(prefix) = &cli.sysroot {
        let library = library_at(prefix).ok_or_else(|| format!(
            "sysroot {} has no stdlib/ or lib/aetherlang/stdlib/ directory", prefix.display()))?;
        add_library(library);
        return Ok(paths);
    }
    // Darwin may retain executable or directory symlinks in current_exe().
    // Discover libraries beside the real tool, rather than beside its alias.
    let executable = std::env::current_exe().and_then(fs::canonicalize)
        .map_err(|e| format!("locating compiler installation: {e}"))?;
    if let Some(directory) = executable.parent() {
        let installed = library_at(directory).or_else(|| {
            if directory.file_name().is_some_and(|name| name == "bin") {
                directory.parent().and_then(library_at)
            } else { None }
        });
        if let Some(library) = installed {
            add_library(library);
            return Ok(paths);
        }
    }
    // Only the actual Cargo profile executable may use developer sources.
    // In particular, copied installations/test prefixes anywhere below target/
    // must not silently borrow a different checkout's library.
    // Distribution seeds use the installed SDK lookup above. Keep the
    // checkout fallback and its path literals confined to developer builds.
    const DEV_ROOTS: Option<(&str, Option<&str>)> = match option_env!("AETHER_PACKAGED_SEED") {
        Some(_) => None,
        None => Some((env!("CARGO_MANIFEST_DIR"), option_env!("CARGO_TARGET_DIR"))),
    };
    let Some((manifest, target)) = DEV_ROOTS else { return Ok(paths); };
    let manifest = PathBuf::from(manifest);
    let build_root = target.map(PathBuf::from).unwrap_or_else(|| manifest.join("target"));
    let build_root = if build_root.is_absolute() { build_root } else { manifest.join(build_root) };
    if let Ok(build_root) = fs::canonicalize(build_root) {
        let filename = format!("aethc{}", std::env::consts::EXE_SUFFIX);
        if ["debug", "release"].iter().any(|profile| {
            fs::canonicalize(build_root.join(profile))
                .is_ok_and(|directory| executable == directory.join(&filename))
        }) {
            add_library(manifest.join("stdlib"));
        }
    }
    Ok(paths)
}

fn protect_sources(resolver: &Resolver, output: &Path) -> Result<(), String> {
    for source in &resolver.sources {
        let same_path = source.path == output || match (fs::canonicalize(&source.path), fs::canonicalize(output)) {
            (Ok(a), Ok(b)) => a == b,
            _ => false,
        };
        #[cfg(unix)]
        let same_file = {
            use std::os::unix::fs::MetadataExt;
            match (fs::metadata(&source.path), fs::metadata(output)) {
                (Ok(a), Ok(b)) => a.dev() == b.dev() && a.ino() == b.ino(),
                _ => false,
            }
        };
        #[cfg(not(unix))]
        let same_file = false;
        if same_path || same_file {
            return Err(format!("output must not overwrite an input source: {}", source.path.display()));
        }
    }
    Ok(())
}

fn native_compile(cli: &Cli, target: &EffectiveTarget, input: &Path, output: &Path, object: bool, ir: &middle::ir::IRModule) -> Result<(), String> {
    let staged = OutputFile::new(output)?;
    let compilers = if let Some(cc) = cli.cc.clone().or_else(|| std::env::var_os("CC").map(PathBuf::from)) { vec![cc] }
        else { ["clang", "gcc", "cc"].iter().map(PathBuf::from).collect() };
    for compiler in &compilers {
        let mut command = Command::new(compiler);
        command.arg(format!("-O{}", cli.opt_level));
        if matches!(cli.backend, Backend::C) {
            backend::system_attributes::c_language_flags(&mut command);
        }
        backend::system_attributes::c_machine_flags(&mut command, &target.triple, ir);
        if target.pass_target { command.arg(format!("--target={}", target.triple)); }
        if let Some(version) = &target.macos_deployment {
            command.arg(format!("-mmacosx-version-min={version}"));
            // A versioned CLI target wins over a conflicting environment value.
            command.env("MACOSX_DEPLOYMENT_TARGET", version);
        }
        if let Some(sdk) = &target.sdk { command.arg("-isysroot").arg(sdk); }
        if object { command.arg("-c"); }
        command.arg(input).arg("-o").arg(&staged.path);
        if !object {
            // COFF symbols are separate from the PE export directory.
            // Mach-O and ELF keep global names for external ABI consumers.
            if cli.strip {
                command.arg(if is_mingw_target(&target.triple) { "-Wl,--strip-all" } else { "-Wl,-x,-S" });
            }
            if target.macos_deployment.is_some() {
                // Recent Apple linkers can choose a fresh LC_UUID even for
                // identical object bytes. Keep the UUID for dSYM matching.
                command.arg("-Wl,-reproducible");
                if ir.has_packed_relocations() { command.arg("-Wl,-no_fixup_chains"); }
            }
            command.args(&cli.link_object);
            for library in &cli.link_library { command.arg(format!("-l{}", library)); }
            if !ir.no_std && cli.linker_script.is_none() && is_linux_target(&target.triple) {
                // GNU ld resolves libm after the generated and user-supplied objects.
                command.arg("-lm");
            }
        }
        if let Some(script) = &cli.linker_script { command.arg("-T").arg(script).arg("-nostdlib"); }
        match command.output() {
            Ok(result) if result.status.success() => {
                // Linkers can succeed while diagnosing incompatible objects.
                // Quiet suppresses progress, never meaningful tool diagnostics.
                if !result.stderr.is_empty() { eprint!("{}", String::from_utf8_lossy(&result.stderr)); }
                return staged.publish(output);
            },
            Ok(result) => return Err(format!("{} failed ({}):\n{}{}", compiler.display(), result.status,
                String::from_utf8_lossy(&result.stdout), String::from_utf8_lossy(&result.stderr))),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(format!("starting {}: {e}", compiler.display())),
        }
    }
    Err(format!("no C compiler found (tried {}); set --cc or CC", compilers.iter().map(|p| p.display().to_string()).collect::<Vec<_>>().join(", ")))
}

/// One macOS deployment choice is shared by code generation and the C driver.
/// Darwin kernel versions are not macOS deployment versions; never derive one
/// from LLVM's host triple (which can be newer than the selected SDK).
struct EffectiveTarget {
    triple: String,
    pass_target: bool,
    macos_deployment: Option<String>,
    sdk: Option<PathBuf>,
}

fn is_mingw_target(target: &str) -> bool {
    if target == "native" { return cfg!(all(windows, target_env = "gnu")); }
    target.ends_with("-windows-gnu") || target.ends_with("-windows-gnullvm")
}

fn is_linux_target(target: &str) -> bool {
    use target_lexicon::{OperatingSystem, Triple};
    let triple = if target == "native" { Some(target_lexicon::HOST) } else { target.parse::<Triple>().ok() };
    triple.is_some_and(|triple| triple.operating_system == OperatingSystem::Linux)
}

fn deployment_version(value: &str) -> Result<String, String> {
    let parts = value.split('.').collect::<Vec<_>>();
    if parts.is_empty() || parts.len() > 3 || parts.iter().any(|part| part.is_empty()
        || !part.bytes().all(|byte| byte.is_ascii_digit()) || part.parse::<u16>().is_err()) {
        return Err(format!("invalid macOS deployment version '{value}'; use a numeric version such as 13.0"));
    }
    let mut numbers = parts.iter().map(|part| part.parse::<u16>().unwrap()).collect::<Vec<_>>();
    if numbers[0] < 10 { return Err(format!("invalid macOS deployment version '{value}'")); }
    while numbers.len() < 2 { numbers.push(0); }
    Ok(numbers.iter().map(u16::to_string).collect::<Vec<_>>().join("."))
}

fn macos_target(requested: &str) -> Result<Option<(String, Option<String>)>, String> {
    if requested == "native" {
        return Ok(if cfg!(target_os = "macos") {
            Some((format!("{}-apple-macosx", std::env::consts::ARCH), None))
        } else { None });
    }
    let Some((prefix, system)) = requested.split_once("-apple-") else { return Ok(None); };
    let version = if let Some(version) = system.strip_prefix("macosx") { version }
        else if let Some(version) = system.strip_prefix("macos") { version }
        else if system == "darwin" { "" }
        else if system.starts_with("darwin") {
            return Err("a versioned Darwin kernel triple is ambiguous for macOS deployment; use --target <arch>-apple-macosx<version>".into());
        } else { return Ok(None); };
    Ok(Some((format!("{prefix}-apple-macosx"), if version.is_empty() { None } else { Some(deployment_version(version)?) })))
}

/// Resolve an explicitly supplied SDK without running the host toolchain.
fn macos_sdk() -> Result<Option<PathBuf>, String> {
    if let Some(root) = std::env::var_os("SDKROOT").filter(|value| !value.is_empty()) {
        let root = PathBuf::from(root);
        if !root.is_dir() { return Err(format!("SDKROOT {} is not an SDK directory", root.display())); }
        return Ok(Some(root));
    }
    let developer = std::env::var_os("DEVELOPER_DIR").filter(|value| !value.is_empty()).map(PathBuf::from);
    let developer = developer.map(|path| {
        if path.extension().is_some_and(|extension| extension == "app") { path.join("Contents/Developer") } else { path }
    });
    let candidates = if let Some(developer) = developer {
        vec![developer.join("Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk"), developer.join("SDKs/MacOSX.sdk")]
    } else { vec![] };
    Ok(candidates.into_iter().find(|path| path.is_dir()))
}

fn sdk_deployment(sdk: &Path) -> Result<Option<String>, String> {
    let settings = sdk.join("SDKSettings.json");
    let text = match fs::read_to_string(&settings) {
        Ok(text) => text,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("reading {}: {error}", settings.display())),
    };
    let settings: serde_json::Value = serde_json::from_str(&text)
        .map_err(|error| format!("reading {}: {error}", settings.display()))?;
    if let Some(targets) = settings.get("SupportedTargets") {
        if targets.get("macosx").is_none() && targets.get("macos").is_none() {
            return Err(format!("SDK {} does not support a macOS target", sdk.display()));
        }
    }
    let version = settings.pointer("/SupportedTargets/macosx/DefaultDeploymentTarget")
        .or_else(|| settings.pointer("/SupportedTargets/macos/DefaultDeploymentTarget"))
        .or_else(|| settings.get("DefaultDeploymentTarget"))
        .or_else(|| settings.pointer("/DefaultProperties/MACOSX_DEPLOYMENT_TARGET"))
        .and_then(serde_json::Value::as_str);
    version.map(deployment_version).transpose()
}

// Apple's driver can target an older macOS than the version of its selected SDK.
// A compilation-database record exposes both effective settings in one invocation.
// This query never executes the caller's CC and produces no object or temporary file.
#[cfg(target_os = "macos")]
fn native_macos_defaults(prefix: &str, sdk: Option<&Path>) -> Result<(PathBuf, String), String> {
    let arch = prefix.strip_suffix("-apple-macosx").unwrap_or(prefix);
    let arch = if arch == "aarch64" { "arm64" } else { arch };
    let mut driver = Command::new("/usr/bin/clang");
    driver.env_remove("MACOSX_DEPLOYMENT_TARGET").args(["-arch", arch]);
    if let Some(sdk) = sdk { driver.arg("-isysroot").arg(sdk); }
    let output = driver.args(["-MJ", "-", "-fsyntax-only", "-x", "c", "/dev/null"]).output()
        .map_err(|e| format!("cannot query Apple Clang's macOS settings: {e}"))?;
    if !output.status.success() {
        return Err(format!("cannot query Apple Clang's macOS settings: {}", String::from_utf8_lossy(&output.stderr).trim()));
    }
    #[derive(serde::Deserialize)]
    struct AppleCommand { arguments: Vec<String> }
    let text = std::str::from_utf8(&output.stdout).map_err(|e| e.to_string())?;
    let command: AppleCommand = serde_json::from_str(text.trim().trim_end_matches(','))
        .map_err(|e| format!("invalid Apple Clang compilation record: {e}"))?;
    let selected = command.arguments.windows(2).find(|a| a[0] == "-isysroot")
        .ok_or("Apple Clang did not select a macOS SDK")?;
    let triple = command.arguments.iter().find_map(|a| a.strip_prefix("--target="))
        .ok_or("Apple Clang did not report a target triple")?;
    let version = macos_target(triple)?.and_then(|(_, version)| version)
        .ok_or("Apple Clang did not report a macOS deployment version")?;
    Ok((PathBuf::from(&selected[1]), version))
}

fn effective_target(requested: &str) -> Result<EffectiveTarget, String> {
    let Some((prefix, explicit)) = macos_target(requested)? else {
        return Ok(EffectiveTarget { triple: requested.into(), pass_target: requested != "native", macos_deployment: None, sdk: None });
    };
    let sdk = macos_sdk()?;
    // Validate platform compatibility even when deployment was selected explicitly.
    let sdk_default = sdk.as_deref().map(sdk_deployment).transpose()?.flatten();
    let deployment = if let Some(version) = explicit { Some(version) }
        else if let Some(version) = std::env::var_os("MACOSX_DEPLOYMENT_TARGET").filter(|value| !value.is_empty()) {
            Some(deployment_version(version.to_str().ok_or("MACOSX_DEPLOYMENT_TARGET must be a numeric UTF-8 version")?)?)
        } else { None };
    #[cfg(target_os = "macos")]
    let (sdk, sdk_default) = if sdk.is_none() || deployment.is_none() {
        let (selected, version) = native_macos_defaults(&prefix, sdk.as_deref())?;
        (Some(selected), Some(version))
    } else { (sdk, sdk_default) };
    let version = deployment.or(sdk_default).ok_or("cannot determine macOS deployment target; set MACOSX_DEPLOYMENT_TARGET, use a versioned --target, or select a macOS SDK with SDKROOT")?;
    if (prefix.starts_with("aarch64-") || prefix.starts_with("arm64-")) && version.split('.').next().unwrap().parse::<u16>().unwrap() < 11 {
        return Err("macOS arm64 requires deployment target 11.0 or later".into());
    }
    Ok(EffectiveTarget { triple: format!("{prefix}{version}"), pass_target: requested != "native", macos_deployment: Some(version), sdk })
}

#[cfg(test)]
mod target_tests {
    use super::*;
    #[test]
    fn macos_deployments_are_distinct_from_darwin_kernel_versions() {
        assert_eq!(macos_target("arm64-apple-macosx13.2.1").unwrap(), Some(("arm64-apple-macosx".into(), Some("13.2.1".into()))));
        assert_eq!(macos_target("x86_64-apple-macos12").unwrap(), Some(("x86_64-apple-macosx".into(), Some("12.0".into()))));
        assert_eq!(macos_target("aarch64-apple-darwin").unwrap(), Some(("aarch64-apple-macosx".into(), None)));
        assert!(macos_target("aarch64-apple-darwin27.0").is_err());
        for target in ["aarch64-unknown-linux-gnu", "aarch64-apple-ios18.0", "x86_64-pc-windows-msvc"] {
            assert!(macos_target(target).unwrap().is_none());
        }
        for version in ["", "13..0", "13.0beta", "13.0.0.1", "999999", "-13", "0"] {
            assert!(deployment_version(version).is_err(), "{version}");
        }
    }
}
