//! A box_task edge has constant-size storage even if the child contains a
//! back-edge to the same frame. Ordinary edges stay allocation-free.
use super::*;

pub(super) fn boxed(expr: &Expr) -> bool {
    matches!(expr,Expr::Call{func,..} if matches!(&**func,Expr::Ident(id) if id.name=="box_task"))
}
pub(super) fn child(expr: &mut Expr) -> Result<&mut Expr> {
    if !boxed(expr) {
        return Ok(expr);
    }
    let Expr::Call { args, span, .. } = expr else {
        unreachable!()
    };
    if args.len() != 1 || !matches!(args[0], Expr::Call { .. }) {
        return Err(invalid(
            "box_task requires one fresh async constructor",
            *span,
        ));
    }
    Ok(&mut args[0])
}

/// Memoize subtree heights, not just visited bits. The maximum direct nesting
/// must not depend on HashMap iteration order or declaration order.
pub(super) fn graph(tasks: &HashMap<String, Task>) -> Result<Option<Span>> {
    fn visit(
        name: &str,
        tasks: &HashMap<String, Task>,
        active: &mut HashSet<String>,
        heights: &mut HashMap<String, usize>,
        heap: &mut Option<Span>,
    ) -> Result<usize> {
        if let Some(h) = heights.get(name) {
            return Ok(*h);
        }
        let function = &tasks[name].function;
        if !active.insert(name.into()) {
            return Err(invalid(
                "recursive async frames require explicit box_task indirection",
                function.span,
            ));
        }
        if active.len() > 32 {
            return Err(invalid("async nesting depth at most 32", function.span));
        }
        let mut calls = vec![];
        walk_block(&mut function.body.clone(), &mut |e| {
            expressions::rotate_try(e);
            if let Some(value @ Expr::Call { func, .. }) = await_value(e) {
                if boxed(value) {
                    *heap = Some(value.span());
                } else if let Expr::Ident(n) = &**func {
                    if tasks.contains_key(&n.name) {
                        calls.push(n.name.clone());
                    }
                }
            }
            Ok(())
        })?;
        let mut height = 1;
        for child in calls {
            height = height.max(visit(&child, tasks, active, heights, heap)? + 1);
        }
        if height > 32 {
            return Err(invalid("async nesting depth at most 32", function.span));
        }
        active.remove(name);
        heights.insert(name.into(), height);
        Ok(height)
    }
    let mut heights = HashMap::new();
    let mut heap = None;
    let mut roots = tasks.keys().collect::<Vec<_>>();
    roots.sort();
    for name in roots {
        visit(name, tasks, &mut HashSet::new(), &mut heights, &mut heap)?;
    }
    Ok(heap)
}

#[derive(Clone)]
pub(super) struct Hosted {
    size: Type,
    free: Type,
}
impl Hosted {
    pub(super) fn new(program: &Program, width: PointerWidth, span: Span) -> Result<Self> {
        if program.inner_attrs.iter().any(|a| a.name.name == "no_std") {
            return Err(invalid("box_task requires hosted native allocation", span));
        }
        let mut host = Self {
            size: named(
                if width == PointerWidth::W32 {
                    "u32"
                } else {
                    "u64"
                },
                span,
            ),
            free: Type::Pointer(Box::new(named("u8", span)), span),
        };
        for item in &program.items {
            match item {
                Item::Function(f)
                    if matches!(f.name.name.as_str(), "malloc" | "free" | "assert") =>
                {
                    return Err(invalid(
                        "box_task requires the hosted malloc/free functions and assert",
                        span,
                    ));
                }
                Item::Extern(block) => {
                    for decl in &block.items {
                        if let ForeignItem::Fn { name, params, .. } = decl {
                            match name.name.as_str() {
                                "malloc" if params.len() == 1 => host.size = params[0].ty.clone(),
                                "free" if params.len() == 1 => host.free = params[0].ty.clone(),
                                "malloc" | "free" | "assert" => {
                                    return Err(invalid(
                                        "box_task needs the hosted allocation ABI",
                                        span,
                                    ))
                                }
                                _ => {}
                            }
                        }
                    }
                }
                _ => {}
            }
        }
        Ok(host)
    }
}
impl Builder<'_> {
    pub(super) fn make_box(&mut self, child: &Task, span: Span) -> Result<(String, String)> {
        let host = self
            .inventory
            .heap
            .clone()
            .ok_or_else(|| invalid("a hosted indirect async frame", span))?;
        let size = self.type_name(host.size);
        let free = self.type_name(host.free);
        let wrapper = self.fresh("indirect");
        let constructor = self.fresh("box");
        let destructor = self.fresh("unbox");
        let frame = &child.frame;
        let poll = &child.poll;
        // Transfer the frame out of raw storage only while polling it. A
        // completed child is written back too, so every path has exactly one
        // owner and the normal drop machinery handles nested cancellation.
        self.boxes += &format!(
            "
            struct {wrapper}{{p:*{frame}}}
            fn {constructor}(mut child:own {frame},depth:u32)->own {wrapper}{{unsafe{{
                assert(depth<32);
                child.depth=depth+1;
                let p:*{frame}=malloc(size_of({frame}) as {size}) as *{frame};
                assert(p!=(0 as *{frame}));
                *p=child as {frame};
                return {wrapper}{{p:p}} as own {wrapper};
            }}}}
            @drop fn {destructor}(b:own {wrapper}){{unsafe{{
                let child:own {frame}=(*b.p) as own {frame};
                free(b.p as {free});
            }}}}
            impl {wrapper}{{
                pub fn poll(self:&mut own {wrapper})->{poll}{{unsafe{{
                    let mut child:own {frame}=(*self.p) as own {frame};
                    let answer:{poll}=child.poll();
                    *self.p=child as {frame};
                    return answer;
                }}}}
            }}\n"
        );
        Ok((wrapper, constructor))
    }
}
