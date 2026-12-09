import sys, json; sys.path.insert(0,'.')
exec(open('tests/smoke.py').read().split('t=time.time()')[0])
from cad.model import rebuild
for i in range(1, len(proj['features'])+1):
    state, st, *_ = rebuild(proj, upto=i)
    print(proj['features'][i-1]['id'], [ (b['id'], b['shape'].isValid()) for b in state.bodies])
print(state.sketches['s1']['solved']['points'])
