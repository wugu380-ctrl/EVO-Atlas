"""Drive the built-in synthetic lap and optionally draw its speed trace as SVG."""
from argparse import ArgumentParser
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from copilot import Demo


def run():
    demo = Demo()
    tr = demo.trial
    samples = []
    while True:
        f = tr.frame
        samples.append((tr.t if tr.finished else tr.t - tr.dt, f["x"], f["z"], f["speed"]))
        if tr.finished:
            break
        tr.tick()
    if tr.finished != "模拟完成一圈":
        raise RuntimeError(tr.finished)
    return tr, samples


def colour(speed, lo, hi):
    a, b = (67, 205, 255), (199, 255, 86)
    frac = (speed - lo) / (hi - lo)
    return "#" + "".join(f"{round(x + (y-x)*frac):02x}" for x, y in zip(a, b))


def chart(tr, rows):
    """A self-contained GitHub preview. No screenshots or imported assets."""
    t, x, z, v = zip(*rows)
    lo, hi = min(v), max(v)
    peak = v.index(hi)
    sx = 568 / (max(x) - min(x))
    sy = 298 / (max(z) - min(z))
    scale = min(sx, sy)
    coords = [(860+(a-(min(x)+max(x))/2)*scale, 202-(b-(min(z)+max(z))/2)*scale)
              for a, b in zip(x, z)]
    trace = [(58 + 449*time/t[-1], 322 - 87*speed/160) for time, speed in zip(t, v)]
    def points(data):
        return " ".join(f"{a:.1f},{b:.1f}" for a, b in data)
    def marker(pos):
        a, b = pos
        return (f'<circle cx="{a:.1f}" cy="{b:.1f}" r="9" fill="#0c171d" stroke="#c7ff56" stroke-width="3"/>'
                f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3.5" fill="#c7ff56"/>')
    road = points(coords[::4] + [coords[-1]])
    line = points(trace[::3] + [trace[-1]])
    route = []
    for i in range(0, len(rows)-1, 6):
        stroke = colour(v[i], lo, hi)
        route.append(f'<polyline points="{points(coords[i:i+7])}" stroke="{stroke}"/>')
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 408" width="1200" height="408" role="img">
<title>EVO Atlas · synthetic lap at {1/tr.dt:.0f} Hz</title>
<desc>Speed vs time on the left, plan view of the same run on the right. Circles mark peak speed. Simulated data only.</desc>
<defs>
  <linearGradient id="bg" y2="0.35"><stop stop-color="#0b1019"/><stop offset="1" stop-color="#122733"/></linearGradient>
  <linearGradient id="fade" x2="0" y2="1"><stop stop-color="#baff54" stop-opacity=".32"/><stop offset="1" stop-color="#baff54" stop-opacity=".02"/></linearGradient>
  <linearGradient id="speed"><stop stop-color="#43cdff"/><stop offset="1" stop-color="#c7ff56"/></linearGradient>
  <pattern id="dots" width="24" height="24" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.05" fill="#528898" opacity=".38"/></pattern>
</defs>
<rect width="1200" height="408" rx="19" fill="url(#bg)"/>
<rect x="543" width="633" height="408" fill="url(#dots)"/>
<g font-family="Arial,Helvetica,sans-serif" fill="#f3fafc">
  <path d="M58 59l10-19h9L67 59zm16 0 10-19h9L83 59zm16 0 10-19h9L99 59z" fill="#c7ff56"/>
  <g font-size="17" fill="#b2c8d4" font-weight="bold" letter-spacing="2">
    <text x="125" y="56">SYNTHETIC LAP</text>
    <text x="508" y="56" text-anchor="end">{1/tr.dt:.0f} HZ</text>
  </g>
  <text x="53" y="151" font-size="80" font-weight="900" font-style="italic" letter-spacing="-3">EVO <tspan fill="#c7ff56">ATLAS</tspan></text>
  <text x="58" y="200" font-size="24" font-weight="bold">{tr.path.length/1000:.3f} km<tspan fill="#557689">  /  </tspan>{t[-1]:.2f} s<tspan fill="#557689">  /  </tspan>{hi:.1f} km/h <tspan fill="#9db8c9" font-size="16"> MAX</tspan></text>
  <path d="M58 235H507M58 278.5H507M58 322H507" stroke="#26404e" fill="none"/>
  <polygon points="58,322 {line} 507,322" fill="url(#fade)"/>
  <polyline points="{line}" stroke="#c7ff56" stroke-width="3" stroke-linejoin="round" fill="none"/>
  {marker(trace[peak])}
  <g font-size="17" fill="#a7bfcc">
    <text x="57" y="356">0 s</text><text x="283" y="356" text-anchor="middle" letter-spacing="2">SPEED</text>
    <text x="508" y="356" text-anchor="end">{t[-1]:.2f} s</text>
  </g>
  <g stroke-linejoin="round" stroke-linecap="round" fill="none">
    <polyline points="{road}" stroke="#385461" stroke-width="38"/>
    <polyline points="{road}" stroke="#0c1820" stroke-width="34"/>
    <polyline points="{road}" stroke="#345466" stroke-width="22" stroke-dasharray="2 14" stroke-linecap="butt"/>
    <g stroke-width="9">{''.join(route)}</g>
  </g>
  {marker(coords[peak])}
  <g text-anchor="middle">
    <text x="860" y="194" font-size="16" font-weight="bold" letter-spacing="2.5" fill="#adcad6">SPEED  /  KM/H</text>
    <rect x="803" y="214" width="114" height="6" rx="3" fill="url(#speed)"/>
    <text x="791" y="224" font-size="19" text-anchor="end" fill="#53d2fd">{lo:.1f}</text>
    <text x="929" y="224" font-size="19" text-anchor="start" fill="#c7ff56">{hi:.1f}</text>
  </g>
</g>
</svg>
"""


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--svg", type=Path, help="Write a speed chart here")
    args = parser.parse_args()
    trial, series = run()
    print(f"Synthetic lap | {trial.path.length:.2f} m | {trial.t:.2f} s | "
          f"peak {trial.max_speed:.2f} km/h | max tracking error {trial.cross:.3f} m")
    if args.svg:
        args.svg.write_text(chart(trial, series), encoding="utf-8", newline="\n")
