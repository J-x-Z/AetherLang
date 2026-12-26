use ap_guest::{ap_guest_msg_audio_buffer as Audio, ap_guest_profile, negotiate};
use std::{env, fs};
fn main() {
    let args: Vec<_> = env::args_os().collect();
    assert_eq!(args.len(),3);
    let local = ap_guest_profile();
    let session = negotiate(&local,&local).unwrap();
    let bytes = fs::read(&args[1]).unwrap();
    let (mut audio,meta,tail) = Audio::decode(&session,&bytes).unwrap();
    assert_eq!(tail,&[0,127,128,255,19,0,74,204]);
    assert_eq!(audio.f_track,(9_u64<<32)|7);
    assert_eq!(audio.f_format,1);
    audio.f_time_ns += 1;
    let mut output = [0_u8;512];
    let n = audio.encode(&session,&meta,tail,&mut output).unwrap();
    fs::write(&args[2],&output[..n]).unwrap();
}
