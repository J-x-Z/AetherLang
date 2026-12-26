use ap_surface::{ap_surface_msg_commit as Commit, ap_surface_profile, negotiate};
use std::{env, fs};
fn main() {
    let local = ap_surface_profile();
    let profile = negotiate(&local, &local).unwrap();
    for file in env::args_os().skip(1) {
        let bytes = fs::read(file).unwrap();
        let (v, meta, tail) = Commit::decode(&profile, &bytes).unwrap();
        assert_eq!(v.f_damage_count as usize * 16, tail.len());
        assert_eq!(v.f_session, u64::from_le_bytes(bytes[56..64].try_into().unwrap()));
        let mut out = [0_u8; 1152];
        let n = v.encode(&profile, &meta, tail, &mut out).unwrap();
        assert_eq!(&out[..n], &bytes);
    }
}
