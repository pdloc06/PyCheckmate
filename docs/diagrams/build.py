# ruff: noqa: E501  -- SVG markup lines read better unwrapped
"""Generate the README diagrams as light and dark HTML (export to PNG with diagram-design)."""
from pathlib import Path

HERE = Path(__file__).parent

SKINS = {
    'light': dict(paper='#f5f5f5', ink='#2d3142', muted='#4f5d75', soft='#5a6580', accent='#bf4520',
                  link='#2e5aa8', ink_rgb='45,49,66', accent_rgb='191,69,32', muted_rgb='79,93,117', axis=0.25),
    'dark': dict(paper='#2d3142', ink='#f5f5f5', muted='#bfc0c0', soft='#949eb2', accent='#f08a59',
                 link='#739fdf', ink_rgb='245,245,245', accent_rgb='240,138,89', muted_rgb='191,192,192', axis=0.20),
}
SANS = "'Geist', system-ui, sans-serif"
MONO = "'Geist Mono', ui-monospace, monospace"
SERIF = "'Instrument Serif', serif"


def page(slug: str, title: str, desc: str, width: int, height: int, body: str, c: dict) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <link href="https://fonts.googleapis.com/css2?family=Instrument+Serif:ital@0;1&family=Geist:wght@400;500;600&family=Geist+Mono:wght@400;500;600&display=swap" rel="stylesheet">
  <style>
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ background: {c['paper']}; color: {c['ink']}; font-family: {SANS}; padding: 2rem; }}
    h1 {{ font-family: {SERIF}; font-weight: 400; font-size: 1.75rem; margin-bottom: 1rem; }}
    .diagram-container {{ width: 100%; overflow-x: auto; }}
    svg {{ width: 100%; min-width: {width}px; display: block; }}
  </style>
</head>
<body>
  <h1>{title}</h1>
  <div class="diagram-container">
    <svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" role="img" aria-labelledby="{slug}-title {slug}-desc">
      <title id="{slug}-title">{title}</title>
      <desc id="{slug}-desc">{desc}</desc>
      <defs>
        <marker id="arrow" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="{c['muted']}"/></marker>
        <marker id="arrow-accent" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="{c['accent']}"/></marker>
        <marker id="arrow-link" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="{c['link']}"/></marker>
      </defs>
      <rect width="100%" height="100%" fill="{c['paper']}"/>
{body}
    </svg>
  </div>
</body>
</html>
"""


def node(c: dict, x: int, y: int, w: int, name: str, sub: str, focal: bool = False, external: bool = False) -> str:
    h = 52
    if focal:
        fill, stroke, dash = f"rgba({c['accent_rgb']},0.08)", c['accent'], ''
    else:
        fill, stroke = c['paper'], f"rgba({c['ink_rgb']},0.45)"
        dash = ' stroke-dasharray="4,3"' if external else ''
    cx = x + w // 2
    return f"""      <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{c['paper']}"/>
      <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="1"{dash}/>
      <text x="{cx}" y="{y + 22}" fill="{c['ink']}" font-size="12" font-weight="600" font-family="{SANS}" text-anchor="middle">{name}</text>
      <text x="{cx}" y="{y + 38}" fill="{c['soft']}" font-size="9" font-family="{MONO}" text-anchor="middle">{sub}</text>
"""


def zone(c: dict, x: int, y: int, w: int, h: int, label: str) -> str:
    lw = len(label) * 6 + 16
    return f"""      <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="rgba({c['ink_rgb']},0.02)" stroke="rgba({c['ink_rgb']},0.10)" stroke-width="0.8"/>
      <rect x="{x + 16}" y="{y + 4}" width="{lw}" height="12" rx="2" fill="{c['paper']}"/>
      <text x="{x + 16 + lw // 2}" y="{y + 13}" fill="{c['soft']}" font-size="8" font-family="{MONO}" text-anchor="middle" letter-spacing="0.14em">{label}</text>
"""


def label(c: dict, x: int, y: int, text: str, color: str, anchor: str = 'start') -> str:
    w = len(text) * 6 + 8
    rx = x - 4 if anchor == 'start' else x - w + 4
    return f"""      <rect x="{rx}" y="{y - 9}" width="{w}" height="12" fill="{c['paper']}"/>
      <text x="{x}" y="{y}" fill="{color}" font-size="8" font-family="{MONO}" text-anchor="{anchor}" letter-spacing="0.08em">{text}</text>
"""


def legend(c: dict, y: int, items: list[tuple[str, str]]) -> str:
    out = f"""      <line x1="40" y1="{y}" x2="816" y2="{y}" stroke="rgba({c['ink_rgb']},0.10)" stroke-width="0.8"/>
      <text x="40" y="{y + 16}" fill="{c['muted']}" font-size="8" font-family="{MONO}" letter-spacing="0.18em">LEGEND</text>
"""
    x = 40
    for key, text in items:
        out += key.format(x=x, y=y + 26, ym=y + 31) + '\n'
        out += f"""      <text x="{x + 28}" y="{y + 35}" fill="{c['muted']}" font-size="9" font-family="{SANS}">{text}</text>\n"""
        x += 28 + len(text) * 5 + 40
    return out


def architecture(c: dict) -> str:
    m, a, lk = c['muted'], c['accent'], c['link']
    b = ''
    b += zone(c, 40, 40, 584, 108, 'CPYTHON PROCESS · PYGAME')
    b += zone(c, 40, 172, 776, 224, 'ENGINE PROCESS · PURE STDLIB, RUNS ON PYPY')
    # arrows first
    b += f'      <line x1="256" y1="98" x2="216" y2="98" stroke="{m}" stroke-width="1.2" marker-end="url(#arrow)"/>\n'
    b += f'      <line x1="408" y1="98" x2="448" y2="98" stroke="{m}" stroke-width="1.2" marker-end="url(#arrow)"/>\n'
    b += f'      <line x1="580" y1="124" x2="580" y2="204" stroke="{lk}" stroke-width="1.2" marker-end="url(#arrow-link)"/>\n'
    b += f'      <line x1="700" y1="124" x2="700" y2="204" stroke="{lk}" stroke-width="1.2" marker-end="url(#arrow-link)"/>\n'
    b += f'      <path d="M 532,230 H 148 Q 140,230 140,238 V 320" fill="none" stroke="{a}" stroke-width="1.2" marker-end="url(#arrow-accent)"/>\n'
    for x1, x2 in ((216, 256), (408, 448), (600, 640)):
        b += f'      <line x1="{x1}" y1="346" x2="{x2}" y2="346" stroke="{m}" stroke-width="1.2" marker-end="url(#arrow)"/>\n'
    b += label(c, 572, 162, 'UCI', lk, 'end')
    b += label(c, 708, 162, 'UCI', lk)
    # nodes
    b += node(c, 64, 72, 152, 'gui/', 'board · menus · review')
    b += node(c, 256, 72, 152, 'main.py', 'event loops')
    b += node(c, 448, 72, 152, 'uci_client.py', 'spawns the engine')
    b += node(c, 648, 72, 152, 'lichess-bot', 'external bridge', external=True)
    b += node(c, 532, 204, 200, 'uci.py', 'one entry · book, then search', focal=True)
    b += node(c, 64, 320, 152, 'search.py', 'alpha-beta · TT')
    b += node(c, 256, 320, 152, 'eval.py', 'score a position')
    b += node(c, 448, 320, 152, 'movegen.py', 'legal moves')
    b += node(c, 640, 320, 152, 'board.py', 'state · make/unmake')
    b += legend(c, 416, [
        (f'      <path d="M {{x}},{{ym}} h 20" stroke="{m}" stroke-width="1.2"/>', 'imports / calls'),
        (f'      <path d="M {{x}},{{ym}} h 20" stroke="{lk}" stroke-width="1.2"/>', 'text over a pipe (process boundary)'),
        (f'      <rect x="{{x}}" y="{{y}}" width="20" height="10" rx="2" fill="rgba({c["accent_rgb"]},0.08)" stroke="{a}" stroke-width="1"/>', 'the single entry point'),
        (f'      <rect x="{{x}}" y="{{y}}" width="20" height="10" rx="2" fill="none" stroke="rgba({c["ink_rgb"]},0.45)" stroke-dasharray="4,3"/>', 'not in this repo'),
    ])
    return b


def bars(c: dict) -> str:
    m, a = c['muted'], c['accent']
    x0, span, top = 264, 552, 40
    px = span / 3000

    def xv(v: float) -> int:
        return round(x0 + v * px)

    b = ''
    for t in range(0, 3001, 500):
        x = xv(t)
        stroke = f"rgba({c['ink_rgb']},{c['axis'] if t == 0 else 0.08})"
        b += f'      <line x1="{x}" y1="{top}" x2="{x}" y2="268" stroke="{stroke}" stroke-width="{1 if t == 0 else 0.8}"/>\n'
        b += f'      <text x="{x}" y="284" fill="{m}" font-size="9" font-family="{MONO}" text-anchor="middle">{t}</text>\n'
    b += f'      <text x="{x0 + span // 2}" y="300" fill="{m}" font-size="8" font-family="{MONO}" text-anchor="middle" letter-spacing="0.14em">ELO</text>\n'
    rows = [
        (3000, 'What Lichess assumed', 'provisional rating, frozen by casual games', False),
        (2928, 'Opponents it was paired with', 'average of the 43 games', False),
        (2133, 'What the engine really was', 'calibrated against Stockfish', True),
    ]
    for i, (v, name, sub, focal) in enumerate(rows):
        y = 56 + i * 72
        fill = f"rgba({c['accent_rgb']},0.12)" if focal else f"rgba({c['muted_rgb']},0.15)"
        stroke = a if focal else m
        b += f'      <rect x="{x0}" y="{y}" width="{xv(v) - x0}" height="40" fill="{c["paper"]}"/>\n'
        b += f'      <rect x="{x0}" y="{y}" width="{xv(v) - x0}" height="40" fill="{fill}" stroke="{stroke}" stroke-width="1"/>\n'
        b += f'      <text x="{xv(v) - 8}" y="{y + 24}" fill="{stroke}" font-size="11" font-weight="600" font-family="{MONO}" text-anchor="end">{v}</text>\n'
        b += f'      <text x="{x0 - 12}" y="{y + 18}" fill="{c["ink"]}" font-size="11" font-weight="600" font-family="{SANS}" text-anchor="end">{name}</text>\n'
        b += f'      <text x="{x0 - 12}" y="{y + 32}" fill="{c["soft"]}" font-size="9" font-family="{MONO}" text-anchor="end">{sub}</text>\n'
    # the gap, drawn on the engine's row
    gy = 56 + 2 * 72 + 20
    b += f'      <line x1="{xv(2133) + 4}" y1="{gy}" x2="{xv(2928)}" y2="{gy}" stroke="{a}" stroke-width="1" stroke-dasharray="4,3"/>\n'
    b += f'      <line x1="{xv(2928)}" y1="{gy - 8}" x2="{xv(2928)}" y2="{gy + 8}" stroke="{a}" stroke-width="1"/>\n'
    b += label(c, (xv(2133) + xv(2928)) // 2 - 30, gy - 8, '795 GAP', a)
    b += f"""      <text x="40" y="336" fill="{c['ink']}" font-size="16" font-style="italic" font-family="{SERIF}">Elo predicts about 42.6 losses in 43 games across a 795-point gap. It lost 42: the result measured the matchmaking, not the engine.</text>
"""
    return b


def main() -> None:
    for skin, c in SKINS.items():
        suffix = '' if skin == 'light' else '-dark'
        slug = f'architecture{suffix}'
        (HERE / f'{slug}.html').write_text(page(
            slug, 'PyCheckmate architecture',
            'Two hosts, the pygame GUI and lichess-bot, speak UCI to one engine process, '
            'whose modules import in one direction: search, eval, movegen, board.',
            856, 460, architecture(c), c))
        slug = f'measurement-trap{suffix}'
        (HERE / f'{slug}.html').write_text(page(
            slug, 'Why losing 42 of 43 games told me nothing',
            'Casual games left the bot at a provisional 3000, so it met 2928-rated opponents '
            'while really being about 2133.',
            856, 356, bars(c), c))


if __name__ == '__main__':
    main()
