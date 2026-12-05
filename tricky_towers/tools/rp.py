import json,sys,math,collections
def load(f):
    R={'shapes':{},'frames':[],'events':[],'dec':[],'start':None}
    for l in open(f):
        try:o=json.loads(l)
        except: continue
        k=o['k']
        if k=='start':R['start']=o
        elif k=='shape':R['shapes'][o['id']]=o
        elif k=='f':R['frames'].append(o)
        elif k=='e':R['events'].append(o)
        elif k=='d':R['dec'].append(o)
    return R
def bricks(R):
    """per game: dict id -> info with path while current and pose after"""
    state={}   # gid -> {id:[x,y,rot,s]}
    info={}    # gid -> {id: rec}
    height={}  # gid -> [(t,h)]
    for f in R['frames']:
        t=f['t']
        for g in f['g']:
            gid=g['id']; S=state.setdefault(gid,{})
            if f.get('kf'): S.clear()
            for p in g['p']: S[p[0]]=p[1:]
            for x in g.get('x',[]): 
                S.pop(x,None)
                r=info.get(gid,{}).get(x)
                if r and r.get('gone') is None: r['gone']=t
            height.setdefault(gid,[]).append((t,g.get('h',0)))
            c=g.get('c')
            I=info.setdefault(gid,{})
            if c is not None and c in S:
                r=I.get(c)
                if r is None:
                    r=I[c]={'id':c,'r':R['shapes'].get(c,{}).get('r'),'t0':t,'path':[],'gone':None}
                r['path'].append((t,)+tuple(S[c][:3]))
                r['t1']=t
            # pose of all known bricks (last)
            for bid,r in I.items():
                if bid in S: r['last']=(t,)+tuple(S[bid][:3])
    return info,height
