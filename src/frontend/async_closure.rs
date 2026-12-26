//! Snapshot local closure captures before splitting an async function. A
//! direct invocation creates an ordinary task with a by-value environment.
//! Both the environment and the generated constructor retain module identity.
use super::*;
use std::cell::RefCell;

const MARKER: &str = "@async_closure";
pub(super) fn marker(expr: &Expr) -> bool {
    matches!(expr,Expr::Call{func,..} if matches!(func.as_ref(),Expr::Ident(name) if name.name==MARKER))
}
#[derive(Clone)]
struct Local {
    ty: Type,
    task: Option<Ident>,
}
struct Scanner {
    names: HashSet<String>,
    locals: HashMap<String, Local>,
    pending: Vec<Item>,
    serial: usize,
}
pub(super) fn expand(program: &mut Program) -> Result<()> {
    let mut scanner = Scanner {
        names: program.reserved_symbols.clone(),
        locals: HashMap::new(),
        pending: vec![],
        serial: 0,
    };
    for item in &program.items {
        let id = match item {
            Item::Function(f) => &f.name,
            Item::Struct(d) => &d.name,
            Item::Enum(d) => &d.name,
            Item::Static(d) => &d.name,
            Item::Const(d) => &d.name,
            Item::TypeAlias(d) => &d.name,
            _ => continue,
        };
        scanner.names.insert(id.name.clone());
    }
    let mut index = 0;
    while index < program.items.len() {
        match &mut program.items[index] {
            Item::Function(f) => scanner.function(f, &mut program.module_owners)?,
            Item::Impl(d) => {
                for f in &mut d.methods {
                    scanner.function(f, &mut program.module_owners)?;
                }
            }
            _ => {}
        }
        program.items.append(&mut scanner.pending);
        index += 1;
    }
    Ok(())
}
impl Scanner {
    fn function(&mut self, f: &mut Function, owners: &mut HashMap<Span, usize>) -> Result<()> {
        let mut needed = false;
        walk_block(&mut f.body, &mut |e| {
            needed |= marker(e);
            Ok(())
        })?;
        if !needed {
            return Ok(());
        }
        if !f.generic_params.is_empty() || !f.type_params.is_empty() {
            return Err(invalid(
                "async closure definitions require a concrete enclosing function",
                f.span,
            ));
        }
        self.locals.clear();
        for p in &f.params {
            self.names.insert(p.name.name.clone());
            self.local(&p.name, p.ty.clone());
        }
        collect_bindings(&f.body, &mut self.names);
        walk_block(&mut f.body, &mut |e| {
            if let Expr::Ident(id) = e {
                self.names.insert(id.name.clone());
            }
            Ok(())
        })?;
        let start = self.pending.len();
        self.block(&mut f.body)?;
        let owner = owners.get(&f.span).copied().unwrap_or(0);
        for item in &self.pending[start..] {
            let span = match item {
                Item::Function(f) => f.span,
                Item::Struct(d) => d.span,
                _ => continue,
            };
            owners.insert(span, owner);
        }
        Ok(())
    }
    fn fresh(&mut self, kind: &str, span: Span) -> Ident {
        loop {
            self.serial += 1;
            let name = format!("__aeth_async_{kind}_{}", self.serial);
            if self.names.insert(name.clone()) {
                return Ident { name, span };
            }
        }
    }
    fn local(&mut self, name: &Ident, ty: Type) {
        self.locals
            .insert(name.name.clone(), Local { ty, task: None });
    }
    fn block(&mut self, block: &mut Block) -> Result<()> {
        let saved = self.locals.clone();
        for statement in &mut block.stmts {
            match statement {
                Stmt::Let {
                    name, ty, value, ..
                } => {
                    if let Some(expr) = value {
                        if marker(expr) {
                            if !matches!(ty, Some(Type::Infer(_))) {
                                return Err(invalid("let name:_ for an async closure", name.span));
                            }
                            let (env, task) = self.lift(expr)?;
                            *ty = Some(env.clone());
                            self.locals.insert(
                                name.name.clone(),
                                Local {
                                    ty: env,
                                    task: Some(task),
                                },
                            );
                            continue;
                        }
                        self.expr(expr)?;
                    }
                    self.local(name, ty.clone().unwrap_or(Type::Infer(name.span)));
                }
                Stmt::Expr(e) | Stmt::Semi(e) | Stmt::Return { value: Some(e), .. } => {
                    self.expr(e)?
                }
                _ => {}
            }
        }
        self.locals = saved;
        Ok(())
    }
    fn expr(&mut self, e: &mut Expr) -> Result<()> {
        if marker(e) {
            return Err(invalid(
                "bind an async closure to a local before calling it",
                e.span(),
            ));
        }
        match e {
            Expr::Call { func, args, .. } => {
                if let Expr::Ident(id) = func.as_ref() {
                    if let Some(mut task) = self.locals.get(&id.name).and_then(|l| l.task.clone()) {
                        for arg in args.iter_mut() {
                            self.expr(arg)?;
                        }
                        task.span = id.span;
                        args.insert(0, Expr::Ident(id.clone()));
                        *func = Box::new(Expr::Ident(task));
                        return Ok(());
                    }
                }
            }
            Expr::Ident(id) if self.locals.get(&id.name).is_some_and(|l| l.task.is_some()) => {
                return Err(invalid(
                    "invoke a local async closure directly to obtain a task",
                    id.span,
                ));
            }
            Expr::Closure { params, body, .. } => {
                let saved = self.locals.clone();
                for p in params {
                    self.local(&p.name, p.ty.clone().unwrap_or(Type::Infer(p.name.span)));
                }
                self.expr(body)?;
                self.locals = saved;
                return Ok(());
            }
            Expr::For {
                var, iter, body, ..
            } => {
                self.expr(iter)?;
                let saved = self.locals.clone();
                self.local(var, Type::Infer(var.span));
                self.block(body)?;
                self.locals = saved;
                return Ok(());
            }
            Expr::Match { expr, arms, .. } => {
                self.expr(expr)?;
                for arm in arms {
                    let saved = self.locals.clone();
                    let mut names = HashSet::new();
                    pattern_bindings(&arm.pattern, &mut names);
                    for name in names {
                        self.locals.insert(
                            name,
                            Local {
                                ty: Type::Infer(arm.span),
                                task: None,
                            },
                        );
                    }
                    if let Some(guard) = &mut arm.guard {
                        self.expr(guard)?;
                    }
                    self.expr(&mut arm.body)?;
                    self.locals = saved;
                }
                return Ok(());
            }
            _ => {}
        }
        let scanner = RefCell::new(self);
        children(e, &mut |e| scanner.borrow_mut().expr(e), &mut |b| {
            scanner.borrow_mut().block(b)
        })
    }
    fn lift(&mut self, e: &mut Expr) -> Result<(Type, Ident)> {
        let span = e.span();
        let Expr::Call { args, .. } = e else {
            unreachable!()
        };
        let Some(Expr::Closure {
            params,
            ret_type: Some(output),
            body,
            ..
        }) = args.first_mut()
        else {
            return Err(invalid(
                "a typed async closure with an explicit return type",
                span,
            ));
        };
        let environment = self.fresh("captures", span);
        let receiver = self.fresh("environment", span);
        let task = self.fresh("closure", span);
        let ty = named(&environment.name, span);
        let mut bound = params
            .iter()
            .map(|p| p.name.name.clone())
            .collect::<HashSet<_>>();
        let mut captures = Vec::<(Ident, Type)>::new();
        let mut bad = None;
        closures::walk_free(
            body,
            &mut bound,
            false,
            &|_| false,
            &mut |id, write, binding| {
                if binding {
                    return None;
                }
                let local = self.locals.get(&id.name)?;
                if write
                    || local.task.is_some()
                    || matches!(
                        local.ty,
                        Type::Ref { .. } | Type::Owned { .. } | Type::Dyn(..) | Type::Infer(_)
                    )
                {
                    bad = Some(id.span);
                    return None;
                }
                let index = match captures.iter().position(|(n, _)| n.name == id.name) {
                    Some(i) => i,
                    None => {
                        captures.push((id.clone(), local.ty.clone()));
                        captures.len() - 1
                    }
                };
                Some(Expr::Field {
                    expr: Box::new(Expr::Ident(Ident {
                        name: receiver.name.clone(),
                        span: Span::new(id.span.start, id.span.start, id.span.file_id),
                    })),
                    field: Ident {
                        name: format!("capture_{index}"),
                        span: id.span,
                    },
                    span: id.span,
                })
            },
        );
        if let Some(span) = bad {
            return Err(invalid("async closure captures must be immutable typed copies without owners or references",span));
        }
        let fields: Vec<Field> = captures
            .iter()
            .enumerate()
            .map(|(i, (id, ty))| Field {
                name: Ident {
                    name: format!("capture_{i}"),
                    span: id.span,
                },
                ty: ty.clone(),
                span: id.span,
            })
            .collect();
        let values = fields
            .iter()
            .zip(captures)
            .map(|(field, (id, _))| (field.name.clone(), Expr::Ident(id)))
            .collect();
        self.pending.push(Item::Struct(StructDef {
            name: environment.clone(),
            fields,
            span,
            annotations: vec![],
            invariants: vec![],
            is_pub: false,
            generic_params: vec![],
            type_params: vec![],
        }));
        let mut parameters = vec![Param {
            name: receiver,
            mutable: false,
            ownership: Ownership::Own,
            ty: ty.clone(),
            span,
        }];
        for p in params {
            parameters.push(Param {
                name: p.name.clone(),
                mutable: false,
                ownership: Ownership::Own,
                ty: p
                    .ty
                    .clone()
                    .ok_or_else(|| invalid("typed async closure parameters", p.name.span))?,
                span: p.name.span,
            });
        }
        let body = match body.as_ref() {
            Expr::Block(b) => b.clone(),
            other => Block {
                stmts: vec![Stmt::Expr(other.clone())],
                span: other.span(),
            },
        };
        self.pending.push(Item::Function(Function {
            name: task.clone(),
            params: parameters,
            ret_type: Some(output.clone()),
            body,
            span,
            annotations: vec![Annotation {
                name: Ident {
                    name: "async".into(),
                    span,
                },
                args: vec![],
                span,
            }],
            contracts: vec![],
            effects: EffectSet::default(),
            is_pub: false,
            generic_params: vec![],
            type_params: vec![],
        }));
        *e = Expr::StructLit {
            name: environment,
            fields: values,
            span,
        };
        Ok((ty, task))
    }
}
