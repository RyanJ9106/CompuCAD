"""Stand-in for the slicer program in tests (FORGE_BBL_EXE=.../fake_slicer.py): same command line and output files as the real
one, no window, instant. It honours the settings only when the 3MF says it was made by the slicer, like the real one.

FAKE_SLICER = ok (default) | ignore (settings dropped, exit code 0) | drop:<key> (one plate or part value lost) | refuse (error
answer) | crash (no result at all) | crash_export (dies while writing the project back) | hang (never ends, with a child process) |
slow:<seconds>. FAKE_SLICER_LOG = file that gets one line per run ("pid childpid|-").
time / grams depend on walls, infill and supports, so tests see a change in the settings.
"""
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree


def main():
    a = sys.argv[1:]
    out = Path(a[a.index("--outputdir") + 1])
    back = a[a.index("--export-3mf") + 1] if "--export-3mf" in a else None
    mode = os.environ.get("FAKE_SLICER") or "ok"
    child = None
    if mode == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    if os.environ.get("FAKE_SLICER_LOG"):
        with open(os.environ["FAKE_SLICER_LOG"], "a") as f:
            f.write(f"{os.getpid()} {child.pid if child else '-'}\n")
    if mode == "hang":
        time.sleep(600)
    if mode.startswith("slow:"):
        time.sleep(float(mode[5:]))
    if mode == "crash" or (mode == "crash_export" and back):
        return 5
    if mode == "refuse":
        (out / "result.json").write_text(json.dumps({"return_code": -50, "error_string": "Some objects are located over the boundary of the heated bed."}))
        return 5
    z = zipfile.ZipFile(a[-1])
    model = z.read("3D/3dmodel.model").decode()
    cfg = json.loads(z.read("Metadata/project_settings.config"))
    root = ElementTree.fromstring(z.read("Metadata/model_settings.config"))
    if 'name="Application">BambuStudio-' not in model or mode == "ignore":
        cfg = {"wall_loops": "2", "layer_height": "0.2", "curr_bed_type": "Cool Plate"}
        for el in root.iter():
            for m in [m for m in el.findall("metadata") if m.get("key") not in ("name", "plater_id", "object_id")]:
                el.remove(m)
    if mode.startswith("drop:"):
        cfg.pop(mode[5:], None)
        for el in root.iter():
            for m in [m for m in el.findall("metadata") if m.get("key") == mode[5:]]:
                el.remove(m)
    objs = {}
    for o in root.findall("object"):
        d = {m.get("key"): m.get("value") for m in o.findall("metadata")}
        for p in o.findall("part"):
            d.update({m.get("key"): m.get("value") for m in p.findall("metadata") if m.get("key") != "name"})
        objs[o.get("id")] = d
    plates = []
    for k, pl in enumerate(root.findall("plate"), 1):
        grams = seconds = 0.0
        support = False
        for mi in pl.findall("model_instance"):
            d = {**cfg, **objs[mi.find("metadata[@key='object_id']").get("value")]}
            g = 2 * float(d.get("wall_loops", 2)) + float(str(d.get("sparse_infill_density", "15%")).rstrip("%")) / 10
            support = support or d.get("enable_support") == "1"
            grams += g
            seconds += 100 * g
        feats = {"Outer wall": seconds * 0.4, "Sparse infill": seconds * 0.6}
        lines = ["; HEADER_BLOCK_START", "; HEADER_BLOCK_END", "; CONFIG_BLOCK_START"]
        for key, v in sorted(cfg.items()):
            if isinstance(v, list):       # shortened to the nozzle in use, names quoted
                v = ";".join(f'"{x}"' for x in v) if key.endswith("_settings_id") else ",".join(v[:1] if len(v) > 2 else v)
            lines.append(f"; {key} = " + str(v).replace("\n", "\\n"))
        lines += ["; CONFIG_BLOCK_END", "M83", "; FEATURE: Outer wall", "G1 X10 Y0 E1.5"]
        if support:
            feats["Support"] = 50.0
            lines += ["; FEATURE: Support", "G1 X20 Y0 E2", "G1 E-.8 F1800", "G1 Z1", "G1 X20 Y5 E.5", "G1 E.8", "; FEATURE: Inner wall", "G1 X0 Y0 E9"]
        (out / f"plate_{k}.gcode").write_text("\n".join(lines) + "\n")
        plates.append({"id": k, "total_predication": seconds + 300, "main_predication": seconds, "warning_message": "", "feature_type_times": feats,
                       "filaments": [{"id": 1, "filament_id": "X", "total_used_g": grams, "main_used_g": grams}]})
    if back:
        with zipfile.ZipFile(out / back, "w") as w:
            w.writestr("Metadata/project_settings.config", json.dumps(cfg))
            w.writestr("Metadata/model_settings.config", ElementTree.tostring(root))
            w.writestr("3D/3dmodel.model", re.sub(r"<object .*</object>", "", model, flags=re.S))
    (out / "result.json").write_text(json.dumps({"return_code": 0, "error_string": "Success.", "sliced_plates": plates}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
