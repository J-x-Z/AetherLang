//! Core and Script use one numeric grammar. The caller supplies a slice
//! starting at the first digit and handles the language's integer range.

#[derive(Debug, PartialEq)]
pub(crate) enum Number {
    Integer(u64),
    Float(f64),
}

fn digits(input: &[char], pos: &mut usize, hex: bool) -> Result<(), &'static str> {
    let start = *pos;
    let mut separated = false;
    while let Some(&c) = input.get(*pos) {
        if c.is_ascii_digit() || (hex && c.is_ascii_hexdigit()) {
            separated = false;
        } else if c == '_' {
            if separated || *pos == start {
                return Err("misplaced number separator");
            }
            separated = true;
        } else {
            break;
        }
        *pos += 1;
    }
    if *pos == start || separated {
        return Err("expected digits in number");
    }
    Ok(())
}

fn parse(input: &[char], pos: &mut usize, projection: bool) -> Result<Number, &'static str> {
    let hex = matches!(input, ['0', 'x' | 'X', ..]);
    if hex {
        *pos = 2;
    }
    digits(input, pos, hex)?;
    let mut float = false;
    if !hex && !projection {
        if input.get(*pos) == Some(&'.') && input.get(*pos + 1).is_some_and(char::is_ascii_digit) {
            *pos += 1;
            digits(input, pos, false)?;
            float = true;
        }
        if matches!(input.get(*pos), Some('e' | 'E')) {
            *pos += 1;
            if matches!(input.get(*pos), Some('+' | '-')) {
                *pos += 1;
            }
            digits(input, pos, false)?;
            float = true;
        }
    }
    if input
        .get(*pos)
        .is_some_and(|c| c.is_ascii_alphabetic() || *c == '_')
    {
        return Err("invalid number suffix");
    }
    let text: String = input[..*pos].iter().filter(|&&c| c != '_').collect();
    if hex {
        u64::from_str_radix(&text[2..], 16)
            .map(Number::Integer)
            .map_err(|_| "invalid or out-of-range hexadecimal integer")
    } else if float {
        match text.parse::<f64>() {
            Ok(value) if value.is_finite() => Ok(Number::Float(value)),
            _ => Err("invalid or out-of-range floating-point literal"),
        }
    } else {
        text.parse::<u64>()
            .map(Number::Integer)
            .map_err(|_| "invalid or out-of-range integer literal")
    }
}

pub(crate) fn scan(input: &[char], projection: bool) -> (usize, Result<Number, &'static str>) {
    debug_assert!(input.first().is_some_and(char::is_ascii_digit));
    let mut pos = 0;
    let number = parse(input, &mut pos, projection);
    // Keep invalid suffixes inside one diagnostic. Do not consume the next
    // operator or the dot of a tuple projection or range.
    if number.is_err() {
        while input
            .get(pos)
            .is_some_and(|c| c.is_ascii_alphanumeric() || *c == '_')
        {
            pos += 1;
        }
    }
    (pos, number)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_literals_preserve_token_boundaries() {
        let token = |s: &str, projection| scan(&s.chars().collect::<Vec<_>>(), projection);
        for s in [
            "1_", "1__2", "0x_FF", "0x", "1E-", "1e_2", "3e+1_", "4u8", "1e999",
        ] {
            let (n, value) = token(s, false);
            assert_eq!(n, s.len());
            assert!(value.is_err(), "{s}");
        }
        assert_eq!(token("1_2.5e-0_1+", false), (10, Ok(Number::Float(1.25))));
        assert_eq!(token("0xff_FF,", false), (7, Ok(Number::Integer(65535))));
        assert_eq!(token("0.1", true), (1, Ok(Number::Integer(0))));
        assert_eq!(token("2..8", false), (1, Ok(Number::Integer(2))));
    }
}
