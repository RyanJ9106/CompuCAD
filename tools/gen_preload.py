"""Rewrite the modulepreload block of web/index.html from the static import graph of web/js/main.js.

    python tools/gen_preload.py          # rewrite
    python tools/gen_preload.py --check  # exit 1 when the block is out of date

The browser finds ES module imports only after it has fetched and parsed the importing module, so a deep import
tree loads in waves. Listing every statically imported module up front lets it fetch them all at once.
"""
import re
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
BEGIN, END = "<!-- modulepreload:begin (tools/gen_preload.py) -->", "<!-- modulepreload:end -->"
IMP = re.compile(r"""(?:^|[;\n])\s*(?:import|export)\s[^'"`;]*?\bfrom\s*['"]([^'"]+)['"]|(?:^|[;\n])\s*import\s*['"]([^'"]+)['"]""")


def graph(entry: Path):
    order, seen = [], set()

    def visit(p: Path):
        if p in seen:
            return
        seen.add(p)
        for m in IMP.finditer(p.read_text(encoding="utf-8")):
            spec = m.group(1) or m.group(2)
            if spec == "three":
                t = WEB / "vendor" / "three.module.js"
                if t not in seen:
                    seen.add(t); order.append(t)
            elif spec.startswith("."):
                visit((p.parent / spec).resolve())
        order.append(p)

    visit(entry.resolve())
    return order


def block():
    mods = graph(WEB / "js" / "main.js")
    lines = [BEGIN] + [f'<link rel="modulepreload" href="{m.relative_to(WEB).as_posix()}">' for m in mods] + [END]
    return "\n".join(lines)


def main():
    idx = WEB / "index.html"
    raw = idx.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw
    s = raw.replace("\r\n", "\n")
    new = block()
    if BEGIN in s:
        s2 = re.sub(re.escape(BEGIN) + r".*?" + re.escape(END), lambda _: new, s, flags=re.S)
    else:
        s2 = s.replace('<script type="importmap">', new + '\n<script type="importmap">', 1)
        # the importmap must come before module preloads of bare specifiers: keep it first
        s2 = s.replace('</script>\n</head>', '</script>\n' + new + '\n</head>', 1)
    if "--check" in sys.argv:
        sys.exit(0 if s2 == s else 1)
    if crlf:
        s2 = s2.replace("\n", "\r\n")
    idx.write_bytes(s2.encode("utf-8"))
    print(new.count('rel="modulepreload"'), 'modules')


main()
