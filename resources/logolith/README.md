# How latch uses logolith

<p align="center"><img src="../logo.svg" width="456" alt="latch"></p>

The latch logo was made with [logolith](https://github.com/alejandro-meza/logolith), which
exports it as a Rust module. latch compiles that module without changing it.

## 1. The export

[`rust/src/logo/`](../../rust/src/logo) is the output of logolith 0.5.0. From the root of the
repository, this command produces it again:

```bash
uvx logolith@0.5.0 eject latch --format rust --font cyberlarge --mode diagonal \
    --colors "#ea580c,#b3497c,#7c3aed" \
    -o rust/src/logo/mod.rs \
    --resource-out rust/src/logo/logo.txt \
    --readme-out rust/src/logo/README.md
```

`mod.rs` holds the art with its colors already calculated. It has no dependencies.

## 2. In the terminal

A simple program only needs `mod logo;` and a call to `logo::print_logo()`. latch draws a
whole screen, so it reads the data instead: `logo::LINES` has the text and the color of each
part, and `logo::WIDTH` tells where the text beside the logo starts. The `logo` function of
[`rust/src/panel/screens.rs`](../../rust/src/panel/screens.rs) is all the code it takes.

Run `latch` without arguments to see it:

<p align="center"><img src="../panel.png" width="660" alt="The latch panel, with the logo in a gradient from orange to violet"></p>

## 3. In the README

[`svg.py`](svg.py) belongs to latch, not to logolith. It draws the same art as
[`resources/logo.svg`](../logo.svg), with one path and one gradient. It needs Python 3 and
nothing else. From the root of the repository:

```bash
python3 resources/logolith/svg.py > resources/logo.svg
```
