import json,sys
from PIL import Image
sys.path.insert(0,'.')
import pur03
meta=pur03.main()
PPU=104
W,H=int(5*PPU),int(4.6*PPU); ox,oy=2.4*PPU,1.3*PPU
def put(canvas,img,pivot,pos):
    x=ox+pos[0]*PPU-pivot[0]*img.width; y=H-(oy+pos[1]*PPU)-(1-pivot[1])*img.height
    canvas.alpha_composite(img,(int(x),int(y)))
def orig(n):
    im=Image.open('orig/'+n+'.png').convert('RGBA'); return im.resize((im.width*2,im.height*2),Image.LANCZOS)
def mine(n):
    m=meta[n]; return Image.open('out/'+n+'.png'), (m['px'],m['py'])
def scene(face='gph_Wizard04Face_idle01',bodyn='gph_Wizard04Body',af='gph_Wizard04ArmFront',ab='gph_Wizard04ArmBack',tailf=0):
    c=Image.new('RGBA',(W,H),(120,170,220,255))
    put(c,orig('gph_wizard01Cloud'),(0.5,0.5),(0,-0.14))
    im,p=mine(ab); put(c,im,p,(-0.79,1.20))
    im,p=mine('tail_%d'%tailf); put(c,im,p,(1.13,1.01))
    im,p=mine(bodyn); put(c,im,p,(0,0))
    im,p=mine(face); put(c,im,p,(-0.16,1.83))
    im,p=mine(af); put(c,im,p,(0.54,1.10))
    put(c,orig('gph_wizard01CloudFront'),(0.5,0.5),(-0.09,-0.01))
    return c
a=scene(); b=scene('gph_wizard04Face_action','gph_Wizard04body_action','gph_Wizard04ArmFront','gph_wizard04ArmBack_action',4)
d=scene('gph_wizard04Face_cheer01','gph_Wizard04body_cheer','gph_wizard04ArmFront_cheer','gph_Wizard04ArmBack',8)
s=Image.new('RGBA',(W*3,H)); s.alpha_composite(a,(0,0)); s.alpha_composite(b,(W,0)); s.alpha_composite(d,(2*W,0)); s.save('preview.png')
faces=[k for k in meta if 'Face' in k]
fs=Image.new('RGBA',(260*len(faces),260),(120,170,220,255))
for i,k in enumerate(faces):
    im=Image.open('out/'+k+'.png'); fs.alpha_composite(im,(i*260+(260-im.width)//2,(260-im.height)//2))
fs.save('faces.png')

# ---------------- menu pictures: same size/ppu as the originals (x2 pixels) ----------------
from PIL import ImageEnhance
def compose(face='gph_Wizard04Face_idle01', k=60):
    """Scene at k px/unit (cloud + wizard), cropped to content."""
    global PPU,W,H,ox,oy
    sc=k/104.0
    Wd,Hd=int(4.4*k),int(4.6*k); oxx,oyy=2.3*k,1.15*k
    c=Image.new('RGBA',(Wd,Hd),(0,0,0,0))
    def put2(img,piv,pos,s=sc):
        img=img.resize((max(1,int(img.width*s)),max(1,int(img.height*s))),Image.LANCZOS)
        x=oxx+pos[0]*k-piv[0]*img.width; y=Hd-(oyy+pos[1]*k)-(1-piv[1])*img.height
        c.alpha_composite(img,(int(x),int(y)))
    def o(n):
        return Image.open('orig/'+n+'.png').convert('RGBA')
    put2(o('gph_wizard01Cloud'),(0.5,0.5),(0,-0.14),k/52.0)
    im,p=mine('gph_Wizard04ArmBack'); put2(im,p,(-0.79,1.20))
    im,p=mine('tail_2'); put2(im,p,(1.13,1.01))
    im,p=mine('gph_Wizard04Body'); put2(im,p,(0,0))
    im,p=mine(face); put2(im,p,(-0.16,1.83))
    im,p=mine('gph_Wizard04ArmFront'); put2(im,p,(0.54,1.10))
    put2(o('gph_wizard01CloudFront'),(0.5,0.5),(-0.09,-0.01),k/52.0)
    return c.crop(c.getbbox())
def fit(img,w,h,valign='bottom'):
    s=min(w/img.width,h/img.height); img=img.resize((int(img.width*s),int(img.height*s)),Image.LANCZOS)
    out=Image.new('RGBA',(w,h),(0,0,0,0)); x=(w-img.width)//2; y=h-img.height if valign=='bottom' else (h-img.height)//2
    out.alpha_composite(img,(x,y)); return out
menu={}
big=compose(k=150)
sleepy=compose('gph_Wizard04Face_idle02',k=150)
sleepy=ImageEnhance.Color(sleepy).enhance(0.45); sleepy=ImageEnhance.Brightness(sleepy).enhance(0.85)
for name,(w,h,ppu),img in [('gph_playerSelectWizard04Sleeping',(212,267,26),sleepy),('gph_mainMenuLocalMPWizard04',(253,322,26),big),('gph_menuChallengeItemWizard04',(110,108,26),big)]:
    fit(img,w*2,h*2).save('out/'+name+'.png'); menu[name]={'w':w*2,'h':h*2,'px':0.5,'py':0.5,'ppu':ppu*2}
c,_=pur03.head('idle01'); hc=c.save('out/_head.png')
hd=Image.open('out/_head.png'); hd=hd.crop(hd.getbbox())
fit(hd,49*2,56*2,'center').save('out/icn_gameInfoWizard04.png'); menu['icn_gameInfoWizard04']={'w':98,'h':112,'px':0.5,'py':0.5,'ppu':52}
for k,v in meta.items(): v.setdefault('ppu',104)
meta.update(menu)
json.dump(meta,open('out/meta.json','w'),indent=1)
m=Image.new('RGBA',(212*2+253*2+40,322*2),(120,170,220,255))
m.alpha_composite(Image.open('out/gph_playerSelectWizard04Sleeping.png'),(0,0)); m.alpha_composite(Image.open('out/gph_mainMenuLocalMPWizard04.png'),(212*2+20,0)); m.save('menu_prev.png')
