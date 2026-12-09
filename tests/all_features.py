import sys, json, time
sys.path.insert(0, '.')
from cad.model import rebuild, body_stats

def rect(id, plane, w, h, cx=0, cy=0, extra=None):
    return {"id": id, "type": "sketch", "plane": plane,
      "points": {"a": [cx-w/2, cy-h/2], "b": [cx+w/2, cy-h/2], "c": [cx+w/2, cy+h/2], "d": [cx-w/2, cy+h/2]},
      "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                   {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}] + (extra or []),
      "constraints": []}

proj = {"parameters": {"n": {"expr": "6"}}, "features": [
  rect("s1", "XY", 40, 40),
  {"id": "e1", "type": "extrude", "sketch": "s1", "distance": "20", "operation": "new"},
  {"id": "sh", "type": "shell", "faces": {"items": [{"p": [0, 0, 20], "n": [0, 0, 1]}]}, "thickness": "2"},
  # revolve: profile on XZ offset, around sketch Y axis (= world Z)
  {"id": "s2", "type": "sketch", "plane": "XZ", "points": {"a": [30, 0], "b": [36, 0], "c": [36, 10], "d": [30, 10]},
   "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}], "constraints": []},
  {"id": "rv", "type": "revolve", "sketch": "s2", "axis": "Y", "angle": "360", "operation": "new"},
  # circular pattern of a cylinder feature
  {"id": "cy", "type": "cylinder", "position": [33, 0, 10], "diameter": 3, "height": 5, "operation": "join"},
  {"id": "pc", "type": "pattern_circ", "features": ["cy"], "axis": "Z", "count": "n"},
  # rect pattern of holes via box cut
  {"id": "bx", "type": "box", "size": [3, 3, 30], "position": [-12, -12, -5], "operation": "cut"},
  {"id": "pr", "type": "pattern_rect", "features": ["bx"], "dir1": "X", "count1": 3, "spacing1": 12, "dir2": "Y", "count2": 3, "spacing2": 12},
  # sweep: circle profile on YZ plane swept along a path line in XY
  {"id": "s3", "type": "sketch", "plane": {"ref": "YZ", "offset": "50"}, "points": {"c": [0, 5]},
   "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 2}], "constraints": []},
  {"id": "s4", "type": "sketch", "plane": "XZ", "points": {"a": [50, 5], "b": [70, 5], "c": [70, 25], "m": [70, 5]},
   "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}], "constraints": []},
  {"id": "sw", "type": "sweep", "sketch": "s3", "path": {"sketch": "s4"}, "operation": "new"},
  # loft between two sketches
  rect("s5", {"ref": "XY", "offset": "40"}, 20, 20, 0, 0),
  {"id": "s6", "type": "sketch", "plane": {"ref": "XY", "offset": "60"}, "points": {"c": [0, 0]},
   "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 6}], "constraints": []},
  {"id": "lf", "type": "loft", "sections": [{"sketch": "s5"}, {"sketch": "s6"}], "operation": "new"},
  {"id": "mi", "type": "mirror", "bodies": ["lf"], "plane": {"ref": "XY", "offset": "70"}, "join": False},
  {"id": "pl", "type": "plane", "base": "XY", "offset": "100"},
  {"id": "s7", "type": "sketch", "plane": {"ref": "plane", "id": "pl"}, "points": {"c": [0, 0]},
   "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 5}], "constraints": [{"type": "radius", "e": "c1", "value": "5"}]},
  {"id": "e7", "type": "extrude", "sketch": "s7", "distance": "10", "operation": "new"},
  {"id": "mv", "type": "move", "bodies": ["e7"], "translate": [0, 0, 5], "rotate": {"axis": "X", "angle": "0"}},
  {"id": "th", "type": "thread", "diameter": 10, "pitch": 1.5, "length": 10, "position": [0, 0, 105], "operation": "new"},
  {"id": "cb", "type": "combine", "target": "e7", "tools": ["th"], "operation": "join"},
  {"id": "sc", "type": "script", "code": "result = cq.Workplane('XY').center(80,0).polygon(P['n'], 20).extrude(8).edges('|Z').fillet(1)", "operation": "new"},
  {"id": "sp", "type": "sphere", "diameter": 10, "position": [80, 0, 8], "operation": "cut"},
  {"id": "rm", "type": "remove", "bodies": ["sw"]},
]}
t = time.time()
state, st, vals, perr = rebuild(proj)
print("time", round(time.time() - t, 2))
for s in st:
    print(f"{s['id']:4} {s['status']:8} {s.get('message','')}")
    if s.get('trace'): print(s['trace'])
for b in state.bodies:
    s = body_stats(b['shape'])
    print(b['id'], [round(v, 2) for v in s['size']], round(s['volume'], 1), 'valid', s['valid'], 'solids', s['solids'])
