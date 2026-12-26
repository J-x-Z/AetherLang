use wayland_generated::*;

fn main() -> Result<(), i32> {
    let mut c = open(Side::Client, 16)?;
    let mut s = open(Side::Server, 16)?;
    let mut buf = [0; 256];
    let display = c.lookup(1)?;
    let get = send_wl_display_request_get_registry(&mut c, display, &mut buf, 2)?;
    assert_eq!(s.decode(&buf[..get.size - 1], &[]).err(), Some(MORE));
    let e = s.decode(&buf[..get.size], &[])?;
    assert_eq!(e.index(), id_wl_display_request_get_registry);
    let registry = c.lookup(2)?;
    let bind = Binding { id: 3, version: 2, name: "ap_paint" };
    let created = send_wl_registry_request_bind(&mut c, registry, &mut buf, 99, bind)?;
    let message = s.decode(&buf[..created.size], created.fds())?;
    let selected = message.arg(1).unwrap();
    assert_eq!(selected.bytes, Some(&b"ap_paint"[..]));
    assert_eq!(selected.generation, s.lookup(3)?.generation);
    let paint = c.lookup(3)?;
    let batch = [WordSpan::new(id_ap_paint_request_tint, &[17])?,
                 WordSpan::new(id_ap_paint_request_tint, &[42])?];
    let saved = buf;
    assert!(c.encode_words(paint, &batch, &mut buf[..23]).is_err());
    assert_eq!(buf, saved);
    let len = c.encode_words(paint, &batch, &mut buf)?;
    assert_eq!(len, 24);
    for (chunk, value) in buf[..len].chunks_exact(12).zip([17, 42]) {
        let event = s.decode(chunk, &[])?;
        assert_eq!(event.index(), id_ap_paint_request_tint);
        assert_eq!(event.arg(0).unwrap().value, value);
    }
    // Numeric FD stands in for an out-of-band borrow in this in-memory test.
    let frame = send_ap_paint_request_import(
        &mut c, paint, &mut buf, None, 4, 11, Some("画面"), &[0, 127, 255], 256, -3, 1,
    )?;
    assert_eq!(s.decode(&buf[..frame.size], &[]).err(), Some(NEED_FDS));
    let msg = s.decode(&buf[..frame.size], frame.fds())?;
    assert_eq!(msg.fd_count(), 1);
    assert_eq!(msg.arg(3).unwrap().bytes, Some("画面".as_bytes()));
    assert_eq!(msg.arg(4).unwrap().bytes, Some(&[0, 127, 255][..]));
    assert_eq!(msg.arg(6).unwrap().value as i32, -3);
    let img = s.lookup(4)?;
    let end = send_ap_image_event_feedback(&mut s, img, &mut buf, &[17, 0])?;
    let done = c.decode(&buf[..end.size], &[])?;
    assert_eq!(done.index(), id_ap_image_event_feedback);
    assert_eq!(done.arg(0).unwrap().bytes, Some(&[17, 0][..]));
    assert!(c.lookup(4).is_err());
    let ack = s.lookup(1)?;
    let deleted = send_wl_display_event_delete_id(&mut s, ack, &mut buf, 4)?;
    c.decode(&buf[..deleted.size], &[])?;
    let sync = send_wl_display_request_sync(&mut c, display, &mut buf, 4)?;
    assert_eq!(sync.size, 12);
    assert_ne!(img.generation, c.lookup(4)?.generation);
    Ok(())
}
