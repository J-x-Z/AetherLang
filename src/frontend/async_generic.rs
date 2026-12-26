//! Demand-driven async monomorphization before a function's declared return
//! type becomes the constructor's frame type. Probe a copy of the call with
//! the ordinary specializer; the real operands are still checked and evaluated
//! by the normal pipeline after suspension points have been split.
use super::*;
use std::cell::RefCell;

fn template(f: &Function) -> bool {
    !f.type_params.is_empty() || !f.generic_params.is_empty()
}

// A synchronous template may construct or poll a generic task. Instantiate
// only the transitive callers of async templates and local async closures
// here. Other templates remain in the ordinary specialization pass.
fn targets(program: &mut Program) -> Result<HashSet<String>> {
    let mut users: HashMap<String, Vec<String>> = HashMap::new();
    let mut pending = vec![];
    for item in &mut program.items {
        let Item::Function(f) = item else { continue };
        if !template(f) {
            continue;
        }
        let mut selected = asynchronous(f);
        walk_block(&mut f.body, &mut |e| {
            selected |= async_closure::marker(e);
            if let Expr::Call { func, .. } = e {
                if let Expr::Ident(name) = func.as_ref() {
                    users
                        .entry(name.name.clone())
                        .or_default()
                        .push(f.name.name.clone());
                }
            }
            Ok(())
        })?;
        if selected {
            pending.push(f.name.name.clone());
        }
    }
    let mut set = HashSet::new();
    while let Some(name) = pending.pop() {
        if set.insert(name.clone()) {
            if let Some(mut callers) = users.remove(&name) {
                pending.append(&mut callers);
            }
        }
    }
    Ok(set)
}
pub(super) fn expand(program: &mut Program, width: PointerWidth, origins: &Origins) -> Result<()> {
    let targets = targets(program)?;
    if targets.is_empty() {
        return Ok(());
    }
    let mut spec = Specializer::new(program, width, origins)?;
    for item in &program.items {
        match item {
            Item::Function(f) if !template(f) => {
                spec.signature(&mut f.clone(), &Bindings::new())?
            }
            Item::Static(d) => {
                spec.globals.insert(d.name.name.clone(), d.ty.clone());
            }
            Item::Const(d) if d.ty.is_some() => {
                spec.globals
                    .insert(d.name.name.clone(), d.ty.clone().unwrap());
            }
            _ => {}
        }
    }
    let mut scanner = Scanner {
        spec,
        targets,
        generated: Vec::new(),
        known: HashSet::new(),
    };
    let mut index = 0;
    while index < program.items.len() {
        match &mut program.items[index] {
            Item::Function(f) if !template(f) => scanner.function(f)?,
            Item::Impl(implementation) => {
                for f in &mut implementation.methods {
                    scanner.function(f)?;
                }
            }
            _ => {}
        }
        program.items.append(&mut scanner.generated);
        index += 1;
    }
    // No call is allowed to instantiate an ordinary synchronous copy later.
    program.items.retain(|item| !matches!(item,Item::Function(f) if template(f)&&scanner.targets.contains(&f.name.name)));
    Ok(())
}

struct Scanner {
    spec: Specializer,
    targets: HashSet<String>,
    generated: Vec<Item>,
    known: HashSet<String>,
}

impl Scanner {
    fn function(&mut self, f: &mut Function) -> Result<()> {
        self.spec.locals = self.spec.globals.clone();
        self.spec.current_owner = self.spec.module_owners.get(&f.span).copied().unwrap_or(0);
        for p in &f.params {
            self.spec.locals.insert(p.name.name.clone(), p.ty.clone());
        }
        self.spec.return_type = f.ret_type.clone();
        self.block(&mut f.body, f.ret_type.as_ref())
    }
    fn block(&mut self, b: &mut Block, tail: Option<&Type>) -> Result<()> {
        let previous = self.spec.locals.clone();
        let count = b.stmts.len();
        for (index, stmt) in b.stmts.iter_mut().enumerate() {
            match stmt {
                Stmt::Let {
                    name, ty, value, ..
                } => {
                    if let Some(value) = value {
                        self.expr(
                            value,
                            ty.as_ref().filter(|t| !matches!(t, Type::Infer(_))),
                            false,
                        )?;
                    }
                    if let Some(ty) = ty {
                        self.spec.locals.insert(name.name.clone(), ty.clone());
                    }
                }
                Stmt::Return { value: Some(e), .. } => {
                    self.expr(e, self.spec.return_type.clone().as_ref(), false)?;
                }
                Stmt::Expr(e) if index + 1 == count => self.expr(e, tail, false)?,
                Stmt::Expr(e) | Stmt::Semi(e) => self.expr(e, None, false)?,
                _ => {}
            }
        }
        self.spec.locals = previous;
        Ok(())
    }
    fn expr(&mut self, e: &mut Expr, expected: Option<&Type>, awaited: bool) -> Result<()> {
        super::expressions::rotate_try(e);
        if let Expr::Match { expr, arms, .. } = e {
            self.expr(expr, None, false)?;
            for arm in arms {
                if let Some(g) = &mut arm.guard {
                    self.expr(g, Some(&Type::Named("bool".into(), arm.span)), false)?;
                }
                self.expr(&mut arm.body, expected, false)?;
            }
            return Ok(());
        }
        if let Expr::Block(block) = e {
            return self.block(block, expected);
        }
        if let Expr::If {
            cond,
            then_block,
            else_block,
            span,
        } = e
        {
            self.expr(cond, Some(&Type::Named("bool".into(), *span)), false)?;
            self.block(then_block, expected)?;
            if let Some(other) = else_block {
                self.block(other, expected)?;
            }
            return Ok(());
        }
        if let Expr::Closure {
            params,
            ret_type,
            body,
            ..
        } = e
        {
            let saved = self.spec.locals.clone();
            let output = std::mem::replace(&mut self.spec.return_type, ret_type.clone());
            for param in params {
                self.spec.locals.insert(
                    param.name.name.clone(),
                    param.ty.clone().unwrap_or(Type::Infer(param.name.span)),
                );
            }
            self.expr(body, ret_type.as_ref(), false)?;
            self.spec.locals = saved;
            self.spec.return_type = output;
            return Ok(());
        }
        if let Expr::Call { func, args, span } = e {
            if let Expr::Ident(id) = func.as_mut() {
                if id.name == AWAIT && args.len() == 1 {
                    return self.expr(&mut args[0], expected, true);
                }
                let ordinary = self.spec.signatures.get(&id.name).cloned();
                for (n, arg) in args.iter_mut().enumerate() {
                    self.expr(arg, ordinary.as_ref().and_then(|s| s.params.get(n)), false)?;
                }
                let Some(original) = self
                    .spec
                    .functions
                    .get(&id.name)
                    .filter(|f| template(f) && self.targets.contains(&f.name.name))
                    .cloned()
                else {
                    return Ok(());
                };
                if self.spec.locals.contains_key(&id.name) {
                    return Err(invalid("an unshadowed async constructor", id.span));
                }
                let mut probe = Expr::Call {
                    func: func.clone(),
                    args: args.clone(),
                    span: *span,
                };
                // An inner await has its *completed* output type in the probe.
                walk(&mut probe, &mut |child| {
                    if let Some(value) = await_value(child) {
                        *child = value.clone();
                    }
                    Ok(())
                })?;
                let target = if awaited || !asynchronous(&original) {
                    expected
                        .map(|ty| self.spec.ty(ty, &Bindings::new()))
                        .transpose()?
                } else {
                    None
                };
                self.spec.expr(&mut probe, target.as_ref())?;
                let Expr::Call { func: callee, .. } = probe else {
                    return Err(invalid("a concrete async call", *span));
                };
                let Expr::Ident(instance) = *callee else {
                    return Err(invalid("a named async constructor", *span));
                };
                if self.known.insert(instance.name.clone()) {
                    let mut bindings = self
                        .spec
                        .function_bindings
                        .get(&instance.name)
                        .ok_or_else(|| {
                            invalid("concrete type arguments for an async constructor", *span)
                        })?
                        .clone();
                    // Probe-local nominal names are private to the first specializer.
                    // Restore their source applications for the real compilation.
                    for ty in bindings.values_mut() {
                        reify(ty, &self.spec)?;
                    }
                    let mut function = original;
                    function.name.name = instance.name.clone();
                    function.type_params.clear();
                    function.generic_params.clear();
                    for p in &mut function.params {
                        check_shadow(&p.name, &bindings)?;
                        p.ty = substitute(&p.ty, &bindings);
                    }
                    if let Some(ty) = &mut function.ret_type {
                        *ty = substitute(ty, &bindings);
                    }
                    for c in &mut function.contracts {
                        bind_expr(&mut c.condition, &bindings)?;
                    }
                    bind_block(&mut function.body, &bindings)?;
                    self.generated.push(Item::Function(function));
                }
                *func = Box::new(Expr::Ident(instance));
                return Ok(());
            }
        }
        // children() takes two callbacks, each called sequentially.
        let scanner = RefCell::new(self);
        children(
            e,
            &mut |e| scanner.borrow_mut().expr(e, None, false),
            &mut |b| scanner.borrow_mut().block(b, None),
        )
    }
}
fn reify(ty: &mut Type, spec: &Specializer) -> Result<()> {
    let mut replacements = HashMap::new();
    for (name, (base, arguments)) in &spec.origins {
        let span = ty.span();
        let args = arguments
            .iter()
            .map(|a| match a {
                InstanceArg::Type(t) => GenericArg::Type(t.clone()),
                InstanceArg::Const(c) => GenericArg::Const(c.expression.clone()),
            })
            .collect();
        replacements.insert(
            name.clone(),
            Type::GenericWithArgs {
                name: base.clone(),
                args,
                span,
            },
        );
    }
    for _ in 0..=replacements.len().min(128) {
        let old = ty.clone();
        replace_type(ty, &replacements);
        if *ty == old {
            return Ok(());
        }
    }
    Err(invalid("finite nested generic async arguments", ty.span()))
}
fn check_shadow(id: &Ident, b: &Bindings) -> Result<()> {
    if b.const_types.contains_key(&id.name) {
        return Err(invalid("a binding distinct from a const generic", id.span));
    }
    Ok(())
}
fn bind_block(block: &mut Block, b: &Bindings) -> Result<()> {
    for stmt in &mut block.stmts {
        if let Stmt::Let { name, ty, .. } = stmt {
            check_shadow(name, b)?;
            if let Some(ty) = ty {
                *ty = substitute(ty, b);
            }
        }
        match stmt {
            Stmt::Expr(e)
            | Stmt::Semi(e)
            | Stmt::Return { value: Some(e), .. }
            | Stmt::Let { value: Some(e), .. } => bind_expr(e, b)?,
            _ => {}
        }
    }
    Ok(())
}
fn bind_expr(expr: &mut Expr, b: &Bindings) -> Result<()> {
    match expr {
        Expr::Ident(id) => {
            if let Some(c) = b.constants.get(&id.name) {
                *expr = c.expression.clone();
                return Ok(());
            }
        }
        Expr::Cast { ty, .. } | Expr::Layout { ty, .. } => *ty = substitute(ty, b),
        Expr::Closure {
            params, ret_type, ..
        } => {
            for p in params {
                check_shadow(&p.name, b)?;
                if let Some(ty) = &mut p.ty {
                    *ty = substitute(ty, b);
                }
            }
            if let Some(ty) = ret_type {
                *ty = substitute(ty, b);
            }
        }
        Expr::For { var, .. } => check_shadow(var, b)?,
        Expr::Match { arms, .. } => {
            let mut names = HashSet::new();
            for arm in arms {
                pattern_bindings(&arm.pattern, &mut names);
            }
            if names.iter().any(|n| b.const_types.contains_key(n)) {
                return Err(invalid(
                    "patterns distinct from const generics",
                    expr.span(),
                ));
            }
        }
        _ => {}
    }
    children(expr, &mut |e| bind_expr(e, b), &mut |block| {
        bind_block(block, b)
    })
}
