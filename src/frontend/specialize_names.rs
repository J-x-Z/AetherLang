//! Render type evidence only on demand. Neither generated namespaces nor
//! specialization keys are a grammar for user identifiers.
use super::{Expr, InstanceArg, InstanceOrigins, Literal, Origins, Type};
use crate::frontend::resolve::TypeDeclarations;
use crate::types::{PrimitiveType, ResolvedType};

pub(super) struct DisplayTypes<'a>(pub &'a TypeDeclarations, pub &'a InstanceOrigins);

fn tuple(items: String, len: usize) -> String {
    if len == 1 { format!("({items},)") } else { format!("({items})") }
}

impl Origins {
    // Only the method separator is part of the effect graph's key format.
    // Resolve names through provenance even when the user chose __aeth_*.
    pub(in crate::frontend) fn callable(&self, key: &str) -> String {
        let names = DisplayTypes(&self.declarations, &self.instances);
        match key.rsplit_once("::") {
            Some((owner, method)) => format!("{}::{method}", names.nominal(owner)),
            None => names.nominal(key),
        }
    }

    pub(in crate::frontend) fn resolved_type(&self, ty: &ResolvedType) -> String {
        DisplayTypes(&self.declarations, &self.instances).resolved_type(ty)
    }
}

impl DisplayTypes<'_> {
    fn nominal(&self, name: &str) -> String {
        let Some((base, arguments)) = self.1.get(name) else {
            return self.0.display(name);
        };
        let args = arguments
            .iter()
            .map(|arg| match arg {
                InstanceArg::Type(ty) => self.source_type(ty),
                InstanceArg::Const(c) => match &c.expression {
                    Expr::Literal(Literal::Bool(value, _)) => value.to_string(),
                    Expr::Cast { expr, .. } => match **expr {
                        Expr::Literal(Literal::Int(value, _)) => value.to_string(),
                        _ => "_".into(),
                    },
                    _ => "_".into(),
                },
            })
            .collect::<Vec<_>>()
            .join(", ");
        format!("{}<{args}>", self.0.display(base))
    }

    // Instance arguments and conflicting generic bindings are already
    // specialized. A nested generic instance is another exact Named lookup.
    pub(super) fn source_type(&self, ty: &Type) -> String {
        let list = |ts: &[Type]| ts.iter().map(|t| self.source_type(t)).collect::<Vec<_>>().join(", ");
        match ty {
            Type::Named(name, _) => self.nominal(name),
            Type::Pointer(t, _) => format!("*{}", self.source_type(t)),
            Type::Ref { mutable, inner, .. } => {
                format!("&{}{}", if *mutable { "mut " } else { "" }, self.source_type(inner))
            }
            Type::Owned { inner, ownership, .. } => format!(
                "{} {}",
                format!("{ownership:?}").to_lowercase(),
                self.source_type(inner)
            ),
            Type::Volatile(t, _) => format!("volatile {}", self.source_type(t)),
            Type::Array { elem, size, .. } => format!("[{}; {size}]", self.source_type(elem)),
            Type::Slice(t, _) => format!("[{}]", self.source_type(t)),
            Type::Tuple(ts, _) => tuple(list(ts), ts.len()),
            Type::Function { params, ret, .. } => format!("fn({}) -> {}", list(params), self.source_type(ret)),
            Type::Unit(_) => "()".into(),
            Type::Never(_) => "!".into(),
            _ => "_".into(),
        }
    }

    fn resolved_type(&self, ty: &ResolvedType) -> String {
        let list = |ts: &[ResolvedType]| ts.iter().map(|t| self.resolved_type(t)).collect::<Vec<_>>().join(", ");
        match ty {
            ResolvedType::Struct { name, .. } | ResolvedType::Enum { name } => self.nominal(name),
            ResolvedType::Primitive(p) => match p {
                PrimitiveType::Unit => "()".into(),
                PrimitiveType::Never => "!".into(),
                PrimitiveType::Isize(_) => "isize".into(),
                PrimitiveType::Usize(_) => "usize".into(),
                _ => format!("{p:?}").to_lowercase(),
            },
            ResolvedType::Pointer(t) => format!("*{}", self.resolved_type(t)),
            ResolvedType::Reference { mutable, inner } => {
                format!("&{}{}", if *mutable { "mut " } else { "" }, self.resolved_type(inner))
            }
            ResolvedType::Owned(t) => format!("own {}", self.resolved_type(t)),
            ResolvedType::Volatile(t) => format!("volatile {}", self.resolved_type(t)),
            ResolvedType::Array { elem, size } => format!("[{}; {size}]", self.resolved_type(elem)),
            ResolvedType::Slice(t) => format!("[{}]", self.resolved_type(t)),
            ResolvedType::Tuple(ts) => tuple(list(ts), ts.len()),
            ResolvedType::Function { params, ret } => format!("fn({}) -> {}", list(params), self.resolved_type(ret)),
            ResolvedType::Vector(t, lanes) => format!("{}x{lanes}", self.resolved_type(t)),
            _ => format!("{ty:?}"),
        }
    }
}
