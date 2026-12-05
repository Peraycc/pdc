# Фугасная пушка 2×4, снаряд-фугас, блок КАЗ 3×2, иконки КАЗ и «помехи» (ЭМИ).
from PIL import Image, ImageDraw
import math
S=4; U=128*S
OUT=(40,24,44,255)
lw=int(0.06*U)

def finish(im,W,H,name):
    im.resize((W//S,H//S),Image.LANCZOS).save(name)

# ---------- фугасная пушка 2×4: оливковый ствол с красными кольцами и жёлто-чёрной полосой ----------
W,H=2*U,4*U
im=Image.new("RGBA",(W,H),(0,0,0,0)); d=ImageDraw.Draw(im)
cx=W/2
OL=(86,98,58,255); OL_L=(132,146,92,255); OL_D=(58,66,38,255); RED=(196,52,40,255)
yb,yt=H-0.62*U,0.42*U; bw0,bw1=0.9*U,0.66*U
d.ellipse([cx-0.26*U,H-0.5*U,cx+0.26*U,H-lw/2],fill=OL_D,outline=OUT,width=lw)
d.ellipse([cx-bw0,yb-0.55*U,cx+bw0,yb+0.55*U],fill=OL,outline=OUT,width=lw)
d.polygon([(cx-bw0,yb),(cx+bw0,yb),(cx+bw1,yt),(cx-bw1,yt)],fill=OL,outline=OUT,width=lw)
d.rectangle([cx-bw0+lw,yb-0.5*U,cx+bw0-lw,yb],fill=OL)
for sx in (-1,1): d.line([(cx+sx*(bw0-lw/2),yb-0.45*U),(cx+sx*(bw0-lw/2),yb)],fill=OUT,width=lw)
d.polygon([(cx-bw0*0.62,yb),(cx-bw0*0.36,yb),(cx-bw1*0.3,yt+lw),(cx-bw1*0.56,yt+lw)],fill=OL_L)
d.polygon([(cx+bw0*0.55,yb),(cx+bw0-lw*1.2,yb),(cx+bw1-lw*1.2,yt+lw),(cx+bw1*0.55,yt+lw)],fill=OL_D)
# жёлто-чёрная полоса «опасно» в середине
t0,t1=0.36,0.56
y0=yb+(yt-yb)*t0; y1=yb+(yt-yb)*t1
hw0=bw0+(bw1-bw0)*t0; hw1=bw0+(bw1-bw0)*t1
band=Image.new("RGBA",(W,H),(0,0,0,0)); bd=ImageDraw.Draw(band)
bd.polygon([(cx-hw0,y0),(cx+hw0,y0),(cx+hw1,y1),(cx-hw1,y1)],fill=(236,196,40,255))
st=Image.new("RGBA",(W,H),(0,0,0,0)); sd=ImageDraw.Draw(st)
for k in range(-12,12):
    x=k*0.34*U; sd.polygon([(x,y1),(x+0.17*U,y1),(x+0.17*U+(y1-y0),y0),(x+(y1-y0),y0)],fill=(30,26,28,255))
mask=band.split()[3]; stripes=Image.composite(st,Image.new("RGBA",(W,H),(0,0,0,0)),mask)
im.alpha_composite(band); im.alpha_composite(stripes)
d=ImageDraw.Draw(im)
d.line([(cx-hw0,y0),(cx+hw0,y0)],fill=OUT,width=int(lw*0.7)); d.line([(cx-hw1,y1),(cx+hw1,y1)],fill=OUT,width=int(lw*0.7))
for t in (0.12,0.74):
    y=yb+(yt-yb)*t; hw=bw0+(bw1-bw0)*t+0.07*U
    d.rounded_rectangle([cx-hw,y-0.09*U,cx+hw,y+0.09*U],radius=int(0.05*U),fill=RED,outline=OUT,width=int(lw*0.7))
yc=yb+(yt-yb)*0.24
for sx in (-1,1):
    x0=cx+sx*(bw0+(bw1-bw0)*0.24)
    d.rounded_rectangle([min(x0,x0+sx*0.16*U),yc-0.14*U,max(x0,x0+sx*0.16*U),yc+0.14*U],radius=int(0.05*U),fill=OL_D,outline=OUT,width=int(lw*0.8))
# дульный тормоз
d.rounded_rectangle([cx-0.8*U,lw/2+0.02*U,cx+0.8*U,0.5*U],radius=int(0.08*U),fill=OL_D,outline=OUT,width=lw)
for sx in (-1,1):
    for k in range(2): d.rectangle([cx+sx*0.8*U-(0.1*U if sx>0 else 0),0.12*U+k*0.18*U,cx+sx*0.8*U+(0 if sx>0 else 0.1*U),0.2*U+k*0.18*U],fill=(16,14,18,255))
d.rounded_rectangle([cx-0.86*U,0.38*U,cx+0.86*U,0.56*U],radius=int(0.06*U),fill=RED,outline=OUT,width=int(lw*0.7))
d.ellipse([cx-0.5*U,0.1*U,cx+0.5*U,0.36*U],fill=(12,10,14,255))
d.ellipse([cx+0.3*U,yb+0.05*U,cx+0.46*U,yb+0.21*U],fill=OL_D)
d.line([(cx+0.38*U,yb+0.12*U),(cx+0.62*U,yb+0.34*U)],fill=(60,40,30,255),width=int(0.06*U))
finish(im,W,H,"he_cannon.png")

# ---------- снаряд-фугас (смотрит вверх), 64×128 ----------
W,H=64*S,128*S
im=Image.new("RGBA",(W,H),(0,0,0,0)); d=ImageDraw.Draw(im)
w=lw*0.6
d.rounded_rectangle([0.12*W,0.36*H,0.88*W,0.96*H],radius=int(0.08*W),fill=(86,98,58,255),outline=OUT,width=int(w))
d.pieslice([0.12*W,0.02*H,0.88*W,0.72*H],180,360,fill=(196,52,40,255),outline=OUT,width=int(w))
d.rectangle([0.12*W+w,0.36*H,0.88*W-w,0.38*H],fill=(196,52,40,255))
d.rectangle([0.12*W,0.62*H,0.88*W,0.72*H],fill=(236,196,40,255),outline=OUT,width=int(w*0.7))
d.rectangle([0.08*W,0.86*H,0.92*W,0.97*H],fill=(176,120,50,255),outline=OUT,width=int(w*0.7))
d.rectangle([0.3*W,0.42*H,0.4*W,0.6*H],fill=(132,146,92,255))
finish(im,W,H,"shell.png")

# ---------- КАЗ 3×2: бронекорпус, две пусковые с боков, радар по центру ----------
W,H=3*U,2*U
im=Image.new("RGBA",(W,H),(0,0,0,0)); d=ImageDraw.Draw(im)
STEEL=(92,104,118,255); STEEL_L=(140,154,170,255); STEEL_D=(60,68,80,255); GRN=(80,220,140,255)
d.rounded_rectangle([lw/2,0.7*U,W-lw/2,H-lw/2],radius=int(0.14*U),fill=STEEL,outline=OUT,width=lw)
d.rectangle([lw*1.5,0.82*U,W-lw*1.5,0.92*U],fill=STEEL_L)
d.rectangle([lw*1.5,H-0.24*U,W-lw*1.5,H-lw*1.5],fill=STEEL_D)
for x in (0.35,1.0,2.0,2.65):
    d.ellipse([x*U-0.06*U,1.55*U,x*U+0.06*U,1.67*U],fill=STEEL_D)
# пусковые блоки
for sx in (0.12,2.28):
    d.rounded_rectangle([sx*U,0.22*U,sx*U+0.6*U,0.86*U],radius=int(0.06*U),fill=STEEL_D,outline=OUT,width=int(lw*0.8))
    for k in range(3):
        for j in range(2):
            cx0=sx*U+0.15*U+j*0.3*U; cy0=0.34*U+k*0.19*U
            d.ellipse([cx0-0.08*U,cy0-0.07*U,cx0+0.08*U,cy0+0.07*U],fill=(20,18,24,255))
# радар
d.rectangle([1.42*U,0.4*U,1.58*U,0.78*U],fill=STEEL_D,outline=OUT,width=int(lw*0.6))
d.chord([0.95*U,0.02*U,2.05*U,0.62*U],0,180,fill=STEEL_L,outline=OUT,width=int(lw*0.8))
d.line([(1.5*U,0.32*U),(1.5*U,0.12*U)],fill=OUT,width=int(lw*0.6))
d.ellipse([1.43*U,0.06*U,1.57*U,0.2*U],fill=GRN,outline=OUT,width=int(lw*0.4))
# надпись-индикатор
d.rounded_rectangle([1.05*U,1.05*U,1.95*U,1.45*U],radius=int(0.06*U),fill=(24,30,30,255),outline=OUT,width=int(lw*0.6))
for k in range(4):
    d.rectangle([1.13*U+k*0.2*U,1.15*U,1.27*U+k*0.2*U,1.35*U],fill=GRN if k<3 else (40,90,60,255))
finish(im,W,H,"kaz.png")

# ---------- иконки 256×256 ----------
ic=Image.new("RGBA",(256,256),(0,0,0,0))
k=Image.open("kaz.png").resize((216,144),Image.LANCZOS)
d=ImageDraw.Draw(ic)
d.arc([8,8,248,248],200,340,fill=(80,220,140,255),width=10)
d.arc([36,36,220,220],205,335,fill=(80,220,140,180),width=7)
ic.alpha_composite(k,(20,100))
ic.save("icon_kaz.png")

ic=Image.new("RGBA",(256,256),(0,0,0,0)); d=ImageDraw.Draw(ic)
c=Image.open("cannon.png").resize((90,180),Image.LANCZOS).rotate(-20,expand=True,resample=Image.BICUBIC)
c=Image.eval(c.convert("RGBA"),lambda v:v)
ic.alpha_composite(c,(70,40))
# молнии-помехи
def bolt(pts,col,w):
    d.line(pts,fill=OUT,width=w+8,joint="curve"); d.line(pts,fill=col,width=w,joint="curve")
bolt([(30,40),(80,90),(55,105),(115,160)],(120,200,255,255),10)
bolt([(225,60),(180,110),(205,125),(150,190)],(120,200,255,255),10)
d.line([(40,220),(216,40)],fill=OUT,width=26); d.line([(40,220),(216,40)],fill=(220,60,60,255),width=16)
ic.save("icon_emp.png")

pv=Image.new("RGBA",(900,560),(90,140,200,255))
pv.alpha_composite(Image.open("he_cannon.png"),(10,20)); pv.alpha_composite(Image.open("shell.png"),(290,40))
pv.alpha_composite(Image.open("kaz.png"),(380,20)); pv.alpha_composite(Image.open("icon_kaz.png"),(390,300)); pv.alpha_composite(Image.open("icon_emp.png"),(640,300))
pv.save("/tmp/artwork/machines_prev.png")

# ---------- ракета-перехватчик КАЗ (смотрит вверх), 32×96 ----------
W,H=32*S,96*S
im=Image.new("RGBA",(W,H),(0,0,0,0)); d=ImageDraw.Draw(im)
w=int(lw*0.35)
d.polygon([(0.05*W,0.98*H),(0.3*W,0.78*H),(0.3*W,0.98*H)],fill=(80,220,140,255),outline=OUT)
d.polygon([(0.95*W,0.98*H),(0.7*W,0.78*H),(0.7*W,0.98*H)],fill=(80,220,140,255),outline=OUT)
d.rounded_rectangle([0.28*W,0.2*H,0.72*W,0.98*H],radius=int(0.1*W),fill=(220,226,232,255),outline=OUT,width=w)
d.pieslice([0.28*W,0.02*H,0.72*W,0.4*H],180,360,fill=(80,220,140,255),outline=OUT,width=w)
d.rectangle([0.28*W+w,0.2*H,0.72*W-w,0.22*H],fill=(80,220,140,255))
finish(im,W,H,"missile.png")
