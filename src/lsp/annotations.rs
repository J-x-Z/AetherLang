//! Add checked type uses to the editor's symbol graph without changing CLI
//! symbol output. A qualified name refers to the leaf of its source path.
use crate::frontend::{
    ast::{Block, Expr, Function, Item, Stmt, Type},
    semantic::SemanticFacts,
    session::{Location, Session},
    symbols::{Reference, SymbolIndex},
};
use crate::utils::Span;
use std::collections::HashMap;

#[derive(Default)]
struct Annotations<'a> {
    declarations: HashMap<&'a str, usize>,
    uses: Vec<(Span, usize)>,
}

impl Annotations<'_> {
    fn ty(&mut self, mut ty: &Type) {
        while let Type::Pointer(inner, _)
        | Type::Ref { inner, .. }
        | Type::Owned { inner, .. }
        | Type::Volatile(inner, _)
        | Type::Array { elem: inner, .. }
        | Type::ArrayExpr { elem: inner, .. }
        | Type::Slice(inner, _) = ty
        {
            ty = inner;
        }
        if let Type::Named(name, span) = ty {
            if let Some(&id) = self.declarations.get(name.as_str()) {
                self.uses.push((*span, id));
            }
        }
    }
    fn function(&mut self, function: &Function) {
        for param in &function.params {
            self.ty(&param.ty);
        }
        if let Some(ty) = &function.ret_type {
            self.ty(ty);
        }
        self.block(&function.body);
    }
    fn block(&mut self, block: &Block) {
        for stmt in &block.stmts {
            let value = match stmt {
                Stmt::Let { ty, value, .. } => {
                    if let Some(ty) = ty {
                        self.ty(ty);
                    }
                    value.as_ref()
                }
                Stmt::Expr(e) | Stmt::Semi(e) => Some(e),
                Stmt::Return { value, .. } => value.as_ref(),
                _ => None,
            };
            match value {
                Some(Expr::If {
                    then_block,
                    else_block,
                    ..
                }) => {
                    self.block(then_block);
                    if let Some(other) = else_block {
                        self.block(other);
                    }
                }
                Some(
                    Expr::Block(b)
                    | Expr::Unsafe { body: b, .. }
                    | Expr::Loop { body: b, .. }
                    | Expr::For { body: b, .. }
                    | Expr::While { body: b, .. },
                ) => self.block(b),
                _ => {}
            }
        }
    }
}

pub(super) fn index(session: &Session, facts: Option<&SemanticFacts>) -> SymbolIndex {
    let mut index = SymbolIndex::new(session, facts);
    let mut annotations = Annotations::default();
    let by_location: HashMap<_, _> = index
        .symbols
        .iter()
        .filter(|s| matches!(s.kind.as_str(), "struct" | "enum" | "union" | "type"))
        .map(|s| ((s.definition.file.as_str(), s.definition.start), s.id))
        .collect();
    for item in &session.program.items {
        let name = match item {
            Item::Struct(s) => &s.name,
            Item::Union(u) => &u.name,
            Item::Enum(e) => &e.name,
            Item::TypeAlias(a) => &a.name,
            _ => continue,
        };
        let Some(file) = session.resolver.sources.get(name.span.file_id) else {
            continue;
        };
        let path = file.path.to_string_lossy();
        if let Some(&id) = by_location.get(&(path.as_ref(), name.span.start)) {
            annotations.declarations.insert(name.name.as_str(), id);
        }
    }
    if annotations.declarations.is_empty() {
        return index;
    }
    for item in &session.program.items {
        match item {
            Item::Function(f) => annotations.function(f),
            Item::Impl(i) => {
                for f in &i.methods {
                    annotations.function(f);
                }
            }
            Item::Struct(s) => {
                for f in &s.fields {
                    annotations.ty(&f.ty);
                }
            }
            Item::Union(u) => {
                for f in &u.fields {
                    annotations.ty(&f.ty);
                }
            }
            Item::TypeAlias(a) => annotations.ty(&a.ty),
            Item::Static(s) => annotations.ty(&s.ty),
            Item::Const(c) => {
                if let Some(ty) = &c.ty {
                    annotations.ty(ty);
                }
            }
            _ => {}
        }
    }
    // Advance source columns once in source order, including very long
    // generated lines. Script's generated spans are not raw source offsets.
    annotations
        .uses
        .sort_unstable_by_key(|(s, _)| (s.file_id, s.start));
    let mut file_id = usize::MAX;
    let (mut cursor, mut line, mut column, mut utf16) = (0, 1, 1, 0);
    for (span, symbol) in annotations.uses {
        let Some(file) = session.resolver.sources.get(span.file_id) else {
            continue;
        };
        if file.path.extension().is_some_and(|e| e == "ath") {
            continue;
        }
        let text = &file.text;
        let Some(raw) = text.get(span.start..span.end) else {
            continue;
        };
        let leaf = raw.rsplit("::").next().unwrap_or("").trim_start();
        if leaf.is_empty() || !leaf.chars().all(super::members::identifier) {
            continue;
        }
        let start = span.end - leaf.len();
        if span.file_id != file_id {
            file_id = span.file_id;
            (cursor, line, column, utf16) = (0, 1, 1, 0);
        }
        let Some(gap) = text.get(cursor..start) else {
            continue;
        };
        for c in gap.chars() {
            if c == '\n' {
                line += 1;
                column = 1;
                utf16 = 0;
            } else {
                column += 1;
                utf16 += c.len_utf16();
            }
        }
        cursor = start;
        let location = Location {
            file: file.path.to_string_lossy().into_owned(),
            start,
            end: span.end,
            line,
            column,
            end_line: line,
            end_column: column + leaf.chars().count(),
            utf16_column: utf16,
            end_utf16_column: utf16 + leaf.encode_utf16().count(),
            source_line: "".into(),
        };
        index.references.push(Reference { symbol, location });
    }
    index
}
