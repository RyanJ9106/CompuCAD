"""Build the CompuCAD download page (GitHub Pages): site/index.html (+ screenshot).

    python tools/make_site.py --version V --repo owner/name [--out site]

The download button points at the newest release asset (releases/latest/download/CompuCAD.zip), so the page never
needs a rebuild just to stay current; the version and change list are baked in at build time.
"""
from __future__ import annotations

import argparse
import html
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOT = ROOT / "tools" / "site" / "screenshot.png"

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CompuCAD</title>
<style>
:root {{ --bg:#1d2127; --bg2:#252b33; --line:#353c46; --text:#e6ebf1; --muted:#98a3b1; --accent:#f39c34; --blue:#3b9dff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text); font:15px/1.55 "Segoe UI",system-ui,-apple-system,sans-serif; }}
main {{ max-width:960px; margin:0 auto; padding:48px 24px 64px; }}
header {{ display:flex; align-items:center; gap:14px; }}
.logo {{ width:40px; height:40px; border-radius:10px; background:linear-gradient(135deg,#ffb357,var(--accent) 55%,#c4680f); }}
h1 {{ margin:0; font-size:32px; letter-spacing:.3px; }}
.tag {{ color:var(--muted); margin:6px 0 28px; font-size:17px; }}
.dl {{ display:flex; flex-wrap:wrap; align-items:center; gap:14px; margin-bottom:30px; }}
.btn {{ display:inline-block; padding:12px 22px; border-radius:8px; background:var(--blue); color:#fff; font-weight:600; text-decoration:none; }}
.btn.alt {{ background:var(--bg2); border:1px solid var(--line); color:var(--text); }}
.ver {{ color:var(--muted); font-size:13px; }}
img.shot {{ width:100%; border-radius:10px; border:1px solid var(--line); box-shadow:0 12px 40px rgba(0,0,0,.4); }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:16px; margin:30px 0; }}
.card {{ background:var(--bg2); border:1px solid var(--line); border-radius:10px; padding:16px 18px; }}
.card h3 {{ margin:0 0 6px; font-size:15px; }}
.card p, .card li {{ color:var(--muted); margin:0; font-size:14px; }}
ol {{ padding-left:20px; }} ol li {{ margin:4px 0; }}
code {{ background:#2c333c; padding:1px 6px; border-radius:4px; font-size:13px; }}
h2 {{ font-size:18px; margin:34px 0 10px; }}
ul.log {{ list-style:none; padding:0; margin:0; }}
ul.log li {{ padding:7px 0; border-bottom:1px solid var(--line); color:var(--muted); font-size:14px; }}
ul.log li b {{ color:var(--text); font-weight:500; }}
footer {{ margin-top:40px; color:var(--muted); font-size:13px; }}
</style></head><body><main>
<header><div class="logo"></div><h1>CompuCAD</h1></header>
<p class="tag">Parametric CAD for engineering and 3D-printed parts &ndash; sketches, features, a history timeline, and a print workflow that sends parts straight to your slicer.</p>
<div class="dl">
  <a class="btn" href="https://github.com/{repo}/releases/latest/download/CompuCAD.zip">Download CompuCAD</a>
  <a class="btn alt" href="https://github.com/{repo}/releases">All versions</a>
  <span class="ver">Version {version} &middot; Windows &amp; macOS &middot; {size}</span>
</div>
{shot}
<div class="grid">
  <div class="card"><h3>Install</h3><ol>
    <li>Unzip <code>CompuCAD.zip</code> anywhere.</li>
    <li>Windows: double-click <code>CompuCAD.bat</code> (if &ldquo;Windows protected your PC&rdquo; appears: More info &rarr; Run anyway).</li>
    <li>macOS, first time: open Terminal, type <code>bash&nbsp;</code>, drag <code>CompuCAD.command</code> into the window and press Return (macOS blocks double-clicking downloaded scripts until then).</li>
    <li>The first start installs its Python packages (a few minutes). Needs Python 3.10&ndash;3.13.</li>
    <li>CompuCAD opens in your browser at <code>http://127.0.0.1:8765</code>.</li></ol></div>
  <div class="card"><h3>Modelling</h3><p>Constrained sketches, extrude, revolve, sweep, loft, rib, holes and threads, fillets and chamfers, shell, draft, patterns, mirror, move and align &ndash; all parametric, with names that keep features on their faces when sizes change.</p></div>
  <div class="card"><h3>3D printing</h3><p>PRINT tab: auto orient, lay flat, printability check (overhangs, thin walls, small holes, first layer), fit clearance parameters, and one-click send to Bambu Studio, OrcaSlicer, Creality Print, PrusaSlicer or Cura.</p></div>
  <div class="card"><h3>Start at logon (optional)</h3><p>Windows: <code>windows\\install-autostart.bat</code>. macOS: <code>mac/install-autostart.command</code>. Both have an uninstall script next to them.</p></div>
</div>
<h2>Recent changes</h2>
<ul class="log">{log}</ul>
<footer>Built {date} from {sha}.</footer>
</main></body></html>
"""


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", default="site")
    ap.add_argument("--zip", help="zip file, for its size")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    shot = ""
    if SHOT.exists():
        shutil.copy(SHOT, out / "screenshot.png")
        shot = '<img class="shot" src="screenshot.png" alt="CompuCAD">'
    rows = []
    for line in git("log", "-25", "--format=%ad\x1f%s", "--date=short").splitlines():
        d, s = line.split("\x1f", 1)
        rows.append(f"<li><b>{html.escape(s)}</b> &middot; {d}</li>")
    size = f"{Path(a.zip).stat().st_size / 1e6:.1f} MB" if a.zip and Path(a.zip).exists() else "about 1 MB"
    page = PAGE.format(repo=html.escape(a.repo), version=html.escape(a.version), size=size, shot=shot, log="\n".join(rows),
                       date=git("log", "-1", "--format=%ad", "--date=short"), sha=git("rev-parse", "--short=7", "HEAD"))
    (out / "index.html").write_text(page, encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(out / "index.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
