# CompuCAD

[![Tests](https://github.com/RyanJ9106/CompuCAD/actions/workflows/tests.yml/badge.svg)](https://github.com/RyanJ9106/CompuCAD/actions/workflows/tests.yml)

A parametric CAD app for engineering and 3D-printed parts, styled after professional desktop CAD tools.
It has a timeline-based feature history, constraint-driven sketches and named parameters.
It runs on OpenCascade, the same class of B-rep kernel used by professional CAD, so fillets, shells, threads and exact STEP export all work.

## Starting it

Double-click **`CompuCAD.bat`**. It opens http://127.0.0.1:8765 in your browser.
The first run finds Python 3.10–3.13 (install 3.12 from python.org or `winget install Python.Python.3.12` if it has none) and creates the Python environment, which takes a few minutes. After that it starts in a couple of seconds.
To start the server at every logon run `windows\install-autostart.bat` (undo: `windows\uninstall-autostart.bat`).

If Windows shows "Windows protected your PC", click **More info → Run anyway** (or, before unzipping, right-click the
zip → Properties → tick **Unblock**).

**macOS:** needs Python 3.10–3.13 (`brew install python@3.12` or the python.org installer). macOS blocks scripts
downloaded from the internet ("cannot be opened" / "not verified"), so start it the first time from Terminal:
type `bash ` (with a space), drag **`CompuCAD.command`** from Finder into the Terminal window, and press Return.
The first run sets up `.venv` and clears the download block on the folder, so afterwards a double-click on
`CompuCAD.command` works. (Alternatives: after a blocked double-click, System Settings → Privacy & Security →
**Open Anyway**; or `xattr -dr com.apple.quarantine <the CompuCAD folder>`.) When copying a folder from a Windows PC,
leave out its `.venv`.
To start the server at every login run `mac/install-autostart.command` (undo: `mac/uninstall-autostart.command`).

Projects are saved automatically to `projects/<name>.cadproj.json`. Exports go to `exports/`.

## Mouse & keys

| Action | Control |
|---|---|
| Orbit | Right-drag, or Shift + middle-drag |
| Pan | Middle-drag |
| Zoom | Wheel (zooms to the cursor) |
| Fit all / standard views | Shift+F, or click the view cube faces, edges and corners |
| Sketch / Extrude / Press Pull / Hole / Fillet / Move / Measure | S / E / Q / H / F / M / I |
| Command search | Ctrl+K or / |
| Pre-select | Click faces, edges or bodies first, then start a command (or right-click a face / edge / body) |
| Sketch tools | L line, R rectangle, C circle, A arc, S spline, O offset, E extend, D dimension, T trim, P project, X construction |
| While drawing | Type a number and press Enter to set length or diameter; for a rectangle type `40,25` |
| Sketch selection | Drag on empty space: left→right selects what is entirely inside, right→left what the box touches; Shift / Ctrl adds. Click the DOF status to show the points that can still move |
| Sketch snapping | Lines pick up horizontal / vertical, parallel / perpendicular and tangent; points snap to ends, midpoints, centres, quadrants, intersections and dotted alignment guides. Hold Ctrl (⌘ on a Mac) to place freely. Drag from the end of a line chain for a tangent arc |
| Confirm / cancel | Enter / Esc |
| Undo / redo / save | Ctrl+Z / Ctrl+Y / Ctrl+S |
| Any one-button mouse or trackpad | Alt (⌥ Option) + drag orbits, Alt + Shift + drag pans; pinch zooms |

### On a Mac

Everything works the same; the app detects macOS and adjusts. Shortcuts use ⌘ Cmd instead of Ctrl (⌘Z / ⇧⌘Z / ⌘S /
⌘K), ⌘+click adds to a selection, Ctrl+click or a two-finger click is a right-click, and the delete key deletes.
Navigation defaults to **trackpad** style: two-finger swipe pans, ⇧ Shift + swipe orbits, pinch zooms.
With a mouse, pick *Mouse* under **File ▸ Preferences ▸ Navigation** (wheel zooms, right-drag orbits, middle-drag pans);
a Windows laptop's touchpad can use *Trackpad* the same way.

## Workflow

1. **Create Sketch (S).** Click an origin plane or any flat face. Right-clicking a face also gives *Create sketch on this face*.
2. **Draw.** Points and lines snap to each other, to the origin, to intersections and to alignment guides, and pick up horizontal / vertical, parallel / perpendicular and tangent constraints automatically (the label at the cursor lists them; Ctrl / ⌘ turns snapping off).
   - Add constraints from the toolbar.
   - While drawing, type a number (or expression) to fill the value boxes next to the cursor; **Tab** moves to the next box, **Enter** commits, **Esc** clears then cancels. Typed values become dimensions.
   - Use **D** to dimension. With the dimension tool, **Tab** toggles radius / diameter. Double-click a dimension to edit it. Values can be expressions such as `width/2`.
   - Curves turn white when fully constrained. The banner shows how many degrees of freedom are left.
3. **Finish Sketch.**
4. Run a **feature**: Extrude, Revolve, Sweep, Loft, Rib, Hole, Fillet, Chamfer, Shell, Draft, Pattern, Mirror, Thread, Coil, Text, and so on.
   - Toolbar groups show the common commands; the small ▾ at the end of each group lists all of them.
   - The dialog previews live.
   - The operation can be Join, Cut, Intersect or New Body.
5. **Edit history.**
   - Double-click any timeline item to edit it.
   - Right-click a timeline item to suppress, delete or roll back to it.
   - Drag items to reorder them, or drag the orange marker to roll back.
6. **Change parameters** (Modify → Change Parameters). The whole model rebuilds.

### Working directly on faces (no sketch needed)
- **Press Pull (Q):** click any face and type a distance — positive pulls it out, negative pushes it in. Works on flat faces,
  holes and bosses (changes their diameter) and fillets.
- **Drag arrow:** click a face and a blue arrow appears — drag it to push/pull the face (a translucent preview follows,
  red = removing material), or click the value box next to it and type. Shift-drag = fine steps. The same arrow shows in
  the Press Pull and Extrude dialogs; dragging an extrude back into the body switches Join → Cut automatically.
- **Extrude a face:** in Extrude, click a flat face of a body instead of a sketch profile. Extent *To face* stops at another face/plane.
- **Hole on a face:** click positions straight on a flat face (or use sketch Points for dimensioned layouts).
- **Delete Face** removes holes, fillets, bosses or text and heals the body (handy on imported STEP parts).
- **Draft**, **Split Body** (by a plane — e.g. to print a big part in pieces), **Scale** (uniform or per axis, e.g. shrink compensation).
- **Construction:** offset plane, midplane, plane at angle, plane through 3 points, axis through edge / cylinder / 2 points.

### Engineering and printing helpers
- **Hole** with standard metric sizes (M2–M12). Fits are clearance, close, tap drill and heat-set insert, with counterbore or countersink. Holes go at every Point in a sketch.
- **Thread** is a modelled ISO-style thread, internal or external, with a print clearance setting. Pick a cylindrical face to auto-fill it.
- **Inspect tools:**
  - Measure (distance, angle, diameter, area).
  - Section analysis.
  - **Overhang analysis**: red faces need supports.
  - **Interference check** between bodies and **centre of mass** markers.
- **Properties** show volume, mass for the chosen material (PLA, PETG, ABS, ASA, Nylon…) and bounding size.
- **Printer bed**: toggle it from the navbar and choose a printer preset in File → Preferences.
- **Export**: STL, 3MF (keeps mm units) or STEP. Use File → Export or Ctrl+E.
- **Text** (emboss / engrave on any plane or face) and **Coil** (springs).
- **Script feature**: drop any CadQuery Python into the timeline, for things like gears.

### PRINT tab (getting parts onto the printer)
Click **PRINT** above the toolbar. Your visible bodies are laid out on the printer bed the way they will print. The model itself never changes: print orientation is stored separately for each body.
- **Auto orient** turns each body so it needs the least support and has a flat, stable base that fits the bed.
- **Lay flat** (or press **F**): click any face and that face goes down on the bed. Each body also has ↻X / ↻Y / ↻Z (90° turns) and Reset.
- **Check** lists printability problems, with a numbered marker on the part for each:
  - doesn't fit the build volume
  - overhangs that need support (short flat ceilings are marked as bridges)
  - walls thinner than 2 × nozzle
  - holes too small to print, thin upright pins
  - nothing flat on the bed, or a small first layer (use a brim)
- **Use break-away fins instead of supports** adds thin upright fins under overhangs that would need support. They stop just short of the part, so they snap off by hand. Tall thin parts get fins beside them so they do not tip. The fins are only in the print, never in your model.
- **Send to slicer** writes a 3MF with one object per body and opens it in your slicer. Bambu Studio, OrcaSlicer, Creality Print, PrusaSlicer and Cura are found automatically; any other program can be set in **Setup**. **3MF** just downloads the file (also saved in `exports/print/`).
- **Setup** holds the printer (presets for Bambu, Creality, Prusa, Voron or custom), nozzle, layer height, max overhang angle, min wall, slicer and part spacing. These are saved in the project.
- **Add Fit Parameters** (CHECK ▾) adds clearance parameters to the project: `fit_press` 0.05, `fit_snug` 0.1, `fit_slip` 0.2, `fit_loose` 0.3 (per side), `fit_hole`, `fit_magnet`, `fit_insert_m3`. Use them in dimensions, e.g. `pw + 2*fit_slip`.
- Bodies that don't fit on one plate together go onto extra plates side by side.

## Command line

Every project is a plain JSON file, and the app reloads by itself whenever the open project file changes on disk.
The command-line tool builds, checks, renders and exports projects:

    .venv\Scripts\python cadctl.py build  projects\L-Bracket.cadproj.json
    .venv\Scripts\python cadctl.py export projects\L-Bracket.cadproj.json -f 3mf
    .venv\Scripts\python cadctl.py render projects\L-Bracket.cadproj.json -o exports\bracket.png

## Current limits
- No assemblies / joints yet: parts are separate bodies in one design.
- Sketch text isn't a sketch tool; use the Text feature. Splines and ellipses are trimmed by splitting them at the cut (an ellipse becomes a fit-point spline).
- Extrude "To face" stops at planar faces / planes only. Rib works with straight sketch lines.
- Draft can fail on faces already bordered by fillets — draft first, fillet after.
- Fillet and chamfer edges are re-found by position after parameter changes (or by selector). Big topology changes can pick a different edge, which shows as a warning or error in the timeline.

## Licence
MIT - see [LICENSE](LICENSE). Free to use, change and share; keep the copyright notice.
