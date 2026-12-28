//! Decode the escapes accepted by `send`, keeping partial escapes and Unicode text.
pub fn decode(input: &str) -> String {
    let mut chars = input.chars();
    let mut out = String::with_capacity(input.len());
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        let mut look = chars.clone();
        let decoded = match look.next() {
            Some('r') => Some('\r'),
            Some('n') => Some('\n'),
            Some('t') => Some('\t'),
            Some('b') => Some('\x08'),
            Some('e') => Some('\x1b'),
            Some('\\') => Some('\\'),
            Some('x') => {
                let mut hex = || look.next()?.to_digit(16);
                hex()
                    .zip(hex())
                    .and_then(|(a, b)| char::from_u32(a * 16 + b))
            }
            _ => None,
        };
        if let Some(key) = decoded {
            out.push(key);
            chars = look;
        } else {
            out.push('\\');
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::decode;

    #[test]
    fn controls_and_unicode() {
        assert_eq!(
            decode(r"ñ\t界\r\n\b\e\x1B[B\x03\xff"),
            "ñ\t界\r\n\x08\x1b\x1b[B\x03ÿ"
        );
    }

    #[test]
    fn literal_and_incomplete_sequences() {
        for text in [r"C:\dir", r"\x4", r"\xzz", r"\d+\s*", "fin\\", r"\xéé"] {
            assert_eq!(decode(text), text);
        }
        assert_eq!(decode(r"\\r"), "\\r");
        assert_eq!(decode(r"\x4\t"), "\\x4\t");
    }
}
