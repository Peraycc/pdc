from PIL import Image, ImageDraw, ImageFont
import math
S=4; U=128*S                      # px per unit (supersampled)
W,H=2*U,4*U
OUT=(40,24,44,255)
im=Image.new("RGBA",(W,H),(0,0,0,0)); d=ImageDraw.Draw(im)
def R(x0,y0,x1,y1,**k): d.rounded_rectangle([x0*U/128*S/S*1.0 if False else x0,y0,x1,y1],**k)
lw=int(0.06*U)
# только ствол, без короба: заполняет 2×4 почти целиком
cx=W/2
IRON=(52,52,60,255); IRON_L=(96,96,108,255); IRON_D=(34,34,40,255); GOLD=(214,170,64,255)
yb, yt = H-0.62*U, 0.42*U          # тело ствола
bw0, bw1 = 0.9*U, 0.7*U             # полуширина внизу/вверху
# казённая часть: полукруг + шишка-винград
d.ellipse([cx-0.26*U,H-0.5*U,cx+0.26*U,H-lw/2],fill=IRON,outline=OUT,width=lw)
d.rectangle([cx-0.12*U,H-0.62*U,cx+0.12*U,H-0.42*U],fill=IRON)
d.ellipse([cx-bw0,yb-0.55*U,cx+bw0,yb+0.55*U],fill=IRON,outline=OUT,width=lw)
# тело
d.polygon([(cx-bw0,yb),(cx+bw0,yb),(cx+bw1,yt),(cx-bw1,yt)],fill=IRON,outline=OUT,width=lw)
d.rectangle([cx-bw0+lw,yb-0.5*U,cx+bw0-lw,yb],fill=IRON)
d.line([(cx-bw0+lw//2,yb-0.45*U),(cx-bw0+lw//2,yb)],fill=OUT,width=lw)
d.line([(cx+bw0-lw//2,yb-0.45*U),(cx+bw0-lw//2,yb)],fill=OUT,width=lw)
# блик и тень
d.polygon([(cx-bw0*0.62,yb),(cx-bw0*0.36,yb),(cx-bw1*0.3,yt+lw),(cx-bw1*0.56,yt+lw)],fill=IRON_L)
d.polygon([(cx+bw0*0.55,yb),(cx+bw0-lw*1.2,yb),(cx+bw1-lw*1.2,yt+lw),(cx+bw1*0.55,yt+lw)],fill=IRON_D)
# кольца
for t in (0.1,0.36,0.62):
    y=yb+(yt-yb)*t; hw=bw0+(bw1-bw0)*t+0.07*U
    d.rounded_rectangle([cx-hw,y-0.09*U,cx+hw,y+0.09*U],radius=int(0.05*U),fill=GOLD,outline=OUT,width=int(lw*0.7))
# цапфы (ушки по бокам)
yc=yb+(yt-yb)*0.24
for sx in (-1,1):
    x0=cx+sx*(bw0+(bw1-bw0)*0.24)
    d.rounded_rectangle([min(x0,x0+sx*0.16*U),yc-0.14*U,max(x0,x0+sx*0.16*U),yc+0.14*U],radius=int(0.05*U),fill=IRON,outline=OUT,width=int(lw*0.8))
# дульное утолщение
d.rounded_rectangle([cx-0.86*U,lw/2+0.02*U,cx+0.86*U,0.5*U],radius=int(0.12*U),fill=IRON,outline=OUT,width=lw)
d.rounded_rectangle([cx-0.9*U,0.38*U,cx+0.9*U,0.56*U],radius=int(0.06*U),fill=GOLD,outline=OUT,width=int(lw*0.7))
# жерло
d.ellipse([cx-0.6*U,0.08*U,cx+0.6*U,0.38*U],fill=(12,10,14,255),outline=IRON_D,width=int(lw*0.6))
# запал
d.ellipse([cx+0.3*U,yb+0.05*U,cx+0.46*U,yb+0.21*U],fill=IRON_D)
d.line([(cx+0.38*U,yb+0.12*U),(cx+0.62*U,yb+0.34*U)],fill=(60,40,30,255),width=int(0.06*U))
im=im.resize((W//S,H//S),Image.LANCZOS); im.save("cannon.png")
# ball
B=64*S; b=Image.new("RGBA",(B,B),(0,0,0,0)); bd=ImageDraw.Draw(b)
bd.ellipse([lw//3,lw//3,B-lw//3,B-lw//3],fill=OUT); bd.ellipse([int(0.08*B),int(0.08*B),int(0.92*B),int(0.92*B)],fill=(46,46,54,255))
bd.ellipse([int(0.25*B),int(0.2*B),int(0.48*B),int(0.4*B)],fill=(130,130,142,255))
b=b.resize((64,64),Image.LANCZOS); b.save("ball.png")
# spell icon
ic=Image.new("RGBA",(256,256),(0,0,0,0)); c=Image.open("cannon.png").resize((110,220),Image.LANCZOS).rotate(-30,expand=True,resample=Image.BICUBIC)
ic.alpha_composite(c,((256-c.width)//2-10,(256-c.height)//2+10))
bb=Image.open("ball.png").resize((52,52),Image.LANCZOS); ic.alpha_composite(bb,(185,12)); ic.save("icon_cannon.png")
pv=Image.new("RGBA",(560,400),(90,140,200,255)); pv.alpha_composite(Image.open("cannon.png"),(20,10)); pv.alpha_composite(Image.open("ball.png"),(300,40)); pv.alpha_composite(ic,(290,130)); pv.save("cannon_prev.png")
