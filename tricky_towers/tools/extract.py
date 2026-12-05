"""Training examples from replays: for each brick of a player, the world when it appeared and where it ended up.
Output (text, 1 example = block of lines):
  E <who> <kind> <floorL> <floorR> <floorTop> <target|NaN> <px> <py> <rid> <qFinal> <xFinal> <yFinal> <lost 0/1>
  P x y x y ...      (one polygon per line: every solid part of the tower at spawn time, world coords)
  .
"""
import sys, json, math, glob, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rp import load
KIND={'RaceGameMode':'Race','SurvivalGameMode':'Survival','PuzzleGameMode':'Puzzle','TallestGameMode':'Other'}
def polys_of(R,pid,p):
    sh=R['shapes'].get(pid)
    if not sh: return []
    a=math.radians(p[2]); c,s=math.cos(a),math.sin(a); sc=p[3] if len(p)>3 else 1
    return [[(p[0]+(c*x-s*y)*sc,p[1]+(s*x+c*y)*sc) for x,y in poly] for poly in sh['polys']]
def run(files,out,who_filter):
    o=open(out,'w'); n=0
    for f in files:
        R=load(f); kind=KIND.get(R['start']['mode'],'Other'); pur=R['start']['pur']
        S={}; cur={}; spawn={}; last_lock={}; fin={}
        for e in R['events']:
            if e['ev']['type']=='finish': fin[e['ev']['who']]=e['t']
        # pass 1: per game, track current brick changes
        pending={}  # gid -> (cid, snapshot, spawn pose, target, laser)
        done=[]
        for fr in R['frames']:
            t=fr['t']
            for g in fr['g']:
                gid=g['id']; d=S.setdefault(gid,{})
                if fr.get('kf'): d.clear()
                for p in g['p']: d[p[0]]=p[1:]
                for x in g.get('x',[]): d.pop(x,None)
                c=g.get('c')
                pc=pending.get(gid)
                if pc and pc['cid']!=c:
                    # previous brick locked: settle pose 0.5 s later (resolve in pass 2)
                    pc['tlock']=t; done.append(pc); pending.pop(gid)
                if c is not None and gid not in pending and c in d:
                    sh=R['shapes'].get(c,{})
                    if not sh.get('r','').startswith('BRICK') or sh['r'].startswith('BRICK_MYSTERY'): 
                        pending[gid]={'cid':c,'skip':True}; continue
                    snap=[]
                    for pid,p in d.items():
                        if pid==c: continue
                        snap+=[(R['shapes'][pid]['r'],poly,pid) for poly in polys_of(R,pid,p)]
                    pending[gid]={'cid':c,'gid':gid,'t0':t,'snap':snap,'spawn':d[c][:],'r':sh['r'],
                                  'laser':g.get('laser'),'fin':g.get('fin'),'skip':False}
        # pass 2: final pose ~0.6 s after lock, and whether it survived 2 s
        for pc in done:
            if pc.get('skip'): continue
            if who_filter=='human' and pc['gid']==pur: continue
            if who_filter=='pur' and pc['gid']!=pur: continue
            if pc['gid'] in fin and pc['tlock']>fin[pc['gid']]-0.5: continue
            S2={}; pose=None; alive=False
            for fr in R['frames']:
                if fr['t']>pc['tlock']+2.0: break
                for g in fr['g']:
                    if g['id']!=pc['gid']: continue
                    d=S2.setdefault('d',{})
                    if fr.get('kf'): d.clear()
                    for p in g['p']: d[p[0]]=p[1:]
                    for x in g.get('x',[]): d.pop(x,None)
                if fr['t']<=pc['tlock']+0.6 and pc['cid'] in S2.get('d',{}): pose=S2['d'][pc['cid']][:]
            alive=pc['cid'] in S2.get('d',{})
            if pose is None: continue
            floor=[poly for r,poly,_ in pc['snap'] if 'Floor' in r]
            if not floor: continue
            xs=[x for poly in floor for x,y in poly]; top=max(y for poly in floor for x,y in poly)
            # platform: floor columns whose top is within 1.6 of the highest point
            plat=[]
            for poly in floor:
                py=max(y for x,y in poly)
                if py>=top-1.6: plat+= [x for x,y in poly]
            fl,fr_=min(plat),max(plat)
            tgt='NaN'
            if pc['laser'] is not None: tgt=pc['laser']-top
            elif pc['fin'] is not None: tgt=pc['fin']
            q=round(pose[2]/90)%4
            q0=round(pc['spawn'][2]/90)%4
            o.write(f"E {pc['gid']} {kind} {fl} {fr_} {top} {tgt} {pc['spawn'][0]} {pc['spawn'][1]} {pc['r']} {(q-q0)%4} {pose[0]} {pose[1]} {0 if alive else 1} {q0}\n")
            for r,poly,pid in pc['snap']:
                o.write(('F ' if 'Floor' in r else 'P ')+str(pid)+' '+' '.join(f'{x:.3f} {y:.3f}' for x,y in poly)+'\n')
            o.write('.\n'); n+=1
    print(out,n,'examples')
if __name__ == "__main__":
    D = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("TRICKY_GAME_DIR", "."), "BepInEx", "pur_replays")
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "."
    files = sorted(glob.glob(os.path.join(D, "*.jsonl")))
    run(files, os.path.join(out_dir, "human.txt"), "human")
    run(files, os.path.join(out_dir, "pur.txt"), "pur")
