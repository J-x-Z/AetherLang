//! Source-order operand numbering is checked before code generation. Both
//! targets put outputs first, and only LLVM numbers tied inputs explicitly.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OperandKind {
    Input,
    Output,
    InOut,
    Clobber,
}

pub fn render(
    template: &str,
    operands: impl Iterator<Item = OperandKind> + Clone,
    c_syntax: bool,
) -> Result<String, String> {
    use OperandKind::*;
    let mut input = operands
        .clone()
        .filter(|kind| matches!(kind, Output | InOut))
        .count();
    let mut output = 0;
    let mut mapping = Vec::new();
    for operand in operands {
        match operand {
            Output | InOut => {
                mapping.push(output);
                output += 1;
                if !c_syntax && operand == InOut {
                    input += 1;
                }
            }
            Input => {
                mapping.push(input);
                input += 1;
            }
            Clobber => {}
        }
    }

    let mut chars = template.chars().peekable();
    let mut result = String::with_capacity(template.len());
    while let Some(ch) = chars.next() {
        match ch {
            '$' if chars.peek() == Some(&'$') => {
                chars.next();
                result.push_str(if c_syntax { "$" } else { "$$" });
            }
            '$' => {
                let mut index = None;
                while let Some(digit) = chars.peek().and_then(|ch| ch.to_digit(10)) {
                    chars.next();
                    let n = index
                        .unwrap_or(0usize)
                        .checked_mul(10)
                        .and_then(|x| x.checked_add(digit as usize))
                        .ok_or("invalid asm operand index")?;
                    index = Some(n);
                }
                let n = index.ok_or("asm literal '$' must be escaped as '$$'")?;
                let mapped = mapping
                    .get(n)
                    .ok_or_else(|| format!("asm operand ${n} does not exist"))?;
                result.push(if c_syntax { '%' } else { '$' });
                result.push_str(&mapped.to_string());
            }
            '%' if c_syntax => result.push_str("%%"),
            '\0' => return Err("NUL byte in assembly template".into()),
            _ => result.push(ch),
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::{render, OperandKind::*};

    #[test]
    fn maps_output_and_tied_input_positions() {
        let args = [Input, InOut, Clobber, Output, InOut, Input];
        let text = "$0 $1 $2 $3 $4 $$5 %";
        assert_eq!(
            render(text, args.into_iter(), true).unwrap(),
            "%3 %0 %1 %2 %4 $5 %%"
        );
        assert_eq!(
            render(text, args.into_iter(), false).unwrap(),
            "$3 $0 $1 $2 $6 $$5 %"
        );
        for bad in ["$", "$5", "$#2", "$999999999999999999999999", "\0"] {
            assert!(render(bad, args.into_iter(), false).is_err());
        }
    }
}
