import sys, json, math
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rp import load
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
from matplotlib.patches import Polygon
COL={'BRICK_I':'#4fc3f7','BRICK_O':'#ffd54f','BRICK_T':'#ba68c8','BRICK_L':'#ff9800','BRICK_J':'#5c6bc0','BRICK_S':'#66bb6a','BRICK_Z':'#ef5350'}
def state_at(R,T):
    S={};G={}
    for f in R['frames']:
        if f['t']>T: break
        for g in f['g']:
            d=S.setdefault(g['id'],{})
            if f.get('kf'): d.clear()
            for p in g['p']: d[p[0]]=p[1:]
            for x in g.get('x',[]): d.pop(x,None)
            G[g['id']]=g
    return S,G
def render(f,T,out,ylim=None,order=None):
    R=load(f); S,G=state_at(R,T); ids=order or sorted(S)
    fig,axs=plt.subplots(1,len(ids),figsize=(6*len(ids),8))
    if len(ids)==1: axs=[axs]
    for ax,gid in zip(axs,ids):
        cx=None
        for pid,p in S[gid].items():
            sh=R['shapes'].get(pid); 
            if not sh: continue
            a=math.radians(p[2]); c,s=math.cos(a),math.sin(a); sc=p[3] if len(p)>3 else 1
            r=sh['r']; fl='Floor' in r
            if fl and cx is None: cx=p[0]
            for poly in sh['polys']:
                pts=[(p[0]+(c*x-s*y)*sc,p[1]+(s*x+c*y)*sc) for x,y in poly]
                ax.add_patch(Polygon(pts,closed=True,fc='#555' if fl else COL.get(r,'#aaa'),ec='k',lw=0.5))
        g=G[gid]
        if g.get('laser') is not None: ax.axhline(g['laser'],color='r')
        cx=cx or 0
        ax.set_xlim(cx-11,cx+11); ax.set_ylim(*(ylim or (-24,8))); ax.set_aspect('equal'); ax.set_title(f"{gid}{' (Pur)' if gid==R['start']['pur'] else ''} t={T}")
        ax.set_xticks(range(int(cx-11),int(cx+12))); ax.grid(alpha=0.3)
    plt.tight_layout(); plt.savefig(out,dpi=60); plt.close()
if __name__=='__main__':
    render(sys.argv[1],float(sys.argv[2]),sys.argv[3],tuple(map(float,sys.argv[4].split(','))) if len(sys.argv)>4 else None)
