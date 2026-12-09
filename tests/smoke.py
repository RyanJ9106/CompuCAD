import json, sys, time
sys.path.insert(0, '.')
from cad.model import rebuild, body_stats
from cad.tessellate import mesh_shape

proj = {
 "parameters": {"w": {"expr": "60"}, "h": {"expr": "40"}, "t": {"expr": "6"}, "hole": {"expr": "5"}},
 "features": [
  {"id": "s1", "type": "sketch", "plane": "XY",
   "points": {"a": [0,0], "b": [50,0], "c": [50,30], "d": [0,30], "e": [10,10], "q": [20,20]},
   "entities": [
     {"id": "l1", "type": "line", "p1": "a", "p2": "b"},
     {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
     {"id": "l3", "type": "line", "p1": "c", "p2": "d"},
     {"id": "l4", "type": "line", "p1": "d", "p2": "a"},
     {"id": "c1", "type": "circle", "c": "e", "r": 3}],
   "constraints": [
     {"type": "coincident", "a": "a", "b": "O"},
     {"type": "horizontal", "e": "l1"}, {"type": "horizontal", "e": "l3"},
     {"type": "vertical", "e": "l2"}, {"type": "vertical", "e": "l4"},
     {"type": "length", "e": "l1", "value": "w"}, {"type": "length", "e": "l2", "value": "h"},
     {"type": "diameter", "e": "c1", "value": "hole*2"},
     {"type": "hdistance", "a": "O", "b": "e", "value": "w/2"}, {"type": "vdistance", "a": "O", "b": "e", "value": "h/2"}
   ]},
  {"id": "e1", "type": "extrude", "sketch": "s1", "distance": "t", "operation": "new"},
  {"id": "f1", "type": "fillet", "edges": {"selector": "|Z"}, "radius": 4},
  {"id": "s2", "type": "sketch", "plane": {"ref": "face", "point": [30, 20, 6], "normal": [0,0,1]},
   "points": {"p": [8, 8], "p2": [52, 8], "p3": [8,32], "p4": [52,32]},
   "entities": [{"id": "h1", "type": "point", "p": "p"}, {"id": "h2", "type": "point", "p": "p2"},
                {"id": "h3", "type": "point", "p": "p3"}, {"id": "h4", "type": "point", "p": "p4"}],
   "constraints": []},
  {"id": "ho", "type": "hole", "sketch": "s2", "holeType": "counterbore", "standard": {"size": "M3", "fit": "clearance"}, "extent": "through"},
  {"id": "ch", "type": "chamfer", "edges": {"selector": ">Z and |X"}, "distance": 0.8},
  {"id": "cy", "type": "cylinder", "position": [30,20,6], "diameter": 16, "height": 10, "operation": "join"},
  {"id": "sh", "type": "pattern_circ", "features": ["cy"], "axis": "Z", "count": 1},
  {"id": "th", "type": "thread", "diameter": 16, "pitch": 2, "length": 8, "position": [30,20,7.5]},
 ]}
t=time.time()
state, st, vals, perr = rebuild(proj)
print("rebuild", round(time.time()-t,2), "s")
for s in st: print(s.get('id'), s['status'], s.get('message',''), s.get('trace',''))
sk = state.sketches['s1']
print("dof", sk['solved']['dof'], "ok", sk['solved']['ok'], "regions", [(round(r['area'],1), r['depth']) for r in sk['regions']])
for b in state.bodies:
    print(b['id'], b['name'], body_stats(b['shape']))
    t=time.time(); m = mesh_shape(b['shape']); print("mesh", round(time.time()-t,2), "faces", len(m['faces']), "edges", len(m['edges']))
t=time.time(); rebuild(proj); print("cached rebuild", round(time.time()-t,3))
