//! Nominal bounds are obligations even if a body never calls a method.
use super::*;

// Names in a default body are resolved in the declaring module before
// copying. Concrete copies go through the ordinary method, effect, ownership
// and receiver checks, and retain the declaration's diagnostic location.
pub(super) fn inherit_methods(mut program: Program) -> Program {
    let defaults: HashMap<_, _> = program
        .items
        .iter()
        .filter_map(|item| match item {
            Item::Interface(d) | Item::Trait(d) if !d.default_methods.is_empty() => {
                Some((d.name.name.clone(), (d.is_pub, d.default_methods.clone())))
            }
            _ => None,
        })
        .collect();
    // A nominal alias is another spelling, never a second method namespace.
    let aliases: HashMap<_, _> = program
        .items
        .iter()
        .filter_map(|item| match item {
            Item::TypeAlias(d) if d.type_params.is_empty() => match &d.ty {
                Type::Named(target, _) => Some((d.name.name.clone(), target.clone())),
                _ => None,
            },
            _ => None,
        })
        .collect();
    if defaults.is_empty() && aliases.is_empty() {
        return program;
    }
    for item in &mut program.items {
        let Item::Impl(block) = item else { continue };
        let mut seen = HashSet::new();
        while let Some(target) = aliases.get(&block.target.name) {
            if !seen.insert(target) {
                break;
            } // Ordinary alias validation reports any cycle.
            block.target.name = target.clone();
        }
        let Some(contract) = &block.interface else {
            continue;
        };
        let Some((public, methods)) = defaults.get(&contract.name) else {
            continue;
        };
        for method in methods {
            if block
                .methods
                .iter()
                .any(|m| m.name.name == method.name.name)
            {
                continue;
            }
            let mut copy = method.clone();
            copy.is_pub = *public;
            block.methods.push(copy);
        }
    }
    program
}

impl Specializer {
    pub(super) fn resolve_method_target(&mut self, first: &mut Ident) -> Result<()> {
        if first.name == "Self" {
            if let Some(Type::Named(name, _)) = self.bindings.get("Self") {
                first.name = name.clone();
            }
        } else if self
            .aliases
            .get(&first.name)
            .is_some_and(|a| a.type_params.is_empty())
        {
            let target = self.ty(&named(&first.name, first.span), &Bindings::new())?;
            if let Type::Named(name, _) = target {
                first.name = name;
            }
        }
        Ok(())
    }

    pub(super) fn validate_bounds(&self, params: &[GenericParam]) -> Result<()> {
        for param in params {
            let GenericParam::Bound { bounds, .. } = param else {
                continue;
            };
            let mut seen = HashSet::new();
            for bound in bounds {
                if !self.dynamic_interfaces.contains_key(&bound.name) {
                    return Err(Error::Semantic {
                        code: "E2104",
                        span: bound.span,
                        message: format!("'{}' is not an interface bound", bound.name),
                    });
                }
                if !seen.insert(&bound.name) {
                    return Err(Error::DuplicateDefinition {
                        name: bound.name.clone(),
                        span: bound.span,
                    });
                }
            }
        }
        Ok(())
    }

    pub(super) fn validate_interfaces(&self, program: &Program) -> Result<()> {
        for item in &program.items {
            match item {
                Item::Interface(d) | Item::Trait(d) => {
                    let mut declared = HashSet::new();
                    for ty in &d.associated_types {
                        if !declared.insert(&ty.name.name) {
                            return Err(Error::DuplicateDefinition {
                                name: ty.name.name.clone(),
                                span: ty.span,
                            });
                        }
                    }
                    for method in &d.default_methods {
                        body_projections(method, &mut |base, member, span| {
                            if base == "Self" && !declared.iter().any(|id| id.as_str() == member) {
                                return Err(Error::semantic_expected(
                                    "E2104",
                                    format!("declared associated type 'Self::{member}'"),
                                    span,
                                ));
                            }
                            Ok(())
                        })?;
                    }
                }
                Item::Impl(block) => {
                    let Some(interface) = block
                        .interface
                        .as_ref()
                        .and_then(|id| self.dynamic_interfaces.get(&id.name))
                    else {
                        continue;
                    };
                    let mut provided = HashSet::new();
                    for (id, _) in &block.associated_types {
                        if !provided.insert(&id.name) {
                            return Err(Error::DuplicateDefinition {
                                name: id.name.clone(),
                                span: id.span,
                            });
                        }
                        if !interface
                            .associated_types
                            .iter()
                            .any(|a| a.name.name == id.name)
                        {
                            return Err(Error::semantic_expected(
                                "E2104",
                                format!("'{}' declared by the interface", id.name),
                                id.span,
                            ));
                        }
                    }
                    for declared in &interface.associated_types {
                        if !provided.contains(&declared.name.name) {
                            return Err(Error::semantic_expected(
                                "E2104",
                                format!("associated type '{}'", declared.name.name),
                                block.span,
                            ));
                        }
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }

    pub(super) fn validate_projections(&self, f: &Function) -> Result<()> {
        if f.type_params.is_empty() {
            return Ok(());
        }
        let mut check = |base: &str, member: &str, span| {
            let Some(param) = f.generic_params.iter().find(|p| p.name().name == base) else {
                return Ok(());
            };
            if let GenericParam::Bound { bounds, .. } = param {
                if self.declarations(bounds, member) == 1 {
                    return Ok(());
                }
            }
            Err(Error::semantic_expected(
                "E2104",
                format!("a unique bound declaring '{base}::{member}'"),
                span,
            ))
        };
        for ty in f.params.iter().map(|param| &param.ty).chain(&f.ret_type) {
            visit_projections(ty, &mut check)?;
        }
        body_projections(f, &mut check)
    }

    fn declarations(&self, bounds: &[Ident], member: &str) -> usize {
        bounds
            .iter()
            .filter(|id| {
                self.dynamic_interfaces[&id.name]
                    .associated_types
                    .iter()
                    .any(|a| a.name.name == member)
            })
            .count()
    }

    // Generic types in abstract signatures are validated without emitting
    // a record containing an unresolved Self. Concrete impl signatures use
    // the ordinary specialization cache and layout path.
    pub(super) fn abstract_interface(&mut self, d: &mut InterfaceDef) -> Result<()> {
        let mut bindings = Bindings::new();
        bindings.abstract_templates = Some(Default::default());
        bindings.insert("Self".into(), named("Self", d.span));
        for ty in &d.associated_types {
            let name = format!("Self::{}", ty.name.name);
            bindings.insert(name.clone(), named(&name, ty.span));
        }
        self.interface_requirements(&mut d.methods, &bindings)?;
        d.abstract_templates = bindings
            .abstract_templates
            .unwrap()
            .into_inner()
            .into_iter()
            .collect();
        d.abstract_templates.sort();
        Ok(())
    }

    pub(super) fn interface_application(
        &mut self,
        name: &str,
        args: Vec<InstanceArg>,
        span: Span,
        bindings: &Bindings,
    ) -> Result<Type> {
        if let Some(names) = &bindings.abstract_templates {
            names.borrow_mut().insert(name.to_owned());
            let args = args
                .into_iter()
                .map(|arg| match arg {
                    InstanceArg::Type(ty) => GenericArg::Type(ty),
                    // Keep the normalized typed identity in the abstract scope.
                    // No input name can collide with this internal constant.
                    InstanceArg::Const(c) => GenericArg::Const(Expr::Ident(Ident {
                        name: format!("@interface_const_{}", InstanceArg::Const(c).key()),
                        span,
                    })),
                })
                .collect();
            Ok(Type::GenericWithArgs {
                name: name.to_owned(),
                args,
                span,
            })
        } else {
            self.instantiate_type(name, args, span)
        }
    }

    pub(super) fn interface_requirements(
        &mut self,
        methods: &mut [FunctionSig],
        bindings: &Bindings,
    ) -> Result<()> {
        for method in methods {
            for p in &mut method.params {
                p.ty = self.ty(&p.ty, bindings)?;
            }
            if let Some(ty) = &mut method.ret_type {
                *ty = self.ty(ty, bindings)?;
            }
        }
        Ok(())
    }

    pub(super) fn implementation_bindings(
        &mut self,
        target: &Ident,
        values: &[(Ident, Type)],
    ) -> Result<Bindings> {
        let mut result = Bindings::new();
        result.insert(
            "Self".into(),
            self.ty(&named(&target.name, target.span), &Bindings::new())?,
        );
        let mut pending: Vec<_> = values.iter().map(|(name, ty)| (name, ty)).collect();
        while !pending.is_empty() {
            let before = pending.len();
            let mut next = Vec::new();
            for (name, value) in pending {
                let mut deferred = false;
                visit_projections(value, &mut |base, member, _| {
                    deferred |= base == "Self" && !result.contains_key(&format!("Self::{member}"));
                    Ok(())
                })?;
                if deferred {
                    next.push((name, value));
                } else {
                    let concrete = self.ty(value, &result)?;
                    result.insert(format!("Self::{}", name.name), concrete);
                }
            }
            if next.len() == before {
                return Err(Error::semantic_expected(
                    "E2104",
                    "declared, non-recursive associated types",
                    next[0].0.span,
                ));
            }
            pending = next;
        }
        Ok(result)
    }

    fn implementation(
        &mut self,
        bound: &Ident,
        name: &str,
        actual: &Type,
        span: Span,
    ) -> Result<(Ident, Vec<(Ident, Type)>)> {
        let candidates: Vec<_> = self
            .dynamic_implementations
            .get(&bound.name)
            .into_iter()
            .flatten()
            .map(|block| (block.target.clone(), block.associated_types.clone()))
            .collect();
        for (id, values) in candidates {
            let target = self.ty(&named(&id.name, id.span), &Bindings::new())?;
            if type_key(&target) == type_key(actual) {
                return Ok((id, values));
            }
        }
        Err(Error::Semantic {
            code: "E2104",
            span,
            message: format!(
                "argument for '{}' does not implement '{}'",
                name, bound.name
            ),
        })
    }

    // After T is inferred, T::Item can contextualize a later literal. Never
    // infer the receiver from its projection: distinct impls may share Item.
    pub(super) fn bind_projections(
        &mut self,
        name: &str,
        bindings: &mut Bindings,
        span: Span,
    ) -> Result<()> {
        let Some(bounds) = bindings.bounds.get(name).cloned() else {
            return Ok(());
        };
        for bound in &bounds {
            if self.dynamic_interfaces[&bound.name]
                .associated_types
                .is_empty()
            {
                continue;
            }
            let (target, values) = self.implementation(bound, name, &bindings[name], span)?;
            let implementation = self.implementation_bindings(&target, &values)?;
            for (id, _) in values {
                if self.declarations(&bounds, &id.name) == 1 {
                    let value = implementation[&format!("Self::{}", id.name)].clone();
                    bindings.insert(format!("{name}::{}", id.name), value);
                }
            }
        }
        Ok(())
    }

    pub(super) fn check_bounds(
        &mut self,
        template: &Function,
        bindings: &Bindings,
        span: Span,
    ) -> Result<()> {
        for param in &template.generic_params {
            let GenericParam::Bound { name, bounds } = param else {
                continue;
            };
            for bound in bounds {
                self.implementation(bound, &name.name, &bindings[&name.name], span)?;
            }
        }
        Ok(())
    }
}

fn visit_projections(
    ty: &Type,
    visit: &mut impl FnMut(&str, &str, Span) -> Result<()>,
) -> Result<()> {
    match ty {
        Type::Named(name, span) => {
            if let Some((base, member)) = name.split_once("::") {
                visit(base, member, *span)?;
            }
        }
        Type::Generic(_, fields, _) | Type::Tuple(fields, _) => {
            for t in fields {
                visit_projections(t, visit)?;
            }
        }
        Type::GenericWithArgs { args, .. } => {
            for arg in args {
                if let GenericArg::Type(t) = arg {
                    visit_projections(t, visit)?;
                }
            }
        }
        Type::ArrayExpr { elem: t, .. }
        | Type::Array { elem: t, .. }
        | Type::Ref { inner: t, .. }
        | Type::Pointer(t, _)
        | Type::Slice(t, _)
        | Type::Volatile(t, _)
        | Type::Owned { inner: t, .. } => visit_projections(t, visit)?,
        Type::Function { params, ret, .. } => {
            for t in params {
                visit_projections(t, visit)?;
            }
            visit_projections(ret, visit)?;
        }
        _ => {}
    }
    Ok(())
}

// The parser permits declarations after uses. Inspect explicit body types
// once the entire interface graph is available, even for unused templates.
fn body_projections(
    f: &Function,
    visit: &mut impl FnMut(&str, &str, Span) -> Result<()>,
) -> Result<()> {
    fn locals(block: &Block, visit: &mut impl FnMut(&str, &str, Span) -> Result<()>) -> Result<()> {
        for stmt in &block.stmts {
            if let Stmt::Let { ty: Some(ty), .. } = stmt {
                visit_projections(ty, visit)?;
            }
        }
        Ok(())
    }
    locals(&f.body, visit)?;
    async_tasks::walk_block(&mut f.body.clone(), &mut |e| {
        match e {
            Expr::Cast { ty, .. } | Expr::Layout { ty, .. } => visit_projections(ty, visit)?,
            Expr::Closure {
                params, ret_type, ..
            } => {
                for t in params
                    .iter()
                    .filter_map(|p| p.ty.as_ref())
                    .chain(ret_type.iter())
                {
                    visit_projections(t, visit)?;
                }
            }
            Expr::Block(b)
            | Expr::Unsafe { body: b, .. }
            | Expr::Loop { body: b, .. }
            | Expr::While { body: b, .. }
            | Expr::For { body: b, .. } => locals(b, visit)?,
            Expr::If {
                then_block,
                else_block,
                ..
            } => {
                locals(then_block, visit)?;
                if let Some(b) = else_block {
                    locals(b, visit)?;
                }
            }
            _ => {}
        }
        Ok(())
    })
}
