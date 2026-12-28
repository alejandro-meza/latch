"""Draw the logo of rust/src/logo/logo.txt as an SVG, with its diagonal gradient."""

from pathlib import Path

ART = Path(__file__).resolve().parents[2] / "rust/src/logo/logo.txt"
COLORS = ("#ea580c", "#b3497c", "#7c3aed")
CELL_WIDTH, CELL_HEIGHT, STROKE = 12, 24, 3


def strokes(rows):
    """One rectangle for each bar and for each run of underscores."""
    half = CELL_WIDTH // 2
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            if row[x] == "_":
                end = x
                while row[end : end + 1] == "_":
                    end += 1
                # Reach the bars on both sides, so that the corners close.
                left = x * CELL_WIDTH - (half - 2 if x and row[x - 1] == "|" else 0)
                right = end * CELL_WIDTH + (half - 1 if row[end : end + 1] == "|" else 0)
                top = (y + 1) * CELL_HEIGHT - STROKE
                width = right - left
                yield f"M{left} {top}h{width}v{STROKE}h-{width}z"
                x = end
                continue
            if row[x] == "|":
                left = x * CELL_WIDTH + half - 1
                yield f"M{left} {y * CELL_HEIGHT}h{STROKE}v{CELL_HEIGHT}h-{STROKE}z"
            elif row[x] != " ":
                raise SystemExit(f"cannot draw {row[x]!r}")
            x += 1


def main():
    rows = ART.read_text().splitlines()
    columns = max(map(len, rows))
    # The blank last line counts for the gradient, as in the terminal, but takes no room.
    steps = columns - 1 + len(rows) - 1
    rows = [row for row in rows if row.strip()]
    # The vector along which column + row grows evenly from 0 to `steps`.
    slope_x, slope_y = 1 / CELL_WIDTH, 1 / CELL_HEIGHT
    scale = steps / (slope_x**2 + slope_y**2)
    x2, y2 = round(slope_x * scale), round(slope_y * scale)
    # The first column is empty, and so is the first row above its underscores.
    left, top = CELL_WIDTH, CELL_HEIGHT - STROKE - 1
    width, height = columns * CELL_WIDTH - left, len(rows) * CELL_HEIGHT - top
    start, middle, end = COLORS
    print(f"""\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="{left} {top} {width} {height}" \
width="{width}" height="{height}" role="img" aria-label="latch">
<title>latch</title>
<defs><linearGradient id="g" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="{x2}" y2="{y2}">
<stop offset="0" stop-color="{start}"/><stop offset=".5" stop-color="{middle}"/>\
<stop offset="1" stop-color="{end}"/>
</linearGradient></defs>
<path fill="url(#g)" d="{"".join(strokes(rows))}"/>
</svg>""")


if __name__ == "__main__":
    main()
