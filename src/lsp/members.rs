//! Completion uses private parses. A partial field may fail to check, but
//! the type of its receiver has already been recorded by then.
use super::{json, Path, Server, Session, Value};
use crate::frontend::{ast::Item, lexer::Lexer, semantic::SemanticAnalyzer, token::TokenKind};
use crate::types::ResolvedType;
use std::collections::BTreeMap;

pub(super) fn identifier(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

pub(super) type Labels = BTreeMap<String, u32>;

pub(super) fn complete(server: &Server, path: &Path, text: &str, at: usize) -> Option<Value> {
    let start = text[..at].trim_end_matches(identifier).len();
    let before = text[..start].trim_end_matches([' ', '\t']);
    let prefix = &text[start..at];
    let end = text.len() - text[at..].trim_start_matches(identifier).len();
    let core = path.extension().is_some_and(|e| e == "aeth");
    let mut labels = Labels::new();
    if let Some(dot) = before.strip_suffix('.') {
        if core && !dot.ends_with('.') {
            // Only one incomplete member is filled. Never publish diagnostics
            // or edits from this temporary document.
            let mut probe = text[..start].to_owned();
            probe.push_str("__aether_member");
            let tail = &text[end..];
            if tail.trim().is_empty() {
                probe.push_str(";}");
            } else if tail.trim_start().starts_with('}') {
                probe.push(';');
            }
            probe.push_str(tail);
            if let Ok(session) = server.session_text(path, probe) {
                record(server, &session, dot.trim_end().len(), prefix, &mut labels);
            }
        }
    } else if before.ends_with("::") {
        if core {
            module(server, path, text, before, end, prefix, &mut labels);
        }
    } else {
        return None;
    }
    let items = labels
        .into_iter()
        .map(|(label, kind)| json!({"label":label,"kind":kind}))
        .collect::<Vec<_>>();
    Some(json!({"isIncomplete":false,"items":items}))
}

fn record(server: &Server, session: &Session, offset: usize, prefix: &str, labels: &mut Labels) {
    let Ok(mut checker) = SemanticAnalyzer::for_target(&server.target) else {
        return;
    };
    if server.llvm_backend {
        checker.select_llvm_abi(&server.target);
    }
    let _ = checker.analyze(&session.program);
    let facts = checker.facts();
    let mut receiver = None;
    for ((_, span), place) in &facts.places {
        if span.file_id != 0 || span.end != offset {
            continue;
        }
        let mut ty = place.ty.unqualified();
        while let ResolvedType::Reference { inner, .. } | ResolvedType::Pointer(inner) = ty {
            ty = inner.unqualified();
        }
        let ResolvedType::Struct { name, .. } = ty else {
            continue;
        };
        // Ambiguous specializations cannot authorize either member set.
        if receiver.is_some_and(|known| known != name) {
            return;
        }
        receiver = Some(name);
    }
    let Some(owner) = receiver.filter(|n| !facts.unions.contains(*n)) else {
        return;
    };
    let module = session
        .program
        .module_owners
        .iter()
        .filter(|(span, _)| span.file_id == 0 && span.start <= offset && offset < span.end)
        .min_by_key(|(span, _)| span.len())
        .map(|(_, id)| *id);
    let mut add = |label: &str, kind| {
        if labels.len() < 4096 && label.starts_with(prefix) {
            labels.entry(label.to_owned()).or_insert(kind);
        }
    };
    for item in &session.program.items {
        match item {
            Item::Struct(record) if &record.name.name == owner => {
                for field in &record.fields {
                    add(&field.name.name, 5);
                }
            }
            Item::Impl(block) if &block.target.name == owner => {
                for method in &block.methods {
                    if !method.params.first().is_some_and(|p| p.name.name == "self") {
                        continue;
                    }
                    if method.is_pub
                        || module.is_some()
                            && session.program.module_owners.get(&method.span).copied() == module
                    {
                        add(&method.name.name, 2);
                    }
                }
            }
            _ => {}
        }
    }
}

// The flattened symbol graph also contains private implementation details.
// Only the resolver's public path table is authoritative for a module prefix.
fn module(
    server: &Server,
    path: &Path,
    text: &str,
    before: &str,
    end: usize,
    prefix: &str,
    labels: &mut Labels,
) {
    let mut lexer = Lexer::new(before, 0);
    let mut start = 0;
    let mut following_use = false;
    loop {
        let token = lexer.next_token();
        match token.kind {
            TokenKind::ColonColon if token.span.end == before.len() => break,
            TokenKind::ColonColon | TokenKind::Ident(_) => {}
            TokenKind::Eof | TokenKind::Invalid(_) => return,
            _ => {
                start = token.span.end;
                following_use = token.kind == TokenKind::Use;
            }
        }
    }
    let path_text = before[start..].trim_start();
    let start = before.len() - path_text.len();
    let Some(head) = path_text.split("::").next().filter(|h| !h.is_empty()) else {
        return;
    };
    let mut probe = text.to_owned();
    // Retain the module import in an incomplete "use x::". For a type or
    // expression site only the existing import graph should survive.
    probe.replace_range(start..end, if following_use { head } else { "i32" });
    let Ok(session) = server.session_text(path, probe) else {
        return;
    };
    bindings(&session, path_text, prefix, labels);
}

pub(super) fn bindings(session: &Session, path_text: &str, prefix: &str, labels: &mut Labels) {
    let bindings = &session.resolver.root_bindings;
    let mut kinds = std::collections::HashMap::new();
    for item in &session.program.items {
        let (name, kind) = match item {
            Item::Struct(x) => (&x.name.name, 22),
            Item::Function(x) => (&x.name.name, 3),
            Item::Enum(x) => (&x.name.name, 13),
            _ => continue,
        };
        kinds.insert(name, kind);
    }
    for (name, resolved) in bindings {
        let Some(suffix) = name.strip_prefix(path_text) else {
            continue;
        };
        let (label, kind) = match suffix.split_once("::") {
            Some((child, _)) => (child, 9),
            None => (suffix, *kinds.get(resolved).unwrap_or(&6)),
        };
        if label.starts_with(prefix) && labels.len() < 4096 {
            labels.insert(label.to_owned(), kind);
        }
    }
}
