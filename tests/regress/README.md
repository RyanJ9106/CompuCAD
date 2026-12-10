# Regression corpus (`tests/regress`)

Each `*.cadproj.json` here is an ordinary CompuCAD project with an extra `"expect"` block. You can open it
in the app or run `cadctl build` on it. `cadctl test` rebuilds every project and checks the result against
its expectations.

```
.venv/Scripts/python cadctl.py test                      # whole corpus (default path tests/regress)
.venv/Scripts/python cadctl.py test tests/regress -k pattern   # only files or groups matching a regex (case-insensitive)
.venv/Scripts/python cadctl.py test tests/regress/shell_too_thick.cadproj.json -v
.venv/Scripts/python cadctl.py test --strict             # XPASS also fails the run
.venv/Scripts/python tests/run_all.py                    # legacy tests + this corpus (CI entry point)
```

Each file prints one line, with one outcome per check group:

| Outcome | Meaning |
|---|---|
| `PASS`  | expectations hold |
| `FAIL`  | a normal expectation does not hold: **a regression**, or a malformed expect block |
| `XFAIL` | an `xfail` group does not hold yet: a known bug that is still open |
| `XPASS` | an `xfail` group now holds: the bug looks fixed, so remove its `xfail` marker |

The exit code is 1 if anything FAILs (or XPASSes with `--strict`), and 1 if no checks were collected. Other
behaviour:
- `-v` prints the mismatch details for XFAIL groups, every non-ok feature, the measured body stats and any
  Python warnings.
- FAIL details are always printed.
- `--timeout S` (default 120) aborts the run and dumps the Python stack if one file hangs inside OCCT.
- The whole corpus takes about 15 s on an idle machine, and up to about 1 min under load. The roadmap budget is 3 min.

## Rule for every package
`cadctl test tests/regress` must pass with **0 failed** before a package is done, including every earlier
stage's cases.

When your fix lands, the matching `xfail` groups turn into XPASS. Delete their `"xfail"` key in the same
change, so they guard the fix from then on.

If a fix makes an `xfail` group impossible to satisfy (the spec changed), rewrite that expectation and
explain why in the commit.

Baselines (`base_*`) and the `base_legacy_*` golden snapshots capture behaviour that works today. If a fix
changes one of those values *on purpose* (for example, the thread rewrite changes the smoke-test volume),
update the number in the same commit and say so. Any other change to them is a regression.

## File layout and naming
- `<area>_<bug>.cadproj.json`: one audit repro per file. The top-level `"comment"` says what is wrong, what the
  correct behaviour is, and which roadmap package fixes it. `"source"` names the original repro: verify.py
  `V1..V9`, or an auditor file in the session scratchpad such as `audit-extrude/cut_all`. The correct
  behaviour is an `xfail` group.
- `base_<feature>_<case>.cadproj.json`: the happy path of each feature type. These must PASS.
- `base_legacy_*.cadproj.json`: golden copies of `tests/smoke.py`, `tests/all_features.py`,
  `tests/new_features.cadproj.json` and `tests/sketch_tools_test.cadproj.json`. They record every feature's
  status, plus each body's volume, size, solid count and validity. This makes the P0.1 refactor's "identical
  results" check automatic.
- `data/`: files referenced by projects, such as the STEP file for `base_import_step`. Paths are relative to the
  repository root.

Keep cases small: a handful of features, one bug per file, and composite files only when the parts cannot
interact. A cut in one part would also cut the bodies of the other parts.

## The `expect` block

`expect` is one group object, or a list of named groups. Every group is checked separately and gets its own
outcome. A rebuild is shared between groups that use the same `params`.

```json
"expect": [
  {"name": "recorded_L40",
   "features": {"*": "ok"},
   "bodies": {"b1": {"volume": 18000, "bbox": [40, 30, 15], "solids": 1, "valid": true}}},
  {"name": "L120_top_face",
   "xfail": "V1: resolve_faces re-binds to the side face (F2 / Stage 3)",
   "params": {"L": 120},
   "anyOf": [{"features": {"pp": "error"}},
             {"features": {"pp": "ok"}, "bodies": {"b1": {"volume": 54000, "bbox": [120, 30, 15]}}}]}
]
```

### Group keys
| Key | Meaning |
|---|---|
| `name` | Label shown in the output. Defaults to `expect`, or `#n` when there are several groups. |
| `xfail` | Non-empty reason string. The group describes the **correct future behaviour** and is expected to fail today. |
| `params` | `{name: expr}` parameter overrides for this group. The project is rebuilt with them. The parameter must exist. |
| `features` | `{featureId: expectation}`. The key `"*"` applies to every feature not listed explicitly. |
| `bodies` | `{bodyId: expectation}`. Ids are looked up first, then display names. `"*"` applies to every body. `null` means "must not exist". |
| `bodyCount` | Exact number of bodies. |
| `totalVolume`, `totalVolumeTol` | Sum of all body volumes (relative tolerance, default 1e-3). Useful when a fix may split one body into several. |
| `sketches` | `{sketchId: {"dof": 0, "ok": true, "regions": 2}}`, checked against the solved sketch. |
| `construction` | `{featureId: expectation}` for construction planes, axes and points. Plane keys: `normal`, `parallel` (normal up to sign), `contains` (list of points on the plane), and `center` / `size` for the drawn rectangle. Axis keys: `dir`, `parallel`, `contains`. Point key: `point`. `tol` sets the position tolerance (default 0.01 mm); directions are checked to 1e-4. |
| `components` | Stage 5.0: `{componentId: {"bodies": [ids] (exact set; key `""` = the root component), "placement": [16 numbers, row-major 4x4], "tol"}}`. Placement tolerance default 1e-6. With Stage 5A joints the placement is the solved one (joints / rigid groups applied). |
| `joints` | Stage 5A: `{jointOrRigidGroupId: expectation}`; a status string (`"ok"`, `"error"`, `"suppressed"`) or `{"status", "msg~", "msg!~", "child", "values", "tol"}` (`child` = the component the joint moves in the solved tree; Stage 5B `values` = `{key: n}` solved DOF values after limits and motion links, within `tol` 1e-4; motion link ids (`ml1`...) are checked here too: status `ok` / `error` / `suppressed`). Rigid groups written as plain lists have ids `rg1`, `rg2`, ... Check the resulting positions with `components` placements (tol 1e-6). |
| `anyOf` | List of sub-groups, using the same keys except `name`, `xfail` and `params`. Passes if **any** of them holds. Use it when several fixes are acceptable, such as "clean error" or "correct geometry". |
| `comment` | Free text. |

### Feature expectation
This is either a status string (`"ok"`, `"warning"`, `"error"`, `"suppressed"` or `"rolledback"`), a list of
allowed statuses, or an object:
`{"status": "error", "msg~": "(?i)path", "msg!~": "NoneType|BRep_API"}`.
`msg~` must match the message (Python `re.search`); `msg!~` must not match it. Use `msg!~` to forbid raw
Python or OCCT error text once a clean message is required.

### Body expectation
| Key | Meaning |
|---|---|
| `volume`, `tol` | Volume in mm³, relative tolerance (default 1e-3; the absolute floor is `tol` × 1 mm³). |
| `volume<`, `volume>` | Strict bounds. Use them when only the direction of change is specified ("the cut removes material"). |
| `solids`, `faces`, `shells` | Exact counts. `shells` > 1 means an internal void. |
| `valid` | `BRepCheck` validity (`shape.isValid()`). |
| `bbox` | Bounding-box size `[x, y, z]`. `null` entries are not checked. |
| `placedMin`, `placedMax` | Bounding-box corners in assembly coordinates (the body's component placement applied, Stage 5.0); checked with `bboxTol`. |
| `min`, `max` | Bounding-box corners `[x, y, z]`, with `null` = not checked. |
| `bboxTol` | Absolute tolerance for `bbox`, `min` and `max` (default 0.01 mm). |
| `selfInter` | Result of the `BOPAlgo_ArgumentAnalyzer` self-intersection probe (true = faulty). It is only computed when asked for, because it is slow on big bodies. |
| `absent` | `true` means the body must not exist (same as `null`). |

Unknown keys, unknown statuses, non-numeric values and `params` that name a missing parameter are reported as
`FAIL (bad expect block)`, so a typo cannot silently disable a check. An exception inside `rebuild()` itself is
always a FAIL, even in an `xfail` group.

## Adding a case
1. Reproduce the bug with the smallest project you can, and give it a descriptive file name.
2. Add `"comment"` (what goes wrong, what is correct, which package fixes it) and `"source"`.
3. Write the correct behaviour as an `xfail` group. Keep it general enough that any valid fix passes: prefer
   `anyOf`, `volume<` and status lists over one exact message.
4. If part of the current behaviour is already right (the setup features build, the earlier body is
   intact), add a plain group for it. That catches regressions in the setup.
5. Run `cadctl test -k <name> -v` and confirm the outcome is XFAIL (or PASS) for the reason you expect.

Opening a corpus file in the app and saving it reformats the JSON. The `expect`, `comment` and `source`
keys are kept, but it is better to edit these files as text.
