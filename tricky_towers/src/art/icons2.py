from PIL import Image, ImageDraw, ImageFont
import math
OUT=(40,24,44,255); S=4; N=256*S
F="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
def new(): im=Image.new("RGBA",(N,N),(0,0,0,0)); return im, ImageDraw.Draw(im)
def heart(d,cx,cy,r,fill):
    pts=[]
    for i in range(0,360,3):
        t=math.radians(i); x=16*math.sin(t)**3; y=13*math.cos(t)-5*math.cos(2*t)-2*math.cos(3*t)-math.cos(4*t)
        pts.append((cx+x*r/16, cy-y*r/16))
    d.polygon(pts,fill=OUT); 
    inner=[(cx+(x-cx)*0.86,cy+(y-cy)*0.86) for x,y in pts]; d.polygon(inner,fill=fill)
    d.ellipse([cx-r*0.55,cy-r*0.62,cx-r*0.2,cy-r*0.3],fill=(255,255,255,170))
def plus(d,cx,cy,s,col):
    w=s*0.36
    for box in ([cx-w/2,cy-s,cx+w/2,cy+s],[cx-s,cy-w/2,cx+s,cy+w/2]):
        d.rounded_rectangle([box[0]-14,box[1]-14,box[2]+14,box[3]+14],radius=20,fill=OUT)
    for box in ([cx-w/2,cy-s,cx+w/2,cy+s],[cx-s,cy-w/2,cx+s,cy+w/2]):
        d.rounded_rectangle(box,radius=12,fill=col)
def text(d,x,y,s,size,col):
    f=ImageFont.truetype(F,size); d.text((x,y),s,font=f,fill=col,anchor="mm",stroke_width=size//7,stroke_fill=OUT)
def clover(d,cx,cy,r,col,broken=False):
    for a in (45,135,225,315):
        t=math.radians(a); x=cx+math.cos(t)*r*0.55; y=cy+math.sin(t)*r*0.55
        d.ellipse([x-r*0.5-16,y-r*0.5-16,x+r*0.5+16,y+r*0.5+16],fill=OUT)
    for a in (45,135,225,315):
        t=math.radians(a); x=cx+math.cos(t)*r*0.55; y=cy+math.sin(t)*r*0.55
        d.ellipse([x-r*0.5,y-r*0.5,x+r*0.5,y+r*0.5],fill=col)
    d.line([(cx,cy),(cx+r*0.3,cy+r*1.3)],fill=OUT,width=40); d.line([(cx,cy),(cx+r*0.3,cy+r*1.3)],fill=(60,130,50,255),width=20)
    if broken:
        d.line([(cx-r*1.1,cy-r*0.9),(cx-r*0.2,cy-r*0.1),(cx-r*0.5,cy+r*0.2),(cx+r*0.9,cy+r*1.0)],fill=OUT,width=44)
        d.line([(cx-r*1.1,cy-r*0.9),(cx-r*0.2,cy-r*0.1),(cx-r*0.5,cy+r*0.2),(cx+r*0.9,cy+r*1.0)],fill=(20,14,24,255),width=22)
def save(im,name): im.resize((256,256),Image.LANCZOS).save(name)
im,d=new(); heart(d,N*0.45,N*0.55,N*0.36,(232,52,72,255)); plus(d,N*0.78,N*0.24,N*0.13,(120,230,110,255)); save(im,"icon_survive.png")
im,d=new(); heart(d,N*0.5,N*0.52,N*0.42,(255,196,40,255)); text(d,N*0.5,N*0.5,"MAX",N//6,(255,255,255,255)); save(im,"icon_survive_full.png")
im,d=new(); heart(d,N*0.5,N*0.55,N*0.38,(150,20,40,255))
for x in (0.4,0.6):
    d.polygon([(N*(x-0.06),N*0.42),(N*(x+0.06),N*0.42),(N*x,N*0.66)],fill=OUT); d.polygon([(N*(x-0.04),N*0.43),(N*(x+0.04),N*0.43),(N*x,N*0.62)],fill=(255,255,255,255))
save(im,"icon_vampire.png")
im,d=new(); clover(d,N*0.45,N*0.45,N*0.2,(80,200,70,255)); plus(d,N*0.8,N*0.22,N*0.11,(255,214,0,255)); save(im,"icon_luck_up.png")
im,d=new(); clover(d,N*0.5,N*0.45,N*0.2,(70,90,70,255),True); save(im,"icon_luck_down.png")
pv=Image.new("RGBA",(5*260,260),(30,30,40,255))
for i,n in enumerate(["icon_survive","icon_survive_full","icon_vampire","icon_luck_up","icon_luck_down"]): pv.alpha_composite(Image.open(n+".png"),(i*260,2))
pv.save("icons2_prev.png")
