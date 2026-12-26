//! A typed value join has a slot on the outgoing edge, never on entry to
//! either arm. Only the arm taken can initialize it. No default T is needed.
use super::*;

pub(super) fn bind_tail(block: &mut Block, dest: &Stmt, span: Span) -> Result<()> {
    // The parser can keep a trailing semicolon after break/continue as
    // Empty. A discarded expression remains Semi and is not a value.
    while matches!(block.stmts.last(), Some(Stmt::Empty { .. })) {
        block.stmts.pop();
    }
    match block.stmts.last() {
        Some(Stmt::Expr(_)) => {}
        Some(Stmt::Return { .. } | Stmt::Break { .. } | Stmt::Continue { .. }) => return Ok(()),
        _ => {
            return Err(invalid(
                "a value or control transfer at the end of each suspending arm",
                block.span,
            ))
        }
    }
    let Some(Stmt::Expr(value)) = block.stmts.pop() else {
        unreachable!()
    };
    block.stmts.push(match dest {
        Stmt::Let {
            name, ty, mutable, ..
        } => Stmt::Let {
            name: Ident {
                name: name.name.clone(),
                span,
            },
            ty: ty.clone(),
            mutable: *mutable,
            value: Some(value),
            span,
        },
        _ => Stmt::Return {
            value: Some(value),
            span,
        },
    });
    Ok(())
}

impl Builder<'_> {
    pub(super) fn value_join(&mut self, stmt: &mut Stmt, live: &[usize]) -> Result<Option<usize>> {
        let value = match stmt {
            Stmt::Let { value: Some(v), .. } | Stmt::Return { value: Some(v), .. } => v,
            _ => return Ok(None),
        };
        if !matches!(value, Expr::If { .. } | Expr::Block(_)) || !nested_await(value)? {
            return Ok(None);
        }
        // Move the original operands, including their source spans, into a
        // statement. Its selected tail retains the original binding type.
        let mut original = std::mem::replace(
            stmt,
            Stmt::Empty {
                span: self.synthetic_span(),
            },
        );
        let (mut value, slot) = match &mut original {
            Stmt::Let {
                value,
                ty: Some(t),
                name,
                mutable,
                ..
            } => {
                let slot = self.slot(live, name.name.clone(), t.clone(), *mutable)?;
                (value.take().unwrap(), Some(slot))
            }
            Stmt::Let { span, .. } => {
                return Err(invalid("a typed destination for a suspending value", *span))
            }
            Stmt::Return { value, .. } => (value.take().unwrap(), None),
            _ => unreachable!(),
        };
        match &mut value {
            Expr::If {
                then_block,
                else_block,
                span,
                ..
            } => {
                let other = else_block
                    .as_mut()
                    .ok_or_else(|| invalid("an else arm for a suspending value", *span))?;
                bind_tail(then_block, &original, self.synthetic_span())?;
                bind_tail(other, &original, self.synthetic_span())?;
            }
            Expr::Block(block) => bind_tail(block, &original, self.synthetic_span())?,
            _ => unreachable!(),
        }
        *stmt = Stmt::Semi(value);
        Ok(slot)
    }
}
