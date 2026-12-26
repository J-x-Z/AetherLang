//! Lift nested awaits into the existing dispatcher. Temporaries live through
//! the prefix only. Even a simple read can change while the child is pending.
use super::*;
use crate::frontend::try_shape::TryShape;
use std::cell::RefCell;

#[derive(Default)]
pub(super) struct Inventory {
    pub(super) heap: Option<indirect::Hosted>,
    functions: HashMap<String, Signature>,
    globals: HashMap<String, Type>,
    enums: HashMap<String, TryShape>,
    pub(super) variants: HashMap<String, EnumDef>,
    fields: HashMap<(String, String), Type>,
}
impl Inventory {
    pub(super) fn new(program: &Program, heap: Option<indirect::Hosted>) -> Self {
        let mut names = Self {
            heap,
            ..Self::default()
        };
        for item in &program.items {
            match item {
                Item::Function(f) if f.type_params.is_empty() && f.generic_params.is_empty() => {
                    names.functions.insert(
                        f.name.name.clone(),
                        Signature {
                            params: f.params.iter().map(|p| p.ty.clone()).collect(),
                            ret: f.ret_type.clone().unwrap_or(Type::Unit(f.span)),
                        },
                    );
                }
                Item::Static(s) => {
                    names.globals.insert(s.name.name.clone(), s.ty.clone());
                }
                Item::Const(c) => {
                    if let Some(t) = &c.ty {
                        names.globals.insert(c.name.name.clone(), t.clone());
                    }
                }
                Item::Enum(d) => {
                    names.variants.insert(d.name.name.clone(), d.clone());
                    if let Some(shape) = TryShape::classify(
                        d.variants
                            .iter()
                            .map(|v| (v.name.name.as_str(), v.fields.len())),
                    ) {
                        names.enums.insert(d.name.name.clone(), shape);
                    }
                }
                Item::Struct(d) => {
                    for field in &d.fields {
                        names.fields.insert(
                            (d.name.name.clone(), field.name.name.clone()),
                            field.ty.clone(),
                        );
                    }
                }
                _ => {}
            }
        }
        names
    }
}

// The parser binds a postfix '?' more tightly than prefix await. Both
// spellings apply propagation to the completed value, never the frame.
pub(super) fn rotate_try(e: &mut Expr) {
    if let Some(Expr::Try { expr, span }) = await_value(e) {
        let mut awaited = e.clone();
        let Expr::Call { args, .. } = &mut awaited else {
            return;
        };
        args[0] = (**expr).clone();
        *e = Expr::Try {
            expr: Box::new(awaited),
            span: *span,
        };
    }
}
fn binding(name: Ident) -> Pattern {
    Pattern::Binding {
        span: name.span,
        name,
        mutable: false,
    }
}
fn arm(span: Span, variant: &str, fields: Vec<Pattern>, body: Expr) -> MatchArm {
    MatchArm {
        span,
        body,
        guard: None,
        pattern: Pattern::Variant {
            enum_name: None,
            variant: Ident {
                name: variant.into(),
                span,
            },
            fields,
            span,
        },
    }
}
impl Builder<'_> {
    pub(super) fn propagate(&mut self, block: &mut Block) -> Result<()> {
        for stmt in &mut block.stmts {
            match stmt {
                Stmt::Expr(e)
                | Stmt::Semi(e)
                | Stmt::Return { value: Some(e), .. }
                | Stmt::Let { value: Some(e), .. } => self.propagate_expr(e)?,
                _ => {}
            }
        }
        Ok(())
    }
    fn propagate_expr(&mut self, e: &mut Expr) -> Result<()> {
        if matches!(e, Expr::Closure { .. }) {
            return Ok(());
        }
        rotate_try(e);
        {
            let builder = RefCell::new(&mut *self);
            children(
                e,
                &mut |e| builder.borrow_mut().propagate_expr(e),
                &mut |b| builder.borrow_mut().propagate(b),
            )?;
        }
        let Expr::Try { expr, span } = e else {
            return Ok(());
        };
        let span = *span;
        let output = self.canonical(&self.task.output, &mut HashSet::new())?;
        let base = match &output {
            Type::Named(base, _)
            | Type::Generic(base, ..)
            | Type::GenericWithArgs { name: base, .. } => base,
            _ => {
                return Err(invalid(
                    "? requires an async Result or Option return type",
                    span,
                ))
            }
        };
        let shape = self
            .inventory
            .enums
            .get(base)
            .ok_or_else(|| invalid("? requires an async Result or Option return type", span))?;
        if let Some(call) = await_value(expr) {
            let mut call = call.clone();
            if let Expr::Call { func, .. } = indirect::child(&mut call)? {
                if let Expr::Ident(id) = func.as_ref() {
                    if let Some(child) = self.tasks.get(&id.name) {
                        let input = self.canonical(&child.output, &mut HashSet::new())?;
                        let family = match &input {
                            Type::Named(n, _)
                            | Type::Generic(n, ..)
                            | Type::GenericWithArgs { name: n, .. } => self.inventory.enums.get(n),
                            _ => None,
                        };
                        if !family.is_some_and(|other| other.has_error == shape.has_error) {
                            return Err(invalid(
                                "? needs the same Result or Option family as its async return",
                                span,
                            ));
                        }
                    }
                }
            }
        }
        let (ok, fail) = if shape.has_error {
            ("Ok", "Err")
        } else {
            ("Some", "None")
        };
        let payload = Ident {
            name: self.fresh("ok"),
            span: self.synthetic_span(),
        };
        let error = Ident {
            name: self.fresh("err"),
            span: self.synthetic_span(),
        };
        let path = Expr::Path {
            segments: vec![
                Ident {
                    name: base.clone(),
                    span,
                },
                Ident {
                    name: fail.into(),
                    span,
                },
            ],
            span: self.synthetic_span(),
        };
        let (fields, value) = if shape.has_error {
            (
                vec![binding(error.clone())],
                Expr::Call {
                    func: Box::new(path),
                    args: vec![Expr::Ident(error)],
                    span: self.synthetic_span(),
                },
            )
        } else {
            (vec![], path)
        };
        // Keep the failure return in the source chunk. The regular return
        // rewrite sets Finished and moves the error into Ready exactly once.
        *e = Expr::Match {
            expr: expr.clone(),
            span,
            arms: vec![
                arm(
                    span,
                    ok,
                    vec![binding(payload.clone())],
                    Expr::Ident(payload),
                ),
                arm(
                    span,
                    fail,
                    fields,
                    Expr::Block(Block {
                        span: self.synthetic_span(),
                        stmts: vec![Stmt::Return {
                            value: Some(value),
                            span: self.synthetic_span(),
                        }],
                    }),
                ),
            ],
        };
        Ok(())
    }
    pub(super) fn operand_type(&self, e: &Expr, live: &[usize], prefix: &[Stmt]) -> Option<Type> {
        match e {
            Expr::Ident(id) => prefix
                .iter()
                .rev()
                .find_map(|stmt| match stmt {
                    Stmt::Let { name, ty, .. } if name.name == id.name => ty.clone(),
                    _ => None,
                })
                .or_else(|| {
                    live.iter()
                        .rev()
                        .map(|&i| &self.slots[i])
                        .find(|s| s.name == id.name)
                        .map(|s| s.ty.clone())
                })
                .or_else(|| self.inventory.globals.get(&id.name).cloned()),
            Expr::Call { func, .. } => {
                if let Expr::Ident(id) = &**func {
                    self.inventory
                        .functions
                        .get(&id.name)
                        .map(|s| s.ret.clone())
                } else {
                    None
                }
            }
            Expr::Cast { ty, .. } => Some(ty.clone()),
            Expr::Binary {
                op,
                left,
                right,
                span,
            } => match op {
                BinOp::And
                | BinOp::Or
                | BinOp::Eq
                | BinOp::Ne
                | BinOp::Lt
                | BinOp::Gt
                | BinOp::Le
                | BinOp::Ge => Some(named("bool", *span)),
                _ => self
                    .operand_type(left, live, prefix)
                    .or_else(|| self.operand_type(right, live, prefix)),
            },
            Expr::Index { expr, .. } => match self.operand_type(expr, live, prefix)? {
                Type::Array { elem, .. }
                | Type::ArrayExpr { elem, .. }
                | Type::Pointer(elem, _) => Some(*elem),
                _ => None,
            },
            Expr::Field { expr, field, .. } => {
                let source = self.operand_type(expr, live, prefix)?;
                let mut ty = &source;
                while let Type::Owned { inner, .. }
                | Type::Ref { inner, .. }
                | Type::Pointer(inner, _) = ty
                {
                    ty = inner;
                }
                self.inventory
                    .fields
                    .get(&(nominal_name(ty)?.into(), field.name.clone()))
                    .cloned()
            }
            _ => None,
        }
    }
    fn save_operand(&mut self, e: &mut Expr, ty: Type, mutable: bool, prefix: &mut Vec<Stmt>) {
        let span = e.span();
        let name = Ident {
            name: self.fresh("operand"),
            span,
        };
        let value = std::mem::replace(e, Expr::Ident(name.clone()));
        prefix.push(Stmt::Let {
            name,
            mutable,
            ty: Some(ty),
            value: Some(value),
            span,
        });
    }
    fn freeze(
        &mut self,
        e: &mut Expr,
        hint: Option<Type>,
        live: &[usize],
        prefix: &mut Vec<Stmt>,
    ) -> Result<()> {
        if matches!(e, Expr::Literal(..)) {
            return Ok(());
        }
        let ty = hint
            .or_else(|| self.operand_type(e, live, prefix))
            .ok_or_else(|| {
                invalid(
                    "a typed by-value operand across await; bind it to an explicit local first",
                    e.span(),
                )
            })?;
        if matches!(
            self.canonical(&ty, &mut HashSet::new())?,
            Type::Ref { .. } | Type::Dyn(..)
        ) {
            return Err(Error::semantic_expected(
                "E2405",
                "a by-value operand before a later suspension, without checked references",
                e.span(),
            ));
        }
        self.save_operand(e, ty, false, prefix);
        Ok(())
    }
    fn lift_operands(
        &mut self,
        args: &mut [Expr],
        sig: Option<&Signature>,
        live: &[usize],
        prefix: &mut Vec<Stmt>,
    ) -> Result<()> {
        let mut last = None;
        for (index, arg) in args.iter().enumerate() {
            if nested_await(arg)? {
                last = Some(index);
            }
        }
        let Some(last) = last else { return Ok(()) };
        for (index, arg) in args.iter_mut().enumerate().take(last + 1) {
            let hint = sig.and_then(|s| s.params.get(index)).cloned();
            // Bind the whole branching argument. The statement splitter
            // creates one join slot, evaluating only the selected branch.
            let join = match arg {
                Expr::If { .. } | Expr::Block(_) => nested_await(arg)?,
                Expr::Match { arms, .. } => selection::suspends(arms)?,
                _ => false,
            };
            if join && hint.is_some() {
                self.freeze(arg, hint, live, prefix)?;
                continue;
            }
            let saved = await_value(arg).is_some();
            self.lift(arg, false, live, prefix)?;
            if index < last && !saved {
                self.freeze(arg, hint, live, prefix)?;
            }
        }
        Ok(())
    }
    fn lift(
        &mut self,
        e: &mut Expr,
        direct: bool,
        live: &[usize],
        prefix: &mut Vec<Stmt>,
    ) -> Result<()> {
        if !nested_await(e)? {
            return Ok(());
        }
        if await_value(e).is_some() {
            let Expr::Call {
                args: inner, span, ..
            } = e
            else {
                unreachable!()
            };
            let Expr::Call { func, args, .. } = indirect::child(&mut inner[0])? else {
                return Err(invalid("an async constructor", *span));
            };
            let Expr::Ident(name) = &**func else {
                return Err(invalid("a direct async constructor", *span));
            };
            let sig = self.inventory.functions.get(&name.name).cloned();
            self.lift_operands(args, sig.as_ref(), live, prefix)?;
            if !direct {
                let child = self.tasks.get(&name.name).ok_or_else(|| {
                    invalid(
                        "await in a value expression requires an async function returning a value",
                        *span,
                    )
                })?;
                if matches!(child.output, Type::Unit(_))
                    || matches!(&child.output,Type::Named(name,_) if name=="void")
                {
                    return Err(invalid(
                        "await in a value expression requires a non-unit result",
                        *span,
                    ));
                }
                self.save_operand(e, child.output.clone(), false, prefix);
            }
            return Ok(());
        }
        match e {
            Expr::Binary {
                op,
                left,
                right,
                span,
            } => {
                if op.is_assignment() {
                    if !matches!(&**left, Expr::Ident(_)) {
                        return Err(invalid("a direct local for await assignment", *span));
                    }
                    return self.lift(right, false, live, prefix);
                }
                self.lift(left, false, live, prefix)?;
                if !nested_await(right)? {
                    return Ok(());
                }
                if matches!(op, BinOp::And | BinOp::Or) {
                    let span = *span;
                    self.save_operand(left, named("bool", span), true, prefix);
                    let cond = if *op == BinOp::Or {
                        Box::new(Expr::Unary {
                            op: UnOp::Not,
                            expr: left.clone(),
                            span: self.synthetic_span(),
                        })
                    } else {
                        left.clone()
                    };
                    let assign = Expr::Binary {
                        left: left.clone(),
                        op: BinOp::Assign,
                        right: right.clone(),
                        span: self.synthetic_span(),
                    };
                    prefix.push(Stmt::Semi(Expr::If {
                        span: self.synthetic_span(),
                        cond,
                        then_block: Block {
                            stmts: vec![Stmt::Semi(assign)],
                            span,
                        },
                        else_block: None,
                    }));
                    *e = (**left).clone();
                } else {
                    self.freeze(left, None, live, prefix)?;
                    self.lift(right, false, live, prefix)?;
                }
            }
            Expr::Call { func, args, span } => {
                let sig = match &**func {
                    Expr::Ident(id) => self.inventory.functions.get(&id.name).cloned(),
                    Expr::Path { .. } => None,
                    _ => {
                        return Err(invalid(
                            "a named callee for arguments containing await",
                            *span,
                        ))
                    }
                };
                self.lift_operands(args, sig.as_ref(), live, prefix)?;
            }
            Expr::Tuple { elements, .. } | Expr::Array { elements, .. } => {
                self.lift_operands(elements, None, live, prefix)?
            }
            Expr::Unary { expr, .. }
            | Expr::Cast { expr, .. }
            | Expr::Deref { expr, .. }
            | Expr::Ref { expr, .. }
            | Expr::Field { expr, .. }
            | Expr::Match { expr, .. } => self.lift(expr, false, live, prefix)?,
            _ => {}
        }
        Ok(())
    }
    pub(super) fn prefix(
        &mut self,
        expr: &mut Expr,
        direct: bool,
        id: usize,
        live: &[usize],
        loops: Option<(usize, usize)>,
    ) -> Result<usize> {
        let mut prefix = vec![];
        self.lift(expr, direct, live, &mut prefix)?;
        if prefix.is_empty() {
            return Ok(id);
        }
        // Prefix-only bindings are restored by the final segment, which
        // consumes them. They are absent from the original outgoing edge.
        self.split_statements(prefix, id, &mut live.to_vec(), loops, false, false)?
            .ok_or_else(|| invalid("a reachable suspension operand", expr.span()))
    }
}

// Only a reference whose every use remains in one ordinary, checked chunk
// can be stack-only. Branches and loop edges are conservative boundaries.
pub(super) struct Uses {
    last: HashMap<String, usize>,
    boundary: Vec<usize>,
}
impl Uses {
    pub(super) fn scan(stmts: &mut [Stmt], in_loop: bool) -> Result<Self> {
        let mut last = HashMap::new();
        let mut boundary = vec![stmts.len(); stmts.len() + 1];
        for (index, stmt) in stmts.iter_mut().enumerate().rev() {
            let mut splits = matches!(stmt, Stmt::Break { .. } | Stmt::Continue { .. });
            let expr = match stmt {
                Stmt::Expr(e) | Stmt::Semi(e) => Some(e),
                Stmt::Let { value, .. } | Stmt::Return { value, .. } => value.as_mut(),
                _ => None,
            };
            if let Some(expr) = expr {
                splits |= in_loop
                    && matches!(expr, Expr::If { .. } | Expr::Block(_) | Expr::Match { .. });
                walk(expr, &mut |e| {
                    if let Expr::Ident(id) = e {
                        last.entry(id.name.clone()).or_insert(index);
                    }
                    splits |= await_value(e).is_some();
                    Ok(())
                })?;
            }
            boundary[index] = if splits { index } else { boundary[index + 1] };
        }
        Ok(Self { last, boundary })
    }
    pub(super) fn in_chunk(&self, index: usize, name: &str) -> bool {
        self.last
            .get(name)
            .is_none_or(|&last| last < self.boundary[index + 1])
    }
    // Once the direct child constructor consumes an owned input, the child
    // is its sole owner. Never save a second copy on the parent edge. Leave
    // later uses in the normal checker so moving twice is still diagnosed.
    pub(super) fn transfer(
        &self,
        builder: &Builder<'_>,
        index: usize,
        stmt: &Stmt,
        expr: &Expr,
        live: &mut Vec<usize>,
    ) {
        let expr = if indirect::boxed(expr) {
            let Expr::Call { args, .. } = expr else {
                return;
            };
            let [child] = args.as_slice() else { return };
            child
        } else {
            expr
        };
        let Expr::Call { func, args, .. } = expr else {
            return;
        };
        let Expr::Ident(name) = &**func else { return };
        let Some(child) = builder.tasks.get(&name.name) else {
            return;
        };
        for (formal, arg) in child.function.params.iter().zip(args) {
            let Expr::Ident(id) = arg else { continue };
            if !matches!(
                formal.ty,
                Type::Owned {
                    ownership: Ownership::Own,
                    ..
                }
            ) || matches!(stmt,Stmt::Let{name,..} if name.name==id.name)
                || self.last.get(&id.name).is_some_and(|&last| last > index)
            {
                continue;
            }
            live.retain(|&slot| !builder.slots[slot].owned || builder.slots[slot].name != id.name);
        }
    }
}
