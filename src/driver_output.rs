//! Stage outputs on the destination filesystem and publish only complete files.
use std::{fs, io::Write, path::{Path, PathBuf}, sync::atomic::{AtomicU64, Ordering}};

static NEXT_OUTPUT: AtomicU64 = AtomicU64::new(0);

pub struct OutputFile {
    directory: PathBuf,
    pub path: PathBuf,
}

impl OutputFile {
    pub fn new(destination: &Path) -> Result<Self, String> {
        let absolute = if destination.is_absolute() { destination.to_path_buf() } else {
            std::env::current_dir().map_err(|e| format!("locating output directory: {e}"))?.join(destination)
        };
        let parent = absolute.parent().ok_or("output has no parent directory")?;
        let filename = absolute.file_name().ok_or("output must name a file")?;
        for _ in 0..100 {
            let directory = parent.join(format!(".aethc-output-{}-{}", std::process::id(), NEXT_OUTPUT.fetch_add(1, Ordering::Relaxed)));
            let mut builder = fs::DirBuilder::new();
            #[cfg(unix)] { use std::os::unix::fs::DirBuilderExt; builder.mode(0o700); }
            match builder.create(&directory) {
                Ok(()) => return Ok(Self { path: directory.join(filename), directory }),
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(format!("staging output {}: {e}", destination.display())),
            }
        }
        Err(format!("cannot allocate a unique output temporary for {}", destination.display()))
    }

    /// Place intermediates in a private directory, including any compiler
    /// side files. Drop removes the entire directory on every return path.
    pub fn temporary(extension: &str, data: &[u8]) -> Result<Self, String> {
        let path = std::env::temp_dir().join("unit").with_extension(extension);
        let staged = Self::new(&path)?;
        fs::write(&staged.path, data).map_err(|e| format!("writing compiler temporary: {e}"))?;
        Ok(staged)
    }

    pub fn publish(self, destination: &Path) -> Result<(), String> {
        let metadata = fs::symlink_metadata(&self.path)
            .map_err(|e| format!("reading completed output {}: {e}", destination.display()))?;
        if !metadata.is_file() {
            return Err(format!("compiler did not produce a regular output file: {}", destination.display()));
        }
        // FlushFileBuffers requires write access. Reopen without creating or
        // truncating, and drop the handle before the atomic replacement.
        fs::File::options().read(true).write(cfg!(windows)).open(&self.path)
            .and_then(|file| file.sync_all())
            .map_err(|e| format!("syncing output {}: {e}", destination.display()))?;
        fs::rename(&self.path, destination)
            .map_err(|e| format!("publishing output {}: {e}", destination.display()))
    }
}

impl Drop for OutputFile {
    fn drop(&mut self) { let _ = fs::remove_dir_all(&self.directory); }
}

pub fn write(destination: &Path, bytes: &[u8]) -> Result<(), String> {
    let staged = OutputFile::new(destination)?;
    let mut file = fs::OpenOptions::new().write(true).create_new(true).open(&staged.path)
        .map_err(|e| format!("creating output {}: {e}", destination.display()))?;
    file.write_all(bytes).map_err(|e| format!("writing {}: {e}", destination.display()))?;
    drop(file);
    staged.publish(destination)
}

#[test]
fn publish_flushes_generated_and_linked_outputs_before_replacement() {
    let file = OutputFile::temporary("c", b"old").unwrap();
    write(&file.path, b"generated").unwrap();
    assert_eq!(fs::read(&file.path).unwrap(), b"generated");

    // Linkers write the staged path themselves, outside write().
    let linked = OutputFile::new(&file.path).unwrap();
    fs::write(&linked.path, b"linked").unwrap();
    linked.publish(&file.path).unwrap();
    assert_eq!(fs::read(&file.path).unwrap(), b"linked");

    let missing = OutputFile::new(&file.path).unwrap();
    let scratch = missing.directory.clone();
    assert!(missing.publish(&file.path).is_err());
    assert!(!scratch.exists());
    assert_eq!(fs::read(&file.path).unwrap(), b"linked");
}

#[test]
fn intermediates_are_private_and_remove_side_outputs() {
    let a = OutputFile::temporary("c", b"first").unwrap();
    let b = OutputFile::temporary("c", b"second").unwrap();
    assert_ne!(a.directory, b.directory);
    assert_eq!(a.path.file_name(), b.path.file_name());
    let object = a.path.with_extension("o");
    fs::write(&object, b"partial output").unwrap();
    drop(a);
    assert!(!object.parent().unwrap().exists());
    assert_eq!(fs::read(&b.path).unwrap(), b"second");
}
