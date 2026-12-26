//! Project explicitly owned, local records into the normal affine locals.
//! The aggregate is never copied, passed by value or put in ABI storage.
use super::*;

fn reject(span: Span, expected: &str) -> Error {
    Error::semantic_expected("E2405", expected, span)
}

// The punctuation cannot appear in a source identifier. Include the binding
// site so an inner declaration's initializers can still read the outer group.
fn local(span: Span, binding: &str, field: &Ident) -> Ident {
    Ident {
        name: format!(
            "@group.{}.{}:{binding}.{}",
            span.file_id, span.start, field.name
        ),
        span: field.span,
    }
}

impl Specializer {
    pub(super) fn group_def(&self, ty: &Type) -> Option<&StructDef> {
        let Type::Owned {
            inner,
            ownership: Ownership::Own,
            ..
        } = ty
        else {
            return None;
        };
        let Type::Named(name, _) = inner.as_ref() else {
            return None;
        };
        self.structs.get(name).filter(|def| {
            def.fields
                .iter()
                .any(|f| matches!(f.ty, Type::Owned { .. }))
        })
    }

    pub(super) fn project_group(&self, expr: &mut Expr) -> Result<Option<Type>> {
        let Expr::Field {
            expr: base, field, ..
        } = expr
        else {
            return Ok(None);
        };
        let Expr::Ident(id) = base.as_ref() else {
            return Ok(None);
        };
        let Some(ty) = self.locals.get(&id.name) else {
            return Ok(None);
        };
        let Some(def) = self.group_def(ty) else {
            return Ok(None);
        };
        let entry = def
            .fields
            .iter()
            .find(|f| f.name.name == field.name)
            .ok_or_else(|| reject(field.span, "a declared owner group field"))?;
        *expr = Expr::Ident(local(ty.span(), &id.name, field));
        Ok(Some(entry.ty.clone()))
    }

    pub(super) fn split_group(
        &mut self,
        name: &Ident,
        ty: &Type,
        value: &mut Option<Expr>,
        mutable: bool,
    ) -> Result<Vec<Stmt>> {
        let def = self.group_def(ty).unwrap().clone();
        let Type::Owned { inner, .. } = ty else {
            unreachable!()
        };
        if def.annotations.iter().any(|a| {
            a.name.name == "repr"
                && matches!(a.args.first(),Some(Expr::Ident(n)) if n.name=="packed")
        }) {
            return Err(reject(
                name.span,
                "an unpacked record for local owner fields",
            ));
        }
        let missing = || {
            reject(
                name.span,
                "a direct initializer of the same owner group type",
            )
        };
        let mut initializer = value.take().ok_or_else(missing)?;
        let Expr::StructLit { name: ctor, .. } = &mut initializer else {
            return Err(missing());
        };
        if self.aliases.contains_key(&ctor.name) {
            let expanded = self.ty(&named(&ctor.name, ctor.span), &self.bindings.clone())?;
            let Type::Named(actual, _) = expanded else {
                return Err(missing());
            };
            ctor.name = actual;
        }
        // Resolve against the pre-declaration environment. No generated
        // binding can be used by another field initializer in this group.
        self.expr(&mut initializer, Some(inner))?;
        let Expr::StructLit {
            name: constructor,
            fields,
            ..
        } = initializer
        else {
            return Err(missing());
        };
        if constructor.name != def.name.name || fields.len() != def.fields.len() {
            return Err(missing());
        }
        let mut statements = Vec::with_capacity(fields.len());
        let mut seen = HashSet::new();
        for (field, expr) in fields {
            let member = def
                .fields
                .iter()
                .find(|f| f.name.name == field.name)
                .filter(|_| seen.insert(field.name.clone()))
                .ok_or_else(|| {
                    reject(field.span, "one initializer per declared owner group field")
                })?;
            if !matches!(
                member.ty,
                Type::Owned {
                    ownership: Ownership::Own,
                    ..
                }
            ) && !is_numeric(&member.ty)
                && !matches!(&member.ty, Type::Named(n,_) if n=="bool")
            {
                return Err(reject(
                    field.span,
                    "direct owners or scalar fields in a local owner group",
                ));
            }
            let id = local(name.span, &name.name, &field);
            self.locals.insert(id.name.clone(), member.ty.clone());
            self.local_names.insert(id.name.clone());
            statements.push(Stmt::Let {
                name: id,
                mutable,
                ty: Some(member.ty.clone()),
                value: Some(expr),
                span: field.span,
            });
        }
        Ok(statements)
    }
}
