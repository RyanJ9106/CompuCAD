"""Build the shareable CompuCAD package: dist/CompuCAD-<version>.zip (+ dist/CompuCAD.zip, dist/VERSION, dist/NOTES.md).

    python tools/make_release.py [--out dist] [--version V]

The zip holds the app only (no models, no tests, no dev docs): the files git tracks minus EXCLUDE, under a top folder
CompuCAD/, plus empty projects/ imports/ exports/ folders. The receiver double-clicks CompuCAD.bat (Windows) or
CompuCAD.command (macOS); the first run creates .venv and installs CadQuery. Needs only the standard library + git.
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# paths (prefixes) never shipped: the user's models, tests, dev docs, CI, tooling
EXCLUDE = ("projects/", "tests/", "docs/", "tools/", ".github/", ".gitignore", ".gitattributes",
           "exports/", "imports/", "logs/")
EMPTY_DIRS = {"projects": "Your CompuCAD projects (*.cadproj.json) are saved here.\n",
              "imports": "Put STEP / BREP files here to use them with Import.\n",
              "exports": "Exported STL / 3MF / STEP files are written here.\n"}
EXECUTABLE = (".command", ".sh")


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def version() -> str:
    sha = git("rev-parse", "--short=7", "HEAD")
    day = dt.datetime.fromtimestamp(int(git("log", "-1", "--format=%ct")), dt.timezone.utc)
    return f"{day:%Y.%m.%d}-{sha}"


def files() -> list[str]:
    out = git("ls-files", "-z").split("\0")
    return sorted(f for f in out if f and not f.startswith(EXCLUDE) and (ROOT / f).is_file())


def notes(ver: str) -> str:
    log = git("log", "-15", "--format=- %s (%ad)", "--date=short")
    return (f"## CompuCAD {ver}\n\n**Install:** download `CompuCAD.zip`, unzip it anywhere, then double-click `CompuCAD.bat` "
            "(Windows) or `CompuCAD.command` (macOS). The first start sets up Python packages (a few minutes; needs "
            "Python 3.10-3.13). CompuCAD opens in your browser at http://127.0.0.1:8765.\n\n"
            "**Windows:** if \"Windows protected your PC\" appears, click More info -> Run anyway.\n\n"
            "**macOS:** macOS blocks downloaded scripts, so the first time open Terminal, type `bash ` (with a space), "
            "drag `CompuCAD.command` into the window and press Return. After that a double-click works.\n\n"
            "Free software under the MIT licence (see `LICENSE`).\n\n### Recent changes\n" + log + "\n")


def build(out: Path, ver: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    zpath = out / f"CompuCAD-{ver}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files():
            data = (ROOT / f).read_bytes()
            zi = zipfile.ZipInfo(f"CompuCAD/{f}", date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if f.endswith(EXECUTABLE) else 0o644
            zi.external_attr = (0o100000 | mode) << 16
            z.writestr(zi, data)
        for d, readme in EMPTY_DIRS.items():
            zi = zipfile.ZipInfo(f"CompuCAD/{d}/README.txt", date_time=(1980, 1, 1, 0, 0, 0))
            zi.external_attr = (0o100644) << 16
            z.writestr(zi, readme)
        z.writestr(zipfile.ZipInfo("CompuCAD/VERSION", date_time=(1980, 1, 1, 0, 0, 0)), ver + "\n")
    (out / "CompuCAD.zip").write_bytes(zpath.read_bytes())       # stable name for "latest" download links
    (out / "VERSION").write_text(ver + "\n", encoding="utf-8")
    (out / "NOTES.md").write_text(notes(ver), encoding="utf-8")
    return zpath


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="dist")
    ap.add_argument("--version")
    a = ap.parse_args()
    ver = a.version or version()
    z = build(ROOT / a.out if not Path(a.out).is_absolute() else Path(a.out), ver)
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
    bad = [n for n in names if n.startswith("CompuCAD/projects/") and not n.endswith("README.txt")]
    if bad:
        print("refusing: models in the package:", bad, file=sys.stderr)
        z.unlink()
        return 1
    print(f"{z}  ({z.stat().st_size / 1e6:.2f} MB, {len(names)} files, version {ver})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
