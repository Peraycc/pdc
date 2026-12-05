# Иконка «Укрепление»: каменный блок, оплетённый лианой.
from PIL import Image, ImageDraw
S=4; N=256*S
OUT=(40,24,44,255)
im=Image.new("RGBA",(N,N),(0,0,0,0)); d=ImageDraw.Draw(im)
lw=int(0.025*N)
# каменная кладка
x0,y0,x1,y1=0.14*N,0.2*N,0.86*N,0.86*N
d.rounded_rectangle([x0,y0,x1,y1],radius=int(0.05*N),fill=(150,150,160,255),outline=OUT,width=lw)
rows=4; h=(y1-y0)/rows
for r in range(rows):
    yy=y0+r*h
    if r: d.line([(x0+lw,yy),(x1-lw,yy)],fill=(96,96,108,255),width=int(lw*0.8))
    off=0 if r%2==0 else 0.5
    for k in range(4):
        xx=x0+(k+off)*(x1-x0)/3
        if x0+lw<xx<x1-lw: d.line([(xx,yy+lw/2),(xx,yy+h-lw/2)],fill=(96,96,108,255),width=int(lw*0.8))
d.rectangle([x0+lw,y0+lw,x1-lw,y0+0.05*N],fill=(186,186,196,255))
# лиана: волна через блок + листья
import math
pts=[(0.06*N+i*0.0088*N, 0.5*N+0.16*N*math.sin(i/14.0)) for i in range(101)]
d.line(pts,fill=OUT,width=int(lw*2.4)); d.line(pts,fill=(60,150,60,255),width=int(lw*1.4))
pts2=[(0.5*N+0.12*N*math.sin(i/9.0), 0.1*N+i*0.0085*N) for i in range(95)]
d.line(pts2,fill=OUT,width=int(lw*2.0)); d.line(pts2,fill=(70,165,70,255),width=int(lw*1.1))
def leaf(cx,cy,rot,s=0.075):
    L=Image.new("RGBA",(N,N),(0,0,0,0)); ld=ImageDraw.Draw(L)
    ld.ellipse([N/2-s*N,N/2-s*N*0.5,N/2+s*N,N/2+s*N*0.5],fill=(96,196,80,255),outline=OUT,width=int(lw*0.8))
    ld.line([(N/2-s*N*0.8,N/2),(N/2+s*N*0.8,N/2)],fill=(50,120,50,255),width=int(lw*0.5))
    L=L.rotate(rot,resample=Image.BICUBIC)
    im.alpha_composite(L,(int(cx-N/2),int(cy-N/2)))
for (cx,cy,rot) in [(0.2*N,0.4*N,30),(0.42*N,0.62*N,-20),(0.66*N,0.36*N,40),(0.84*N,0.55*N,-35),(0.58*N,0.2*N,70),(0.4*N,0.84*N,-60)]:
    leaf(cx,cy,rot)
im.resize((256,256),Image.LANCZOS).save("icon_fortify.png")
