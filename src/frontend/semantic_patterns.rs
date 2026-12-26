//! A row describes all payload columns of one arm. Expand a constructor only
//! when a previous arm constrains it. Keeping the row tail intact is essential
//! for correlations such as (true, _) and (_, true) missing (false, false).
use super::*;

type Row<'a> = Vec<Option<&'a Pattern>>;

fn diagnostic(message: &str, span: Span) -> Error {
    Error::Semantic {
        code: "E2104",
        message: message.into(),
        span,
    }
}

struct Budget {
    remaining: usize,
    span: Span,
}
impl Budget {
    fn charge(&mut self, count: usize, depth: usize) -> Result<()> {
        if count > self.remaining || depth > 256 {
            return Err(diagnostic(
                "pattern coverage complexity exceeds limit",
                self.span,
            ));
        }
        self.remaining -= count;
        Ok(())
    }
}

fn wild(p: Option<&Pattern>) -> bool {
    p.is_none_or(enums::irrefutable)
}

fn matches_constructor(head: Option<&Pattern>, name: Option<&str>) -> bool {
    match head {
        Some(Pattern::Variant { variant, .. }) => name == Some(&variant.name),
        Some(Pattern::Tuple { .. }) => name.is_none(),
        _ => wild(head),
    }
}

fn expand<'a>(row: &[Option<&'a Pattern>], arity: usize) -> Row<'a> {
    let mut result = Vec::with_capacity(arity + row.len() - 1);
    match row[0] {
        Some(
            Pattern::Variant { fields, .. }
            | Pattern::Tuple {
                elements: fields, ..
            },
        ) => result.extend(fields.iter().map(Some)),
        _ => result.resize(arity, None),
    }
    result.extend_from_slice(&row[1..]);
    result
}

// Normalize both forms of range to closed intervals after type and emptiness
// checks. The widest integer supported by either compiler is u64.
fn bounds(head: Option<&Pattern>, domain: (i128, i128)) -> (i128, i128) {
    match head {
        Some(Pattern::Literal(Literal::Int(n, _))) => (*n, *n),
        Some(Pattern::Literal(Literal::Bool(n, _))) => (*n as i128, *n as i128),
        Some(Pattern::Range {
            start: Literal::Int(lo, _),
            end: Literal::Int(hi, _),
            inclusive,
            ..
        }) => (*lo, hi - i128::from(!inclusive)),
        _ => domain,
    }
}

impl SemanticAnalyzer {
    pub(super) fn check_coverage(
        &self,
        ty: &ResolvedType,
        arms: &[MatchArm],
        span: Span,
    ) -> Result<()> {
        let mut budget = Budget {
            remaining: 1_000_000,
            span,
        };
        let mut rows = Vec::new();
        for arm in arms {
            let query = vec![Some(&arm.pattern)];
            if !self.useful(&rows, &query, &[ty], &mut budget, 0)? {
                let reason = if rows.last().is_some_and(|row| wild(row[0])) {
                    "unreachable match arm after wildcard or binding"
                } else if matches!(arm.pattern, Pattern::Variant { .. }) {
                    "unreachable match arm with duplicate enum pattern coverage"
                } else {
                    "unreachable match arm"
                };
                return Err(diagnostic(reason, arm.span));
            }
            // A guard may fail, even on a structurally irrefutable pattern.
            if arm.guard.is_none() {
                rows.push(query);
            }
        }
        if self.useful(&rows, &[None], &[ty], &mut budget, 0)? {
            return Err(diagnostic(
                "non-exhaustive match: add an unguarded wildcard or binding arm",
                span,
            ));
        }
        Ok(())
    }

    /// Does any value in query remain after removing all prior unguarded rows?
    fn useful(
        &self,
        rows: &[Row<'_>],
        query: &[Option<&Pattern>],
        types: &[&ResolvedType],
        budget: &mut Budget,
        depth: usize,
    ) -> Result<bool> {
        budget.charge(1, depth)?;
        if rows.is_empty() {
            return Ok(true);
        }
        if types.is_empty() {
            return Ok(false);
        }

        let width = types.len();
        let mut skip = true;
        let mut covered = false;
        for row in rows {
            budget.charge(width, depth)?;
            covered |= row.iter().copied().all(wild);
            skip &= wild(row[0]);
        }
        if covered {
            return Ok(false);
        }
        if skip {
            // No prior test depends on this column. Avoid exploding every
            // nested constructor when only a late field carries a constraint.
            let tails: Vec<_> = rows.iter().map(|row| row[1..].to_vec()).collect();
            return self.useful(&tails, &query[1..], &types[1..], budget, depth + 1);
        }
        let mut constructor = |name: Option<&str>, fields: &[ResolvedType]| -> Result<bool> {
            budget.charge(1, depth)?;
            if !matches_constructor(query[0], name) {
                return Ok(false);
            }
            let size = fields.len() + width - 1;
            budget.charge(size, depth)?;
            let mut selected = Vec::new();
            for row in rows {
                budget.charge(1, depth)?;
                if matches_constructor(row[0], name) {
                    budget.charge(size, depth)?;
                    selected.push(expand(row, fields.len()));
                }
            }
            let mut remaining: Vec<_> = fields.iter().collect();
            remaining.extend_from_slice(&types[1..]);
            self.useful(
                &selected,
                &expand(query, fields.len()),
                &remaining,
                budget,
                depth + 1,
            )
        };
        let domain = match types[0] {
            ResolvedType::Enum { name } => {
                if let Some(variants) = self.facts.enum_variants.get(name) {
                    for (variant, fields) in variants {
                        if constructor(Some(variant), fields)? {
                            return Ok(true);
                        }
                    }
                    return Ok(false);
                }
                return Ok(true);
            }
            ResolvedType::Tuple(types) => return constructor(None, types),
            ResolvedType::Primitive(PrimitiveType::Bool) => (0, 1),
            ResolvedType::Primitive(p) if p.is_integer() => {
                let width = p.size_of() * 8;
                let size = 1_i128 << width;
                let first = if p.is_signed() { -size / 2 } else { 0 };
                (first, first + size - 1)
            }
            // Other types have no legal scalar tests and were handled by skip.
            _ => return Ok(true),
        };

        // Between adjacent endpoints the selected tails are identical. Walk
        // only those cells, never each member of a wide integer interval.
        let (mut lo, hi) = bounds(query[0], domain);
        loop {
            let mut end = hi;
            let mut selected = Vec::new();
            for row in rows {
                budget.charge(width, depth)?;
                let (a, b) = bounds(row[0], domain);
                if a > lo {
                    end = end.min(a - 1);
                } else if lo <= b {
                    end = end.min(b);
                    selected.push(row[1..].to_vec());
                }
            }
            if self.useful(&selected, &query[1..], &types[1..], budget, depth + 1)? {
                return Ok(true);
            }
            if end == hi {
                return Ok(false);
            }
            lo = end + 1;
        }
    }
}
