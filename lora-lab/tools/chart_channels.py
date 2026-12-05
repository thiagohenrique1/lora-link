"""Draws signal quality per channel from a "channels" experiment result.

Usage: chart_channels.py <channels.json> <out.html>
"""
import json
import sys

W, H = 712, 340
LEFT, RIGHT, TOP, BOTTOM = 44, 14, 16, 40
F_MIN, F_MAX = 915.0, 928.0
SNR_MIN, SNR_MAX = -20.0, 0.0
SF10_LIMIT = -15.0
SERIES = (
    ("thiago->gustavo", "Thiago → Gustavo", "--chart-1", "circle"),
    ("gustavo->thiago", "Gustavo → Thiago", "--chart-2", "square"),
)

STYLE = """
.wrap{position:relative;font-family:var(--font-sans, sans-serif);color:var(--foreground, #111)}
.title{font-size:14px;font-weight:600;margin:0 0 2px}
.sub{font-size:12px;color:var(--muted-foreground, #666);margin:0 0 8px}
.legend{display:flex;gap:18px;font-size:12px;margin:0 0 4px;flex-wrap:wrap}
.legend span{display:inline-flex;align-items:center;gap:6px}
.sw{width:10px;height:10px;display:inline-block}
svg{width:100%;height:340px;display:block}
.grid{stroke:var(--border, #ddd);stroke-width:1}
.limit{stroke:var(--muted-foreground, #666);stroke-width:1;stroke-dasharray:4 4}
.tick{font-size:11px;fill:var(--muted-foreground, #666)}
#tip{position:absolute;pointer-events:none;display:none;background:var(--popover, #fff);
  color:var(--popover-foreground, #111);border:1px solid var(--border, #ddd);
  border-radius:var(--radius, 6px);padding:6px 9px;font-size:12px;line-height:1.4;white-space:nowrap}
#tip b{display:block;font-weight:600}
"""

SCRIPT = """
const tip = document.getElementById('tip'), wrap = document.querySelector('.wrap');
document.querySelectorAll('.hit').forEach(h => {
  h.addEventListener('mousemove', e => {
    const [head, body] = h.dataset.tip.split('|');
    tip.innerHTML = '<b>' + head + '</b>' + body;
    tip.style.display = 'block';
    const r = wrap.getBoundingClientRect();
    let x = e.clientX - r.left + 12, y = e.clientY - r.top - 44;
    if (x + tip.offsetWidth > r.width) x = e.clientX - r.left - tip.offsetWidth - 12;
    if (y < 0) y = e.clientY - r.top + 16;
    tip.style.left = x + 'px';
    tip.style.top = y + 'px';
  });
  h.addEventListener('mouseleave', () => tip.style.display = 'none');
});
"""


def px(f):
    return LEFT + (f - F_MIN) / (F_MAX - F_MIN) * (W - LEFT - RIGHT)


def py(snr):
    return TOP + (SNR_MAX - snr) / (SNR_MAX - SNR_MIN) * (H - TOP - BOTTOM)


def marker(shape, x, y, color, filled):
    fill, stroke = (f"var({color})", "var(--background, #fff)") if filled else ("var(--background, #fff)", f"var({color})")
    if shape == "circle":
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
    return (f'<rect x="{x - 4.5:.1f}" y="{y - 4.5:.1f}" width="9" height="9" rx="1.5" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="2"/>')


def build(rows):
    points = {cfg["f"]: res for cfg, res in rows if F_MIN <= cfg["f"] <= F_MAX}
    freqs = sorted(points)
    sent = max(r["sent"] for res in points.values() for r in res.values())
    svg = []
    for snr in range(int(SNR_MIN), int(SNR_MAX) + 1, 5):
        svg.append(f'<line x1="{LEFT}" x2="{W - RIGHT}" y1="{py(snr):.1f}" y2="{py(snr):.1f}" class="grid"/>')
        svg.append(f'<text x="{LEFT - 8}" y="{py(snr) + 4:.1f}" class="tick" text-anchor="end">{snr}</text>')
    for f in range(int(F_MIN), int(F_MAX) + 1):
        svg.append(f'<text x="{px(f):.1f}" y="{H - BOTTOM + 18}" class="tick" text-anchor="middle">{f}</text>')
    svg.append(f'<text x="{(LEFT + W - RIGHT) / 2:.0f}" y="{H - 4}" class="tick" text-anchor="middle">channel centre, MHz</text>')
    svg.append(f'<line x1="{LEFT}" x2="{W - RIGHT}" y1="{py(SF10_LIMIT):.1f}" y2="{py(SF10_LIMIT):.1f}" class="limit"/>')
    svg.append(f'<text x="{W - RIGHT - 4}" y="{py(SF10_LIMIT) + 14:.1f}" class="tick" text-anchor="end">'
               'below this, SF10 stops decoding</text>')

    # Lines first, so every marker sits on top of them.
    for key, _, color, _ in SERIES:
        path, pen_down = "", False
        for f in freqs:
            snr = points[f][key].get("snr")
            if snr is None:
                pen_down = False
                continue
            path += ("L" if pen_down else "M") + f"{px(f):.1f},{py(snr):.1f} "
            pen_down = True
        svg.append(f'<path d="{path}" fill="none" stroke="var({color})" stroke-width="2" stroke-linejoin="round"/>')
    for key, label, color, shape in SERIES:
        for f in freqs:
            r = points[f][key]
            snr = r.get("snr")
            if snr is None:
                y = py(SNR_MIN + 0.7)
                tip = f"{f:.1f} MHz · {label}|nothing decoded (0/{r['sent']})"
            else:
                y = py(snr)
                tip = f"{f:.1f} MHz · {label}|SNR {snr} dB · signal {r['rssi']} dBm · {r['good']}/{r['sent']} packets"
            svg.append(marker(shape, px(f), y, color, snr is not None))
            svg.append(f'<circle cx="{px(f):.1f}" cy="{y:.1f}" r="11" fill="transparent" class="hit" data-tip="{tip}"/>')

    legend = "".join(
        f'<span><i class="sw" style="background:var({color});border-radius:{"50%" if shape == "circle" else "2px"}"></i>{label}</span>'
        for _, label, color, shape in SERIES)
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>{STYLE}</style></head><body>
<div class="wrap">
<p class="title">Signal quality by channel, {F_MIN:.0f}–{F_MAX:.0f} MHz</p>
<p class="sub">SNR in dB of decoded packets (higher is better). SF10, 125 kHz, 22 dBm, {sent} packets per channel
per direction. Hollow marks at the bottom: nothing decoded.</p>
<div class="legend">{legend}</div>
<svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" role="img" aria-label="SNR per channel for both directions">{''.join(svg)}</svg>
<div id="tip"></div>
</div>
<script>{SCRIPT}</script>
</body></html>
"""


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    with open(sys.argv[1]) as f:
        rows = json.load(f)
    with open(sys.argv[2], "w") as f:
        f.write(build(rows))


if __name__ == "__main__":
    main()
