//! Run the ordinary matcher once. Its checked patterns and guards pick the
//! next state and initialize that arm's copyable bindings. Only the selected
//! arm executes, even if the subject or a guard has side effects.
use super::*;

pub(super) fn suspends(arms: &[MatchArm]) -> Result<bool> {
    let mut suspends = false;
    for arm in arms {
        if let Some(g) = &arm.guard {
            if nested_await(g)? {
                return Err(invalid("a suspension-free match guard", g.span()));
            }
        }
        suspends |= nested_await(&arm.body)?;
    }
    Ok(suspends)
}

impl Builder<'_> {
    fn payload_types(&self, ty: &Type, variant: &str) -> Option<Vec<Type>> {
        let base = match ty {
            Type::Named(name, _) | Type::Generic(name, ..) | Type::GenericWithArgs { name, .. } => {
                name
            }
            _ => return None,
        };
        let def = self.inventory.variants.get(base)?;
        let fields = &def.variants.iter().find(|v| v.name.name == variant)?.fields;
        let args: Vec<_> = match ty {
            Type::Generic(_, ts, _) => ts.iter().collect(),
            Type::GenericWithArgs { args, .. } => args
                .iter()
                .map(|a| match a {
                    GenericArg::Type(t) => Some(t),
                    _ => None,
                })
                .collect::<Option<_>>()?,
            _ => Vec::new(),
        };
        let mut bindings = Bindings::new();
        if args.len() != def.type_params.len() {
            return None;
        }
        for (p, t) in def.type_params.iter().zip(args) {
            bindings.insert(p.name.clone(), t.clone());
        }
        Some(fields.iter().map(|t| substitute(t, &bindings)).collect())
    }

    fn select_slots(
        &mut self,
        pat: &Pattern,
        ty: Option<&Type>,
        slots: &mut Vec<usize>,
    ) -> Result<()> {
        let ty = ty
            .map(|t| self.canonical(t, &mut HashSet::new()))
            .transpose()?;
        let (children, fields) = match pat {
            Pattern::Binding {
                name,
                mutable,
                span,
            } => {
                let ty = ty.ok_or_else(|| {
                    invalid("a typed subject for suspending match bindings", *span)
                })?;
                if matches!(ty, Type::Ref { .. } | Type::Owned { .. }) {
                    return Err(invalid(
                        "copyable by-value suspending match bindings",
                        *span,
                    ));
                }
                slots.push(self.slot(slots, name.name.clone(), ty, *mutable)?);
                return Ok(());
            }
            Pattern::Tuple { elements, .. } => (
                elements,
                match ty {
                    Some(Type::Tuple(ts, _)) => Some(ts),
                    _ => None,
                },
            ),
            Pattern::Variant {
                fields, variant, ..
            } => (
                fields,
                ty.as_ref()
                    .and_then(|t| self.payload_types(t, &variant.name)),
            ),
            Pattern::Struct { span, .. } => {
                return Err(invalid(
                    "a tuple or enum pattern in a suspending match",
                    *span,
                ))
            }
            _ => return Ok(()),
        };
        for (i, p) in children.iter().enumerate() {
            self.select_slots(p, fields.as_ref().and_then(|v| v.get(i)), slots)?;
        }
        Ok(())
    }

    fn phase_value(&mut self, target: usize, captures: &[usize]) -> Result<Expr> {
        let mut text = String::from("fn selected(){");
        for &index in captures {
            text += &self.persist(index);
        }
        text += &format!("{}}}", target * 2);
        let Item::Function(f) = self.parse(&text)?.remove(0) else {
            unreachable!()
        };
        Ok(Expr::Block(f.body))
    }

    pub(super) fn select(
        &mut self,
        stmt: &mut Stmt,
        from: usize,
        live: &mut Vec<usize>,
        loops: Option<(usize, usize)>,
        terminal: bool,
    ) -> Result<Option<(usize, bool)>> {
        let candidate = match stmt {
            Stmt::Let { value: Some(e), .. } | Stmt::Return { value: Some(e), .. } => e,
            Stmt::Expr(e) | Stmt::Semi(e) => e,
            _ => return Ok(None),
        };
        let Expr::Match { arms, .. } = candidate else {
            return Ok(None);
        };
        if !suspends(arms)? {
            return Ok(None);
        }
        let mut joined = live.clone();
        let mut dest = std::mem::replace(
            stmt,
            Stmt::Empty {
                span: self.synthetic_span(),
            },
        );
        let mut decision = match &mut dest {
            Stmt::Let {
                value,
                ty: Some(ty),
                name,
                mutable,
                ..
            } => {
                joined.push(self.slot(live, name.name.clone(), ty.clone(), *mutable)?);
                value.take().unwrap()
            }
            Stmt::Let { span, .. } => {
                return Err(invalid("a typed destination for a suspending value", *span))
            }
            Stmt::Return { value, .. } => value.take().unwrap(),
            Stmt::Expr(e) | Stmt::Semi(e) => std::mem::replace(e, unit(self.synthetic_span())),
            _ => unreachable!(),
        };
        // A standalone match may have statement-only arms. Check any
        // produced values as unit, so a misplaced non-unit tail still fails.
        let statement = matches!(dest, Stmt::Semi(_))
            || matches!(dest, Stmt::Expr(_))
                && (!terminal
                    || matches!(self.task.output, Type::Unit(_))
                    || matches!(&self.task.output,Type::Named(n,_) if n=="void"));
        if statement {
            let span = self.synthetic_span();
            dest = Stmt::Let {
                name: Ident {
                    name: self.fresh("unit"),
                    span,
                },
                ty: Some(Type::Unit(span)),
                value: None,
                mutable: false,
                span,
            };
        }
        let Expr::Match { expr, arms, .. } = &mut decision else {
            unreachable!()
        };
        let subject = if let Some(call) = await_value(expr) {
            self.operand_type(indirect::child(&mut call.clone())?, live, &[])
        } else {
            self.operand_type(expr, live, &[])
        };
        let dispatch = self.prefix(expr, false, from, live, loops)?;
        let after = self.new_segment(&joined);
        let mut targets = Vec::new();
        let mut reaches = false;
        for arm in arms {
            let mut inner = live.clone();
            self.select_slots(&arm.pattern, subject.as_ref(), &mut inner)?;
            let entry = self.new_segment(&inner);
            targets.push(entry);
            let tag = self.phase_value(entry, &inner[live.len()..])?;
            let mut block = match std::mem::replace(&mut arm.body, tag) {
                Expr::Block(b) => b,
                v => Block {
                    span: arm.span,
                    stmts: vec![Stmt::Expr(v)],
                },
            };
            if !statement || matches!(block.stmts.last(), Some(Stmt::Expr(_))) {
                value_join::bind_tail(&mut block, &dest, self.synthetic_span())?;
            }
            if let Some(last) =
                self.split_statements(block.stmts, entry, &mut inner, loops, false, false)?
            {
                self.jump(last, after);
                reaches = true;
            }
        }
        validate_user_expr(&mut decision, 0)?;
        self.segments[dispatch].outgoing = live.clone();
        self.segments[dispatch].exit = Exit::Select(decision, targets);
        *live = joined;
        Ok(Some((after, reaches)))
    }
}
