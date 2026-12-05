"""Pur 03 as a Tricky Towers wizard (replaces wizard 4). Sprites at 104 px/unit (2x the game's 52)."""
import math, os, json
from PIL import Image, ImageDraw, ImageFont

PPU = 104          # output pixels per unit
SS = 3             # supersample
R = PPU * SS
OUT = (40, 24, 44, 255)
LW = 0.055         # outline width, units
WHITE, WSHADE, WHI = (236, 234, 230, 255), (198, 196, 194, 255), (252, 252, 250, 255)
GREY, GDARK = (214, 214, 210, 255), (168, 168, 166, 255)
ORANGE = (236, 122, 52, 255)
SCR, SCR2, INK = (166, 220, 158, 255), (196, 238, 186, 255), (28, 70, 40, 255)
NOTE, NOTEL = (238, 204, 112, 255), (70, 46, 30, 255)
BLACK, BLACK2 = (58, 58, 64, 255), (88, 88, 96, 255)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


class C:
    """Canvas in units, y up. Bounds (x0,y0,x1,y1) relative to the sprite pivot."""
    def __init__(self, x0, y0, x1, y1):
        self.b = (x0, y0, x1, y1)
        self.w, self.h = int(round((x1 - x0) * R)), int(round((y1 - y0) * R))
        self.im = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def p(self, x, y):
        return ((x - self.b[0]) * R, (self.b[3] - y) * R)

    def pts(self, pts):
        return [self.p(x, y) for x, y in pts]

    def poly(self, pts, fill, outline=True, lw=LW):
        q = self.pts(pts)
        if outline:
            self.d.polygon(q, fill=OUT)
            self.d.line(q + [q[0]], fill=OUT, width=int(lw * 2 * R), joint="curve")
            for x, y in q: self.circ_px(x, y, lw * R, OUT)
        self.d.polygon(q, fill=fill)

    def circ_px(self, x, y, r, col):
        self.d.ellipse([x - r, y - r, x + r, y + r], fill=col)

    def rrect(self, x0, y0, x1, y1, rad, fill, outline=True, lw=LW):
        a, b = self.p(x0, y1), self.p(x1, y0)
        if outline:
            e = lw * R
            self.d.rounded_rectangle([a[0] - e, a[1] - e, b[0] + e, b[1] + e], radius=rad * R + e, fill=OUT)
        self.d.rounded_rectangle([a[0], a[1], b[0], b[1]], radius=rad * R, fill=fill)

    def ell(self, cx, cy, rx, ry, fill, outline=True, lw=LW):
        a, b = self.p(cx - rx, cy + ry), self.p(cx + rx, cy - ry)
        if outline:
            e = lw * R
            self.d.ellipse([a[0] - e, a[1] - e, b[0] + e, b[1] + e], fill=OUT)
        self.d.ellipse([a[0], a[1], b[0], b[1]], fill=fill)

    def line(self, pts, col, w, outline=False, lw=LW):
        q = self.pts(pts)
        if outline:
            self.d.line(q, fill=OUT, width=int((w + 2 * lw) * R), joint="curve")
            for x, y in (q[0], q[-1]): self.circ_px(x, y, (w / 2 + lw) * R, OUT)
        self.d.line(q, fill=col, width=max(1, int(w * R)), joint="curve")
        for x, y in (q[0], q[-1]): self.circ_px(x, y, w / 2 * R, col)

    def arc(self, cx, cy, rx, ry, a0, a1, col, w, n=24):
        pts = [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / n)), cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]
        self.line(pts, col, w)

    def text(self, x, y, s, size, col):
        f = ImageFont.truetype(FONT, int(size * R))
        px, py = self.p(x, y)
        self.d.text((px, py), s, font=f, fill=col, anchor="mm")

    def clip_to(self, mask_fn):
        """Return a sub-drawing context limited by a mask drawn by mask_fn(ImageDraw, C)."""
        return Clip(self, mask_fn)

    def save(self, path, rot=0.0):
        im = self.im
        if rot:
            # rotate about the pivot (0,0)
            px, py = self.p(0, 0)
            im = im.rotate(rot, resample=Image.BICUBIC, center=(px, py), expand=False)
        im = im.resize((max(1, self.w // SS), max(1, self.h // SS)), Image.LANCZOS)
        im.save(path)
        x0, y0, x1, y1 = self.b
        return {"w": im.width, "h": im.height, "px": -x0 / (x1 - x0), "py": -y0 / (y1 - y0)}


class Clip:
    def __init__(self, base, mask_fn):
        self.base = base
        self.layer = C(*base.b)
        self.mask = Image.new("L", (base.w, base.h), 0)
        mask_fn(ImageDraw.Draw(self.mask), base)

    def __enter__(self): return self.layer

    def __exit__(self, *a):
        self.base.im.paste(self.layer.im, (0, 0), Image.composite(self.layer.im, Image.new("RGBA", self.layer.im.size), self.mask).split()[3])


# ---------------------------------------------------------------- head

def screen_face(c, expr):
    """Expression in dark green line art on the screen (center 0,-0.05)."""
    ex, ey = 0.25, 0.0
    w = 0.045

    def eye_open(x, flip, small=False, half=False):
        rx, ry = (0.10, 0.12) if small else (0.13, 0.155)
        # almond outline with cat lashes
        c.ell(x, ey, rx, ry, SCR2, outline=False)
        c.arc(x, ey, rx, ry, 0, 360, INK, w)
        # pupil
        pr = 0.035 if small else 0.05
        c.ell(x + 0.01 * flip, ey - 0.01, pr, ry * 0.75 if not small else 0.05, INK, outline=False)
        # lashes at the outer corner
        c.line([(x + rx * flip, ey + 0.02), (x + (rx + 0.08) * flip, ey + 0.08)], INK, w * 0.9)
        c.line([(x + rx * flip, ey - 0.03), (x + (rx + 0.08) * flip, ey - 0.04)], INK, w * 0.9)
        if half:  # heavy lid
            c.d.rectangle([*c.p(x - rx - 0.02, ey + ry + 0.02), *c.p(x + rx + 0.02, ey + 0.03)], fill=SCR)
            c.line([(x - rx, ey + 0.03), (x + rx, ey + 0.03)], INK, w)

    def eye_closed(x, happy=True):
        if happy: c.arc(x, ey - 0.05, 0.12, 0.10, 20, 160, INK, w)      # ^
        else: c.arc(x, ey + 0.04, 0.12, 0.07, 200, 340, INK, w)         # ‿

    def eye_squeeze(x, flip):
        c.line([(x + 0.11 * flip, ey + 0.08), (x - 0.09 * flip, ey), (x + 0.11 * flip, ey - 0.08)], INK, w)

    def brow(x, flip, angle=0.0, y=0.24):
        a = math.radians(angle) * flip
        c.line([(x - 0.11 * math.cos(a), y - 0.11 * math.sin(a)), (x + 0.11 * math.cos(a), y + 0.11 * math.sin(a))], INK, w * 0.9)

    def mouth_cat(y=-0.27):
        c.arc(-0.055, y, 0.055, 0.05, 200, 340, INK, w)
        c.arc(0.055, y, 0.055, 0.05, 200, 340, INK, w)

    def mouth_open(y=-0.27, rx=0.13, ry=0.10, smile=True):
        if smile:
            pts = [(-rx, y + 0.03)] + [(rx * math.cos(math.radians(a)), y + 0.03 - ry * 1.6 * math.sin(math.radians(a))) for a in range(0, 181, 15)][::-1]
            pts = [(rx * math.cos(math.radians(a)), y + 0.03 - ry * 1.6 * math.sin(math.radians(a))) for a in range(0, 181, 10)]
            c.d.polygon(c.pts(pts), fill=INK)
            c.ell(0, y - ry * 0.8, rx * 0.45, ry * 0.4, (80, 140, 90, 255), outline=False)
        else:
            c.ell(0, y - 0.03, rx * 0.8, ry, INK, outline=False)
            c.ell(0, y - 0.03 - ry * 0.45, rx * 0.4, ry * 0.35, (80, 140, 90, 255), outline=False)

    def mouth_grin(y=-0.27):
        c.d.rounded_rectangle([*c.p(-0.15, y + 0.06), *c.p(0.15, y - 0.08)], radius=0.04 * R, fill=INK)
        c.d.rectangle([*c.p(-0.11, y + 0.03), *c.p(0.11, y - 0.05)], fill=SCR2)
        c.line([(-0.11, y - 0.01), (0.11, y - 0.01)], INK, w * 0.7)

    if expr == "idle01":
        eye_open(-ex, -1); eye_open(ex, 1); brow(-ex, -1, -8); brow(ex, 1, -8); mouth_cat()
    elif expr == "idle02":
        eye_closed(-ex, False); eye_closed(ex, False); brow(-ex, -1, -8); brow(ex, 1, -8); mouth_cat()
    elif expr == "action":
        eye_open(-ex, -1, half=True); eye_open(ex, 1, half=True); brow(-ex, -1, 22, 0.17); brow(ex, 1, 22, 0.17); mouth_open(smile=False, rx=0.15, ry=0.11)
    elif expr == "cheer01":
        eye_open(-ex, -1); eye_open(ex, 1); brow(-ex, -1, -14, 0.27); brow(ex, 1, -14, 0.27); mouth_open()
    elif expr == "cheer02":
        eye_closed(-ex); eye_closed(ex); brow(-ex, -1, -14, 0.27); brow(ex, 1, -14, 0.27); mouth_open()
    elif expr == "laugh":
        eye_closed(-ex); eye_closed(ex); mouth_open(rx=0.16, ry=0.12)
    elif expr == "preAction":
        eye_open(-ex, -1); eye_closed(ex); brow(-ex, -1, -10); mouth_open(rx=0.12, ry=0.09)
    elif expr == "preCast":
        eye_squeeze(-ex, -1); eye_squeeze(ex, 1); mouth_grin()
    elif expr == "startle01":
        eye_open(-ex, -1, small=True); eye_open(ex, 1, small=True); brow(-ex, -1, -20, 0.28); brow(ex, 1, -20, 0.28); mouth_open(smile=False, rx=0.10, ry=0.09)
    elif expr == "startle02":
        eye_squeeze(-ex, -1); eye_squeeze(ex, 1); mouth_open(smile=False, rx=0.10, ry=0.09)


def stripes(c, x0, y0, x1, y1):
    y = y1
    k = 0
    while y > y0:
        if k % 2 == 0:
            c.d.rectangle([*c.p(x0, y), *c.p(x1, max(y0, y - 0.035))], fill=SCR2)
        y -= 0.035
        k += 1


def ear(c, side):
    s = side
    # rounded triangle, a bit outward
    if s < 0: pts = [(-0.60, 0.36), (-0.50, 0.88), (-0.14, 0.40)]
    else:     pts = [(0.10, 0.40), (0.46, 0.88), (0.56, 0.36)]
    def rounded(pts, r):
        out = []
        n = len(pts)
        for i in range(n):
            p0, p1, p2 = pts[i - 1], pts[i], pts[(i + 1) % n]
            for t in range(0, 11):
                t /= 10.0
                a = (p1[0] + (p0[0] - p1[0]) * r, p1[1] + (p0[1] - p1[1]) * r)
                b = (p1[0] + (p2[0] - p1[0]) * r, p1[1] + (p2[1] - p1[1]) * r)
                x = (1 - t) ** 2 * a[0] + 2 * (1 - t) * t * p1[0] + t * t * b[0]
                y = (1 - t) ** 2 * a[1] + 2 * (1 - t) * t * p1[1] + t * t * b[1]
                out.append((x, y))
        return out
    outer = rounded(pts, 0.28)
    c.poly(outer, GREY)
    cx = sum(x for x, _ in pts) / 3; cy = sum(y for _, y in pts) / 3
    inner = [(cx + (x - cx) * 0.62, cy + (y - cy) * 0.62 - 0.01) for x, y in rounded(pts, 0.32)]
    c.d.polygon(c.pts(inner), fill=SCR)
    m = Image.new("L", (c.w, c.h), 0)
    ImageDraw.Draw(m).polygon(c.pts(inner), fill=255)
    lay = Image.new("RGBA", (c.w, c.h), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lay)
    y = 0.9
    k = 0
    while y > 0.3:
        if k % 2 == 0: ld.rectangle([*c.p(-1, y), *c.p(1, y - 0.035)], fill=SCR2)
        y -= 0.035; k += 1
    c.im.paste(lay, (0, 0), Image.composite(lay, Image.new("RGBA", lay.size), m).split()[3])


def sticky(c, cx, cy, ang, side):
    w, h = 0.36, 0.30
    a = math.radians(ang)
    def rot(x, y): return (cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a))
    pts = [rot(-w / 2, -h / 2), rot(w / 2, -h / 2), rot(w / 2, h / 2), rot(-w / 2, h / 2)]
    c.poly(pts, NOTE, lw=LW * 0.8)
    for i, dy in enumerate((0.07, 0.0, -0.07)):
        x0, x1 = (-0.12, 0.12)
        c.line([rot(x0 * side * -1, dy + 0.01 * i), rot(0.0, dy + 0.02), rot(x1 * side * -1 * -1 * -1, dy - 0.015)], NOTEL, 0.022)


def head(expr, rot=0.0):
    c = C(-1.15, -1.15, 1.15, 1.15)
    ear(c, -1); ear(c, 1)
    # monitor body: depth strip, frame, screen
    c.rrect(-0.66, -0.60, 0.66, 0.46, 0.13, GDARK)
    c.rrect(-0.66, -0.55, 0.62, 0.46, 0.13, GREY, outline=False)
    c.rrect(-0.55, -0.45, 0.51, 0.36, 0.07, SCR, lw=0.03)
    stripes(c, -0.53, -0.43, 0.49, 0.34)
    # glare
    c.line([(-0.46, 0.28), (-0.30, 0.28)], (230, 250, 225, 255), 0.03)
    # side knob
    c.ell(0.66, 0.12, 0.05, 0.08, ORANGE, lw=0.03)
    # face on screen (center shifted onto the screen)
    sub = C(*c.b)
    screen_face(_Shift(sub, -0.02, -0.03), expr)
    m = Image.new("L", (c.w, c.h), 0)
    ImageDraw.Draw(m).rounded_rectangle([*c.p(-0.53, 0.34), *c.p(0.49, -0.43)], radius=0.06 * R, fill=255)
    c.im.paste(sub.im, (0, 0), Image.composite(sub.im, Image.new("RGBA", sub.im.size), m).split()[3])
    # whisker sticky notes over the frame edges
    sticky(c, -0.66, -0.22, 8, -1)
    sticky(c, 0.66, -0.22, -8, 1)
    return c, rot


class _Shift:
    """Draw on c with an offset."""
    def __init__(self, c, dx, dy): self.c, self.dx, self.dy = c, dx, dy
    @property
    def d(self): return self.c.d
    def p(self, x, y): return self.c.p(x + self.dx, y + self.dy)
    def pts(self, pts): return [self.p(x, y) for x, y in pts]
    def ell(self, cx, cy, rx, ry, fill, outline=True, lw=LW): return C.ell(self, cx, cy, rx, ry, fill, outline, lw)
    def line(self, pts, col, w, outline=False, lw=LW): return C.line(self, pts, col, w, outline, lw)
    def arc(self, *a, **k): return C.arc(self, *a, **k)
    def circ_px(self, x, y, r, col): return self.c.circ_px(x, y, r, col)


# ---------------------------------------------------------------- body

def body(variant):
    c = C(-1.0, 0.0, 1.0, 1.75)
    # shoulder joints (dark)
    c.ell(-0.56, 0.84, 0.16, 0.16, BLACK)
    c.ell(0.52, 0.84, 0.16, 0.16, BLACK)
    # neck
    c.rrect(-0.24, 0.85, 0.0, 1.45, 0.04, BLACK)
    # hips (mostly in the cloud)
    c.poly([(-0.62, 0.12), (0.58, 0.12), (0.68, 0.40), (0.34, 0.54), (-0.38, 0.54), (-0.72, 0.40)], WHITE)
    c.poly([(-0.64, 0.40), (0.60, 0.40), (0.30, 0.51), (-0.34, 0.51)], ORANGE, outline=False)
    c.text(-0.02, 0.27, "03", 0.13, (110, 110, 112, 255))
    # waist
    c.rrect(-0.30, 0.50, 0.24, 0.62, 0.04, BLACK)
    # chest plate
    c.poly([(-0.56, 0.60), (0.52, 0.60), (0.58, 0.82), (0.28, 0.92), (-0.34, 0.92), (-0.60, 0.82)], WHITE)
    c.poly([(-0.34, 0.92), (0.28, 0.92), (0.10, 0.80), (-0.16, 0.80)], ORANGE, outline=False)
    c.d.rectangle([*c.p(0.30, 0.80), *c.p(0.52, 0.64)], fill=WSHADE)
    # neck block "PUR 03" right under the head
    c.rrect(-0.50, 0.90, 0.26, 1.26, 0.04, GREY)
    c.d.rectangle([*c.p(-0.50, 0.97), *c.p(0.26, 0.90)], fill=GDARK)
    c.text(-0.12, 1.12, "PUR 03", 0.13, (70, 70, 74, 255))
    rot = {"body": 0.0, "body_action": -7.0, "body_cheer": 4.0, "body_preAction": 6.0}[variant]
    return c, rot


# ---------------------------------------------------------------- arms

def sleeve(c, a, b, w):
    c.line([a, b], WHITE, w, outline=True)
    # orange cuff near b
    t = 0.78
    cx, cy = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
    c.ell(cx, cy, w * 0.55, w * 0.55, ORANGE, lw=0.03)


def hand(c, x, y, r=0.14):
    c.ell(x, y, r, r * 0.95, WHI)
    c.ell(x - r * 0.35, y + r * 0.25, r * 0.28, r * 0.22, (255, 255, 255, 255), outline=False)


def staff(c, a, b):
    c.line([a, b], (90, 90, 98, 255), 0.075, outline=True)
    for t in (0.2, 0.55, 0.85):
        x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        c.ell(x, y, 0.06, 0.06, ORANGE, lw=0.025)
    # glowing screen-green orb at b
    c.ell(b[0], b[1], 0.30, 0.30, (166, 220, 158, 70), outline=False)
    c.ell(b[0], b[1], 0.17, 0.17, SCR)
    c.ell(b[0] - 0.05, b[1] + 0.05, 0.06, 0.05, (230, 250, 225, 255), outline=False)


def arm_front(variant):
    if variant == "ArmFront":
        c = C(-0.4, -0.95, 0.45, 0.2)
        c.ell(0, 0, 0.13, 0.13, BLACK)
        sleeve(c, (0.0, -0.05), (0.06, -0.55), 0.26)
        hand(c, 0.07, -0.70)
    else:  # cheer: fist up
        c = C(-0.35, -0.35, 0.75, 0.85)
        sleeve(c, (0.0, 0.0), (0.30, 0.42), 0.24)
        hand(c, 0.36, 0.55, 0.15)
    return c


def arm_back(variant):
    if variant == "ArmBack":
        c = C(-1.0, -1.35, 0.55, 1.55)
        c.line([(0.0, 0.0), (0.24, -0.36)], BLACK, 0.16, outline=True)   # upper arm into the body (hidden behind it)
        c.ell(0, 0, 0.13, 0.13, BLACK)
        staff(c, (-0.52, -1.15), (-0.52, 1.25))
        sleeve(c, (0.0, 0.0), (-0.40, -0.10), 0.24)
        hand(c, -0.52, -0.12, 0.15)
    else:  # action: pointing the staff left
        c = C(-2.2, -0.65, 0.6, 0.55)
        c.line([(0.0, 0.0), (0.36, -0.34)], BLACK, 0.16, outline=True)
        c.ell(0, 0, 0.13, 0.13, BLACK)
        staff(c, (0.15, -0.02), (-1.85, 0.02))
        sleeve(c, (0.0, 0.0), (-0.45, 0.0), 0.24)
        hand(c, -0.55, 0.0, 0.15)
    return c


# ---------------------------------------------------------------- tail (cape slot)

def tail(frame, n=12):
    c = C(-1.0, -0.9, 1.0, 0.7)
    ph = 2 * math.pi * frame / n
    pts = []
    for i in range(25):
        t = i / 24
        x = -0.55 + 1.0 * t
        y = -0.45 + 0.35 * t + 0.16 * math.sin(ph + t * 3.2) * t
        pts.append((x, y))
    c.line(pts, (40, 40, 44, 255), 0.07, outline=True, lw=0.04)
    ex, ey = pts[-1]
    # plug
    c.rrect(ex - 0.02, ey - 0.08, ex + 0.16, ey + 0.08, 0.03, (40, 40, 44, 255), lw=0.03)
    c.line([(ex + 0.16, ey + 0.04), (ex + 0.27, ey + 0.04)], (150, 150, 155, 255), 0.03)
    c.line([(ex + 0.16, ey - 0.04), (ex + 0.27, ey - 0.04)], (150, 150, 155, 255), 0.03)
    return c


# ---------------------------------------------------------------- build

def main(out=None):
    if out is None:
        out = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "res", "pur03")
    os.makedirs(out, exist_ok=True)
    meta = {}
    faces = {"gph_Wizard04Face_idle01": ("idle01", 0), "gph_Wizard04Face_idle02": ("idle02", 0),
             "gph_wizard04Face_action": ("action", -16), "gph_wizard04Face_cheer01": ("cheer01", -6),
             "gph_wizard04Face_cheer02": ("cheer02", 6), "gph_wizard04Face_laugh": ("laugh", 8),
             "gph_wizard04Face_preAction": ("preAction", -8), "gph_wizard04Face_preCast": ("preCast", 10),
             "gph_wizard04Face_startle01": ("startle01", 0), "gph_wizard04Face_startle02": ("startle02", 0)}
    for name, (expr, rot) in faces.items():
        c, _ = head(expr)
        meta[name] = c.save(f"{out}/{name}.png", rot)
    for name, v in (("gph_Wizard04Body", "body"), ("gph_Wizard04body_action", "body_action"),
                    ("gph_Wizard04body_cheer", "body_cheer"), ("gph_Wizard04body_preAction", "body_preAction")):
        c, rot = body(v)
        meta[name] = c.save(f"{out}/{name}.png", rot)
    meta["gph_Wizard04ArmFront"] = arm_front("ArmFront").save(f"{out}/gph_Wizard04ArmFront.png")
    meta["gph_wizard04ArmFront_cheer"] = arm_front("cheer").save(f"{out}/gph_wizard04ArmFront_cheer.png")
    meta["gph_Wizard04ArmBack"] = arm_back("ArmBack").save(f"{out}/gph_Wizard04ArmBack.png")
    meta["gph_wizard04ArmBack_action"] = arm_back("action").save(f"{out}/gph_wizard04ArmBack_action.png")
    hat = C(-0.05, -0.05, 0.05, 0.05)
    meta["gph_Wizard04Hat"] = hat.save(f"{out}/gph_Wizard04Hat.png")
    for i in range(12):
        meta[f"tail_{i}"] = tail(i).save(f"{out}/tail_{i}.png")
    with open(f"{out}/meta.json", "w") as f:
        json.dump(meta, f, indent=1)
    return meta


if __name__ == "__main__":
    main()
