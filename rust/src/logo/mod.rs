// Generated with logolith: https://github.com/alejandro-meza/logolith
// Version 0.5.0. To install it: pipx install logolith==0.5.0
// To generate this file again, run in Bash from the project root:
//   logolith eject latch --format rust --font cyberlarge --mode diagonal \
//       --colors '#ea580c,#b3497c,#7c3aed' -o rust/src/logo/mod.rs \
//       --resource-out rust/src/logo/logo.txt --readme-out rust/src/logo/README.md
//! Logo in "diagonal" mode with stops #ea580c, #b3497c, #7c3aed, with its colors already resolved.

#![allow(dead_code)]

use std::io::{IsTerminal, Write};

/// Consecutive characters that share a color.
pub struct Span {
    pub text: &'static str,
    /// 24-bit color.
    pub rgb: (u8, u8, u8),
    /// Closest color of the 256-color palette.
    pub ansi256: u8,
}

/// Terminal columns that the art takes up.
pub const WIDTH: usize = 39;

/// The colored art, one slice of spans per line. Draw it bold.
#[rustfmt::skip]
pub const LINES: &[&[Span]] = &[
    &[
        Span { text: " ", rgb: (234, 88, 12), ansi256: 166 },
        Span { text: " ", rgb: (231, 87, 17), ansi256: 166 },
        Span { text: " ", rgb: (229, 87, 23), ansi256: 166 },
        Span { text: " ", rgb: (226, 86, 28), ansi256: 166 },
        Span { text: " ", rgb: (223, 85, 34), ansi256: 166 },
        Span { text: " ", rgb: (221, 84, 39), ansi256: 166 },
        Span { text: " ", rgb: (218, 84, 45), ansi256: 166 },
        Span { text: " ", rgb: (215, 83, 50), ansi256: 167 },
        Span { text: "_", rgb: (213, 82, 56), ansi256: 167 },
        Span { text: "_", rgb: (210, 81, 61), ansi256: 167 },
        Span { text: "_", rgb: (207, 81, 67), ansi256: 167 },
        Span { text: "_", rgb: (204, 80, 72), ansi256: 167 },
        Span { text: "_", rgb: (202, 79, 78), ansi256: 167 },
        Span { text: "_", rgb: (199, 78, 83), ansi256: 167 },
        Span { text: "_", rgb: (196, 78, 88), ansi256: 167 },
        Span { text: " ", rgb: (194, 77, 94), ansi256: 131 },
        Span { text: "_", rgb: (191, 76, 99), ansi256: 131 },
        Span { text: "_", rgb: (188, 76, 105), ansi256: 131 },
        Span { text: "_", rgb: (186, 75, 110), ansi256: 131 },
        Span { text: "_", rgb: (183, 74, 116), ansi256: 132 },
        Span { text: "_", rgb: (180, 73, 121), ansi256: 132 },
        Span { text: "_", rgb: (178, 73, 127), ansi256: 132 },
        Span { text: "_", rgb: (175, 72, 132), ansi256: 132 },
        Span { text: " ", rgb: (172, 71, 138), ansi256: 132 },
        Span { text: "_", rgb: (170, 70, 143), ansi256: 132 },
        Span { text: "_", rgb: (167, 70, 149), ansi256: 132 },
        Span { text: "_", rgb: (164, 69, 154), ansi256: 132 },
        Span { text: "_", rgb: (162, 68, 160), ansi256: 133 },
        Span { text: "_", rgb: (159, 68, 165), ansi256: 133 },
        Span { text: "_", rgb: (156, 67, 171), ansi256: 133 },
        Span { text: "_", rgb: (154, 66, 176), ansi256: 97 },
        Span { text: " ", rgb: (151, 65, 182), ansi256: 97 },
        Span { text: "_", rgb: (148, 65, 187), ansi256: 97 },
        Span { text: " ", rgb: (145, 64, 193), ansi256: 97 },
        Span { text: " ", rgb: (143, 63, 198), ansi256: 98 },
        Span { text: " ", rgb: (140, 62, 204), ansi256: 98 },
        Span { text: " ", rgb: (137, 62, 209), ansi256: 98 },
        Span { text: " ", rgb: (135, 61, 215), ansi256: 98 },
        Span { text: "_", rgb: (132, 60, 220), ansi256: 98 },
    ],
    &[
        Span { text: " ", rgb: (231, 87, 17), ansi256: 166 },
        Span { text: "|", rgb: (229, 87, 23), ansi256: 166 },
        Span { text: " ", rgb: (226, 86, 28), ansi256: 166 },
        Span { text: " ", rgb: (223, 85, 34), ansi256: 166 },
        Span { text: " ", rgb: (221, 84, 39), ansi256: 166 },
        Span { text: " ", rgb: (218, 84, 45), ansi256: 166 },
        Span { text: " ", rgb: (215, 83, 50), ansi256: 167 },
        Span { text: " ", rgb: (213, 82, 56), ansi256: 167 },
        Span { text: "|", rgb: (210, 81, 61), ansi256: 167 },
        Span { text: "_", rgb: (207, 81, 67), ansi256: 167 },
        Span { text: "_", rgb: (204, 80, 72), ansi256: 167 },
        Span { text: "_", rgb: (202, 79, 78), ansi256: 167 },
        Span { text: "_", rgb: (199, 78, 83), ansi256: 167 },
        Span { text: "_", rgb: (196, 78, 88), ansi256: 167 },
        Span { text: "|", rgb: (194, 77, 94), ansi256: 131 },
        Span { text: " ", rgb: (191, 76, 99), ansi256: 131 },
        Span { text: " ", rgb: (188, 76, 105), ansi256: 131 },
        Span { text: " ", rgb: (186, 75, 110), ansi256: 131 },
        Span { text: " ", rgb: (183, 74, 116), ansi256: 132 },
        Span { text: "|", rgb: (180, 73, 121), ansi256: 132 },
        Span { text: " ", rgb: (178, 73, 127), ansi256: 132 },
        Span { text: " ", rgb: (175, 72, 132), ansi256: 132 },
        Span { text: " ", rgb: (172, 71, 138), ansi256: 132 },
        Span { text: " ", rgb: (170, 70, 143), ansi256: 132 },
        Span { text: "|", rgb: (167, 70, 149), ansi256: 132 },
        Span { text: " ", rgb: (164, 69, 154), ansi256: 132 },
        Span { text: " ", rgb: (162, 68, 160), ansi256: 133 },
        Span { text: " ", rgb: (159, 68, 165), ansi256: 133 },
        Span { text: " ", rgb: (156, 67, 171), ansi256: 133 },
        Span { text: " ", rgb: (154, 66, 176), ansi256: 97 },
        Span { text: " ", rgb: (151, 65, 182), ansi256: 97 },
        Span { text: " ", rgb: (148, 65, 187), ansi256: 97 },
        Span { text: "|", rgb: (145, 64, 193), ansi256: 97 },
        Span { text: "_", rgb: (143, 63, 198), ansi256: 98 },
        Span { text: "_", rgb: (140, 62, 204), ansi256: 98 },
        Span { text: "_", rgb: (137, 62, 209), ansi256: 98 },
        Span { text: "_", rgb: (135, 61, 215), ansi256: 98 },
        Span { text: "_", rgb: (132, 60, 220), ansi256: 98 },
        Span { text: "|", rgb: (129, 59, 226), ansi256: 98 },
    ],
    &[
        Span { text: " ", rgb: (229, 87, 23), ansi256: 166 },
        Span { text: "|", rgb: (226, 86, 28), ansi256: 166 },
        Span { text: "_", rgb: (223, 85, 34), ansi256: 166 },
        Span { text: "_", rgb: (221, 84, 39), ansi256: 166 },
        Span { text: "_", rgb: (218, 84, 45), ansi256: 166 },
        Span { text: "_", rgb: (215, 83, 50), ansi256: 167 },
        Span { text: "_", rgb: (213, 82, 56), ansi256: 167 },
        Span { text: " ", rgb: (210, 81, 61), ansi256: 167 },
        Span { text: "|", rgb: (207, 81, 67), ansi256: 167 },
        Span { text: " ", rgb: (204, 80, 72), ansi256: 167 },
        Span { text: " ", rgb: (202, 79, 78), ansi256: 167 },
        Span { text: " ", rgb: (199, 78, 83), ansi256: 167 },
        Span { text: " ", rgb: (196, 78, 88), ansi256: 167 },
        Span { text: " ", rgb: (194, 77, 94), ansi256: 131 },
        Span { text: "|", rgb: (191, 76, 99), ansi256: 131 },
        Span { text: " ", rgb: (188, 76, 105), ansi256: 131 },
        Span { text: " ", rgb: (186, 75, 110), ansi256: 131 },
        Span { text: " ", rgb: (183, 74, 116), ansi256: 132 },
        Span { text: " ", rgb: (180, 73, 121), ansi256: 132 },
        Span { text: "|", rgb: (178, 73, 127), ansi256: 132 },
        Span { text: " ", rgb: (175, 72, 132), ansi256: 132 },
        Span { text: " ", rgb: (172, 71, 138), ansi256: 132 },
        Span { text: " ", rgb: (170, 70, 143), ansi256: 132 },
        Span { text: " ", rgb: (167, 70, 149), ansi256: 132 },
        Span { text: "|", rgb: (164, 69, 154), ansi256: 132 },
        Span { text: "_", rgb: (162, 68, 160), ansi256: 133 },
        Span { text: "_", rgb: (159, 68, 165), ansi256: 133 },
        Span { text: "_", rgb: (156, 67, 171), ansi256: 133 },
        Span { text: "_", rgb: (154, 66, 176), ansi256: 97 },
        Span { text: "_", rgb: (151, 65, 182), ansi256: 97 },
        Span { text: " ", rgb: (148, 65, 187), ansi256: 97 },
        Span { text: " ", rgb: (145, 64, 193), ansi256: 97 },
        Span { text: "|", rgb: (143, 63, 198), ansi256: 98 },
        Span { text: " ", rgb: (140, 62, 204), ansi256: 98 },
        Span { text: " ", rgb: (137, 62, 209), ansi256: 98 },
        Span { text: " ", rgb: (135, 61, 215), ansi256: 98 },
        Span { text: " ", rgb: (132, 60, 220), ansi256: 98 },
        Span { text: " ", rgb: (129, 59, 226), ansi256: 98 },
        Span { text: "|", rgb: (127, 59, 231), ansi256: 98 },
    ],
    &[
        Span { text: " ", rgb: (226, 86, 28), ansi256: 166 },
        Span { text: " ", rgb: (223, 85, 34), ansi256: 166 },
        Span { text: " ", rgb: (221, 84, 39), ansi256: 166 },
        Span { text: " ", rgb: (218, 84, 45), ansi256: 166 },
        Span { text: " ", rgb: (215, 83, 50), ansi256: 167 },
        Span { text: " ", rgb: (213, 82, 56), ansi256: 167 },
        Span { text: " ", rgb: (210, 81, 61), ansi256: 167 },
        Span { text: " ", rgb: (207, 81, 67), ansi256: 167 },
        Span { text: " ", rgb: (204, 80, 72), ansi256: 167 },
        Span { text: " ", rgb: (202, 79, 78), ansi256: 167 },
        Span { text: " ", rgb: (199, 78, 83), ansi256: 167 },
        Span { text: " ", rgb: (196, 78, 88), ansi256: 167 },
        Span { text: " ", rgb: (194, 77, 94), ansi256: 131 },
        Span { text: " ", rgb: (191, 76, 99), ansi256: 131 },
        Span { text: " ", rgb: (188, 76, 105), ansi256: 131 },
        Span { text: " ", rgb: (186, 75, 110), ansi256: 131 },
        Span { text: " ", rgb: (183, 74, 116), ansi256: 132 },
        Span { text: " ", rgb: (180, 73, 121), ansi256: 132 },
        Span { text: " ", rgb: (178, 73, 127), ansi256: 132 },
        Span { text: " ", rgb: (175, 72, 132), ansi256: 132 },
        Span { text: " ", rgb: (172, 71, 138), ansi256: 132 },
        Span { text: " ", rgb: (170, 70, 143), ansi256: 132 },
        Span { text: " ", rgb: (167, 70, 149), ansi256: 132 },
        Span { text: " ", rgb: (164, 69, 154), ansi256: 132 },
        Span { text: " ", rgb: (162, 68, 160), ansi256: 133 },
        Span { text: " ", rgb: (159, 68, 165), ansi256: 133 },
        Span { text: " ", rgb: (156, 67, 171), ansi256: 133 },
        Span { text: " ", rgb: (154, 66, 176), ansi256: 97 },
        Span { text: " ", rgb: (151, 65, 182), ansi256: 97 },
        Span { text: " ", rgb: (148, 65, 187), ansi256: 97 },
        Span { text: " ", rgb: (145, 64, 193), ansi256: 97 },
        Span { text: " ", rgb: (143, 63, 198), ansi256: 98 },
        Span { text: " ", rgb: (140, 62, 204), ansi256: 98 },
        Span { text: " ", rgb: (137, 62, 209), ansi256: 98 },
        Span { text: " ", rgb: (135, 61, 215), ansi256: 98 },
        Span { text: " ", rgb: (132, 60, 220), ansi256: 98 },
        Span { text: " ", rgb: (129, 59, 226), ansi256: 98 },
        Span { text: " ", rgb: (127, 59, 231), ansi256: 98 },
        Span { text: " ", rgb: (124, 58, 237), ansi256: 99 },
    ],
];

/// Print the logo in bold, or nothing when standard output is not a color terminal.
///
/// Uses 24-bit color when `COLORTERM` is `truecolor` or `24bit` or `WT_SESSION` is
/// not empty, and the 256-color palette otherwise. Ignores write errors so a closed
/// terminal never stops the program.
pub fn print_logo() {
    let var = |name: &str| std::env::var_os(name).unwrap_or_default();
    let mut out = std::io::stdout().lock();
    let term = var("TERM");
    if !out.is_terminal()
        || !var("NO_COLOR").is_empty()
        || term == "dumb"
        || (term.is_empty() && var("WT_SESSION").is_empty() && var("TERM_PROGRAM").is_empty())
    {
        return;
    }
    let colorterm = var("COLORTERM");
    let truecolor =
        colorterm == "truecolor" || colorterm == "24bit" || !var("WT_SESSION").is_empty();
    let mut logo = String::new();
    for line in LINES {
        for span in *line {
            let (r, g, b) = span.rgb;
            if truecolor {
                logo.push_str(&format!("\x1b[1;38;2;{r};{g};{b}m{}", span.text));
            } else {
                logo.push_str(&format!("\x1b[1;38;5;{}m{}", span.ansi256, span.text));
            }
        }
        logo.push_str("\x1b[0m\n");
    }
    let _ = out.write_all(logo.as_bytes());
}
