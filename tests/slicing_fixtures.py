"""A small made-up slicer installation for tests (no real profiles): `install(folder)` writes it and points the FORGE_BBL_* /
FORGE_PRINT_PREFS environment at it with tests/fake_slicer.py as the program. Used by slicing_test.py and browser suites."""
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
MACHINE = "Test Two 0.4 nozzle"
MACHINE_ONE = "Test One 0.4 nozzle"
EVAR = ["Std", "Fast", "Std", "Fast"]


def _w(root, kind, name, d, system=True):
    p = Path(root) / kind / (name + ".json")
    p.parent.mkdir(parents=True, exist_ok=True)
    d = {"type": kind, "name": name, "from": "system" if system else "User", **d}
    p.write_text(json.dumps(d, indent=1), encoding="utf-8")


def install(folder, user=True):
    folder = Path(folder)
    sysd, usr = folder / "profiles" / "BBL", folder / "config" / "user" / "u1"
    inst = {"instantiation": "true"}
    # printers: a two-nozzle one (plate 350 wide, 325 per nozzle) and a one-nozzle one
    _w(sysd, "machine", "Bambu Lab H2D", {"default_bed_type": "Textured PEI Plate", "not_support_bed_type": "Cool Plate"})
    _w(sysd, "machine", "common", {"printable_height": "300", "machine_start_gcode": "G28", "max_layer_height": ["0.28"], "use_relative_e_distances": "1"})
    _w(sysd, "machine", MACHINE + " start", {"instantiation": "false", "machine_start_gcode": "G28\nG1 Z5"})
    _w(sysd, "machine", MACHINE, {**inst, "inherits": "common", "include": [MACHINE + " start"], "printer_model": "Bambu Lab H2D", "printer_variant": "0.4",
        "nozzle_diameter": ["0.4", "0.4"], "printable_area": ["0x0", "350x0", "350x320", "0x320"],
        "extruder_printable_area": ["0x0,325x0,325x320,0x320", "25x0,350x0,350x320,25x320"], "default_print_profile": "0.20 Normal",
        "default_filament_profile": ["Plain PLA"], "printer_extruder_id": ["1", "1", "2", "2"], "printer_extruder_variant": EVAR})
    _w(sysd, "machine", MACHINE_ONE, {**inst, "inherits": "common", "printer_model": "Bambu Lab A1", "nozzle_diameter": ["0.4"],
        "printable_area": ["0x0", "256x0", "256x256", "0x256"], "default_print_profile": "0.20 One", "default_filament_profile": ["Plain PLA"]})
    # process presets
    _w(sysd, "process", "process common", {"wall_loops": "2", "sparse_infill_density": "15%", "sparse_infill_pattern": "grid", "layer_height": "0.2",
        "enable_support": "0", "top_shell_layers": "4", "bottom_shell_layers": "3", "outer_wall_speed": ["60"], "seam_position": "aligned"})
    v = {"print_extruder_id": ["1", "1", "2", "2"], "print_extruder_variant": EVAR}
    _w(sysd, "process", "0.20 Normal", {**inst, "inherits": "process common", "compatible_printers": [MACHINE], "outer_wall_speed": ["200", "500", "200", "500"], **v})
    _w(sysd, "process", "0.28 Draft", {**inst, "inherits": "0.20 Normal", "layer_height": "0.28", "compatible_printers": [MACHINE]})
    _w(sysd, "process", "0.20 One", {**inst, "inherits": "process common", "compatible_printers": [MACHINE_ONE]})
    # filaments
    _w(sysd, "filament", "filament common", {"filament_type": ["PLA"], "filament_density": ["1.25"], "filament_diameter": ["1.75"], "filament_id": "T00",
        "textured_plate_temp": ["55"], "hot_plate_temp": ["55"], "eng_plate_temp": ["0"], "nozzle_temperature": ["220"], "fan_max_speed": ["80"]})
    fv = {"filament_extruder_variant": ["Std", "Fast"]}
    _w(sysd, "filament", "Plain PLA", {**inst, "inherits": "filament common", "nozzle_temperature": ["220", "225"], **fv, "compatible_printers": [MACHINE, MACHINE_ONE]})
    _w(sysd, "filament", "Plain PETG", {**inst, "inherits": "filament common", "filament_type": ["PETG"], "nozzle_temperature": ["250", "255"], **fv,
        "compatible_printers": [MACHINE], "filament_id": "T01"})
    (folder / "profiles" / "BBL.json").write_text("{}")
    if user:
        _w(usr, "process", "My strong", {"inherits": "0.20 Normal", "wall_loops": "4", "enable_support": "1", "version": "1.0", "print_settings_id": "My strong",
            # saved when the presets had one variant less; "nil" = as the parent
            "print_extruder_id": ["1", "2", "2"], "print_extruder_variant": ["Std", "Std", "Fast"], "outer_wall_speed": ["150", "nil", "444"]}, system=False)
        _w(usr, "filament", "My PLA", {"inherits": "Plain PLA", "nozzle_temperature": ["230", "nil"], **fv, "filament_settings_id": ["My PLA"]}, system=False)
        conf = {"app": {"curr_bed_type": "3", "version": "02.03.04.05", "secret_token": "DO-NOT-READ"},
                "presets": {"machine": MACHINE, "process": "0.28 Draft", "filaments": ["My PLA"], "other": "DO-NOT-READ"}}
        (folder / "config" / "BambuStudio.conf").write_text(json.dumps(conf) + "\n# checksum line", encoding="utf-8")
    else:
        (folder / "config").mkdir(parents=True, exist_ok=True)
    env = {"FORGE_BBL_PROFILES": str(folder / "profiles"), "FORGE_BBL_CONFIG": str(folder / "config"), "FORGE_BBL_EXE": str(HERE / "fake_slicer.py"),
           "FORGE_BBL_VERSION": "02.03.04.05", "FORGE_PRINT_PREFS": str(folder / "prefs.json")}
    os.environ.update(env)
    return env
