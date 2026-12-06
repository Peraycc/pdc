"""Pur 03 v2 as a Tricky Towers wizard (replaces wizard 4).

Keeps Tricky Towers cartoon style (#28182c outlines, crisp cel-shading, exact
Wizard 4 slot/anchor compatibility) while prioritizing faithful accuracy to the
original PUR 03 character design.
"""
import json
import math
import os
from PIL import Image, ImageDraw, ImageEnhance, ImageFont

PPU = 104
SS = 4
R = PPU * SS

# Tricky Towers outline & standard line widths
OUT = (40, 24, 44, 255)
LW = 0.044
LW_IN = 0.026

# Original PUR 03 palette
WHITE = (242, 242, 238, 255)
WSHADE = (208, 212, 218, 255)
WHI = (254, 254, 252, 255)
CHEST_LO = (228, 230, 234, 255)

METAL = (166, 170, 176, 255)
DARK = (66, 68, 76, 255)
DARK_HI = (94, 98, 108, 255)
DARK_SH = (46, 48, 54, 255)

ORANGE = (244, 138, 42, 255)
ORANGE_D = (212, 106, 26, 255)

SCR = (140, 228, 144, 255)
SCR2 = (176, 244, 174, 255)
SCR_SH = (112, 198, 120, 255)
INK = (34, 74, 80, 255)

NOTE = (246, 214, 110, 255)
NOTE_SH = (222, 184, 76, 255)
NOTEL = (46, 36, 28, 255)

CLOUD_FILL = (242, 246, 255, 255)
CLOUD_SHADE = (158, 165, 204, 255)

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "pur03_v2_out")
V1_RES = os.path.normpath(os.path.join(HERE, "..", "..", "res", "pur03"))


# ------------------------------------------------------------------ geometry

def bezier_quad(p0, p1, p2, n=20):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1.0 - t
        pts.append((
            u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
            u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1],
        ))
    return pts


def bezier_cubic(p0, p1, p2, p3, n=28):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1.0 - t
        pts.append((
            u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0],
            u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1],
        ))
    return pts


def rot_pt(pt, cx, cy, deg):
    a = math.radians(deg)
    ca, sa = math.cos(a), math.sin(a)
    dx, dy = pt[0] - cx, pt[1] - cy
    return (cx + dx * ca - dy * sa, cy + dx * sa + dy * ca)


def _rounded_poly(pts, r=0.22, steps=8):
    out = []
    n = len(pts)
    for i in range(n):
        p0, p1, p2 = pts[i - 1], pts[i], pts[(i + 1) % n]
        a = (p1[0] + (p0[0] - p1[0]) * r, p1[1] + (p0[1] - p1[1]) * r)
        b = (p1[0] + (p2[0] - p1[0]) * r, p1[1] + (p2[1] - p1[1]) * r)
        out.extend(bezier_quad(a, p1, b, n=steps))
    return out


# ------------------------------------------------------------------ canvas

class C:
    """Supersampled unit canvas (y up) with bounds (x0, y0, x1, y1) around pivot (0, 0)."""

    def __init__(self, x0, y0, x1, y1):
        self.b = (x0, y0, x1, y1)
        self.w = int(round((x1 - x0) * R))
        self.h = int(round((y1 - y0) * R))
        self.im = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def p(self, x, y):
        return ((x - self.b[0]) * R, (self.b[3] - y) * R)

    def pts(self, pts):
        return [self.p(x, y) for x, y in pts]

    def circ_px(self, x, y, r, col):
        self.d.ellipse([x - r, y - r, x + r, y + r], fill=col)

    def poly(self, pts, fill, outline=True, lw=LW):
        q = self.pts(pts)
        if outline:
            self.d.polygon(q, fill=OUT)
            self.d.line(q + [q[0]], fill=OUT, width=max(1, int(round(lw * 2 * R))), joint="curve")
            for x, y in q:
                self.circ_px(x, y, lw * R, OUT)
        self.d.polygon(q, fill=fill)

    def rrect(self, x0, y0, x1, y1, rad, fill, outline=True, lw=LW):
        a, b = self.p(x0, y1), self.p(x1, y0)
        if outline:
            e = lw * R
            self.d.rounded_rectangle(
                [a[0] - e, a[1] - e, b[0] + e, b[1] + e],
                radius=rad * R + e,
                fill=OUT,
            )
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
            self.d.line(q, fill=OUT, width=max(1, int(round((w + 2 * lw) * R))), joint="curve")
            for x, y in (q[0], q[-1]):
                self.circ_px(x, y, (w / 2 + lw) * R, OUT)
        self.d.line(q, fill=col, width=max(1, int(round(w * R))), joint="curve")
        for x, y in (q[0], q[-1]):
            self.circ_px(x, y, w / 2 * R, col)

    def stroke_var(self, pts, widths, col):
        """Variable-width organic stroke along sampled points."""
        if not pts:
            return
        if isinstance(widths, (int, float)):
            ws = [float(widths)] * len(pts)
        elif len(widths) == 2 and len(pts) > 2:
            w0, w1 = widths
            n = len(pts) - 1
            ws = [w0 + (w1 - w0) * (i / n) for i in range(len(pts))]
        elif len(widths) == 3 and len(pts) > 3:
            w0, wm, w1 = widths
            n = len(pts) - 1
            ws = []
            for i in range(len(pts)):
                t = i / n
                if t <= 0.5:
                    ws.append(w0 + (wm - w0) * (t * 2))
                else:
                    ws.append(wm + (w1 - wm) * ((t - 0.5) * 2))
        else:
            ws = list(widths)

        for i in range(len(pts) - 1):
            x0, y0 = self.p(*pts[i])
            x1, y1 = self.p(*pts[i + 1])
            r0, r1 = ws[i] * 0.5 * R, ws[i + 1] * 0.5 * R
            dist = math.hypot(x1 - x0, y1 - y0)
            steps = max(1, int(math.ceil(dist / max(1.0, min(r0, r1) * 0.28))))
            for s in range(steps + 1):
                u = s / steps
                x = x0 + (x1 - x0) * u
                y = y0 + (y1 - y0) * u
                r = r0 + (r1 - r0) * u
                self.circ_px(x, y, r, col)

    def save(self, path, rot=0.0):
        im = self.im
        if rot:
            px, py = self.p(0, 0)
            im = im.rotate(rot, resample=Image.BICUBIC, center=(px, py), expand=False)
        im = im.resize((max(1, self.w // SS), max(1, self.h // SS)), Image.LANCZOS)
        im.save(path)
        x0, y0, x1, y1 = self.b
        return {"w": im.width, "h": im.height, "px": -x0 / (x1 - x0), "py": -y0 / (y1 - y0)}


class _Shift:
    """Offset adapter so sub-routines can draw centered around (dx, dy)."""

    def __init__(self, c, dx, dy):
        self.c, self.dx, self.dy = c, dx, dy

    @property
    def d(self):
        return self.c.d

    def p(self, x, y):
        return self.c.p(x + self.dx, y + self.dy)

    def pts(self, pts):
        return [self.p(x, y) for x, y in pts]

    def circ_px(self, x, y, r, col):
        return self.c.circ_px(x, y, r, col)

    def poly(self, pts, fill, outline=True, lw=LW):
        return C.poly(self, pts, fill, outline, lw)

    def rrect(self, x0, y0, x1, y1, rad, fill, outline=True, lw=LW):
        return C.rrect(self, x0, y0, x1, y1, rad, fill, outline, lw)

    def ell(self, cx, cy, rx, ry, fill, outline=True, lw=LW):
        return C.ell(self, cx, cy, rx, ry, fill, outline, lw)

    def line(self, pts, col, w, outline=False, lw=LW):
        return C.line(self, pts, col, w, outline, lw)

    def stroke_var(self, pts, widths, col):
        return C.stroke_var(self, pts, widths, col)


def draw_stencil_text(c, text, cx, cy, h, col, stroke_w=None):
    """Draw geometric squared-off stencil glyphs ('PUR 03', '03') matching original textures."""
    if stroke_w is None:
        stroke_w = h * 0.14
    glyphs = {
        "P": [[(0, 0), (0, 1), (0.85, 1), (0.85, 0.52), (0, 0.52)]],
        "U": [[(0, 1), (0, 0), (0.85, 0), (0.85, 1)]],
        "R": [[(0, 0), (0, 1), (0.85, 1), (0.85, 0.52), (0, 0.52)], [(0.35, 0.52), (0.85, 0)]],
        "0": [[(0, 0), (0, 1), (0.85, 1), (0.85, 0), (0, 0)]],
        "3": [[(0, 1), (0.85, 1), (0.85, 0), (0, 0)], [(0.18, 0.50), (0.85, 0.50)]],
        " ": [],
    }
    adv = {" ": 0.55}
    w_unit = h * 0.72
    total_w = sum(adv.get(ch, 0.85) for ch in text) + 0.34 * max(0, len(text) - 1)
    x_cur = cx - total_w * w_unit * 0.5
    y0 = cy - h * 0.5
    for ch in text:
        for seg in glyphs.get(ch, []):
            pts = [(x_cur + px * w_unit, y0 + py * h) for px, py in seg]
            c.line(pts, col, stroke_w)
        x_cur += (adv.get(ch, 0.85) + 0.34) * w_unit


# ------------------------------------------------------------------ head & faces

def _scanlines(c, x0, y0, x1, y1, step=0.036, band_seed=0):
    y = y1
    k = 0
    while y > y0:
        if k % 2 == 0:
            y_bot = max(y0, y - step * 0.56)
            # Subtle CRT broken-scanline bands in lower/mid third like original renders
            if band_seed and (k in (12, 13, 17, 18)):
                c.d.rectangle([*c.p(x0, y), *c.p(x0 + (x1 - x0) * 0.34, y_bot)], fill=SCR2)
                c.d.rectangle([*c.p(x0 + (x1 - x0) * 0.62, y), *c.p(x1, y_bot)], fill=SCR2)
            else:
                c.d.rectangle([*c.p(x0, y), *c.p(x1, y_bot)], fill=SCR2)
        y -= step
        k += 1


def _ear(c, side):
    """Plump, wide-based softly rounded triangular cat ear on subtle dark stalk."""
    if side < 0:
        stalk = [(-0.48, 0.50), (-0.45, 0.62), (-0.31, 0.62), (-0.34, 0.50)]
        pts = [(-0.64, 0.57), (-0.42, 0.98), (-0.14, 0.58)]
        cx_e, cy_e = -0.40, 0.71
    else:
        stalk = [(0.30, 0.50), (0.27, 0.62), (0.41, 0.62), (0.44, 0.50)]
        pts = [(0.10, 0.58), (0.38, 0.98), (0.60, 0.57)]
        cx_e, cy_e = 0.36, 0.71

    c.poly(stalk, DARK, lw=0.028)
    outer = _rounded_poly(pts, r=0.28, steps=10)
    c.poly(outer, WHITE, lw=LW)

    # Large luminous green inner screen (~74% of ear interior)
    inner = [(cx_e + (x - cx_e) * 0.74, cy_e + (y - cy_e) * 0.74) for x, y in outer]
    c.poly(inner, SCR, outline=True, lw=0.020)

    m = Image.new("L", (c.w, c.h), 0)
    ImageDraw.Draw(m).polygon(c.pts(inner), fill=255)
    lay = C(*c.b)
    _scanlines(lay, -0.75, 0.45, 0.75, 1.05, step=0.036)
    c.im.paste(lay.im, (0, 0), Image.composite(lay.im, Image.new("RGBA", lay.im.size), m).split()[3])


def _sticky(c, cx, cy, ang, side):
    """Almost horizontal yellow Post-it whisker note on outer monitor bezel edge."""
    w, h = 0.35, 0.28
    pts = [
        rot_pt((cx - w / 2, cy - h / 2), cx, cy, ang),
        rot_pt((cx + w / 2, cy - h / 2), cx, cy, ang),
        rot_pt((cx + w / 2, cy + h / 2), cx, cy, ang),
        rot_pt((cx - w / 2, cy + h / 2), cx, cy, ang),
    ]
    c.poly(pts, NOTE, lw=0.026)

    # Subtle adhesive fold shadow on the side attached to the monitor
    if side < 0:
        sh = [
            rot_pt((cx + w * 0.26, cy - h * 0.46), cx, cy, ang),
            rot_pt((cx + w * 0.47, cy - h * 0.46), cx, cy, ang),
            rot_pt((cx + w * 0.47, cy + h * 0.46), cx, cy, ang),
            rot_pt((cx + w * 0.26, cy + h * 0.46), cx, cy, ang),
        ]
    else:
        sh = [
            rot_pt((cx - w * 0.47, cy - h * 0.46), cx, cy, ang),
            rot_pt((cx - w * 0.26, cy - h * 0.46), cx, cy, ang),
            rot_pt((cx - w * 0.26, cy + h * 0.46), cx, cy, ang),
            rot_pt((cx - w * 0.47, cy + h * 0.46), cx, cy, ang),
        ]
    c.poly(sh, NOTE_SH, outline=False)

    # 3 thin, clean, gracefully curved marker-pen whiskers fanning outward
    for dy0, dy_mid, dy1 in ((0.04, 0.08, 0.06), (-0.01, 0.00, -0.02), (-0.06, -0.08, -0.11)):
        p0 = rot_pt((cx - side * 0.09, cy + dy0), cx, cy, ang)
        pm = rot_pt((cx + side * 0.02, cy + dy_mid), cx, cy, ang)
        p1 = rot_pt((cx + side * 0.13, cy + dy1), cx, cy, ang)
        c.stroke_var(bezier_quad(p0, pm, p1, 14), (0.016, 0.020, 0.015), NOTEL)


def screen_face(c, expr):
    """Draw PUR 03's signature digital face on the CRT screen (centered around 0, 0)."""
    ex = 0.275
    ey = -0.01

    def _petal_lash(p_base, p_tip, w_base, curve_y=0.02):
        """Sculpted organic teardrop/petal lash polygon merged seamlessly into eye curve."""
        dx, dy = p_tip[0] - p_base[0], p_tip[1] - p_base[1]
        L = max(1e-6, math.hypot(dx, dy))
        nx, ny = -dy / L, dx / L
        mid = ((p_base[0] + p_tip[0]) * 0.55, (p_base[1] + p_tip[1]) * 0.55 + curve_y)
        top_edge = bezier_quad(
            (p_base[0] + nx * w_base * 0.5, p_base[1] + ny * w_base * 0.5),
            (mid[0] + nx * w_base * 0.42, mid[1] + ny * w_base * 0.42),
            p_tip,
            n=10,
        )
        bot_edge = bezier_quad(
            p_tip,
            (mid[0] - nx * w_base * 0.36, mid[1] - ny * w_base * 0.36),
            (p_base[0] - nx * w_base * 0.5, p_base[1] - ny * w_base * 0.5),
            n=10,
        )
        c.d.polygon(c.pts(top_edge + bot_edge[1:]), fill=INK)

    def _lashes_outer(cx, cy, s, y_top=0.115, y_low=0.035):
        """Two sculpted organic petal lashes sprouting from upper-outer eye curve."""
        _petal_lash((cx + s * 0.165, cy + y_top), (cx + s * 0.268, cy + y_top + 0.062), 0.044, curve_y=0.012)
        _petal_lash((cx + s * 0.185, cy + y_low), (cx + s * 0.266, cy + y_low + 0.010), 0.038, curve_y=0.005)

    def eye_open(cx, s, small_pupil=False, pupil_dx=0.0, pupil_dy=0.0):
        """Huge continuous open-bottom-inner C-loop eye (ZERO top gap) + inward vertical slit pupil."""
        # Single continuous curve: lower-inner tip -> up inner wall -> plump top dome ->
        # bold upper-outer corner -> down outer wall -> graceful lower eyelid stopping before inner corner
        s1 = bezier_cubic(
            (cx - s * 0.185, ey - 0.135),
            (cx - s * 0.208, ey + 0.025),
            (cx - s * 0.165, ey + 0.195),
            (cx - s * 0.010, ey + 0.215),
            n=20,
        )
        w1 = [0.022 + (0.034 - 0.022) * (i / (len(s1) - 1)) for i in range(len(s1))]

        s2 = bezier_cubic(
            (cx - s * 0.010, ey + 0.215),
            (cx + s * 0.135, ey + 0.218),
            (cx + s * 0.202, ey + 0.140),
            (cx + s * 0.195, ey - 0.010),
            n=18,
        )
        w2 = [0.034 + (0.044 - 0.034) * (i / (len(s2) - 1)) for i in range(len(s2))]

        s3 = bezier_cubic(
            (cx + s * 0.195, ey - 0.010),
            (cx + s * 0.188, ey - 0.135),
            (cx + s * 0.120, ey - 0.205),
            (cx - s * 0.055, ey - 0.175),
            n=20,
        )
        w3 = [0.044 + (0.018 - 0.044) * (i / (len(s3) - 1)) for i in range(len(s3))]

        pts = s1 + s2[1:] + s3[1:]
        ws = w1 + w2[1:] + w3[1:]
        c.stroke_var(pts, ws, INK)

        _lashes_outer(cx, ey, s, y_top=0.115, y_low=0.035)

        # Tall bold vertical rounded-rectangle slit pupil, shifted slightly INWARD
        pw = 0.038 if small_pupil else 0.0475
        ph = 0.118 if small_pupil else 0.1475
        px = cx - s * 0.045 + pupil_dx
        py = ey - 0.025 + pupil_dy
        c.rrect(px - pw, py - ph, px + pw, py + ph, 0.022, INK, outline=False)

    def eye_frustrated(cx, s):
        """Fierce/determined eye with continuous bold flat upper lid (Pur 03 outer eyes frustrated_4.png)."""
        # Continuous curve: lower-inner -> up inner wall -> sharp-rounded inner corner -> flat bold upper lid ->
        # outer wall -> lower eyelid stopping with open gap at bottom-inner
        s1 = bezier_quad(
            (cx - s * 0.175, ey - 0.125),
            (cx - s * 0.190, ey - 0.015),
            (cx - s * 0.165, ey + 0.085),
            n=14,
        )
        w1 = [0.022 + (0.034 - 0.022) * (i / (len(s1) - 1)) for i in range(len(s1))]

        s2 = bezier_quad(
            (cx - s * 0.165, ey + 0.085),
            (cx + s * 0.015, ey + 0.095),
            (cx + s * 0.185, ey + 0.075),
            n=16,
        )
        w2 = [0.034 + (0.042 - 0.034) * (i / (len(s2) - 1)) for i in range(len(s2))]

        s3 = bezier_cubic(
            (cx + s * 0.185, ey + 0.075),
            (cx + s * 0.200, ey - 0.075),
            (cx + s * 0.135, ey - 0.195),
            (cx - s * 0.065, ey - 0.170),
            n=20,
        )
        w3 = [0.042 + (0.018 - 0.042) * (i / (len(s3) - 1)) for i in range(len(s3))]

        c.stroke_var(s1 + s2[1:] + s3[1:], w1 + w2[1:] + w3[1:], INK)

        _lashes_outer(cx, ey, s, y_top=0.065, y_low=-0.010)

        # Tall vertical pupil tucked cleanly below the flat lid, shifted slightly inward
        pw = 0.046
        px = cx - s * 0.042
        c.rrect(px - pw, ey - 0.155, px + pw, ey + 0.068, 0.016, INK, outline=False)

    def eye_happy_arch(cx, s, arch_h=0.065):
        """Wide gentle low-arched happy closed eye with sculpted twin lashes (ref 6ba2d06f.jpg)."""
        arch = bezier_quad(
            (cx - s * 0.185, ey - 0.025),
            (cx + s * 0.010, ey + arch_h),
            (cx + s * 0.195, ey - 0.020),
            n=20,
        )
        c.stroke_var(arch, (0.018, 0.034, 0.036), INK)
        # Delicate curved sculpted lashes flicking cleanly up-outward from outer tip
        _petal_lash((cx + s * 0.160, ey + 0.002), (cx + s * 0.255, ey + 0.065), 0.034, curve_y=0.008)
        _petal_lash((cx + s * 0.178, ey - 0.018), (cx + s * 0.260, ey + 0.002), 0.030, curve_y=0.004)

    def eye_relaxed_closed(cx, s):
        """Wide relaxed downward-curved closed eye (Pur 03 eyes_6.png)."""
        curve = bezier_quad(
            (cx - s * 0.180, ey + 0.015),
            (cx + s * 0.005, ey - 0.075),
            (cx + s * 0.185, ey + 0.010),
            n=18,
        )
        c.stroke_var(curve, (0.018, 0.034, 0.022), INK)

    def eye_wince(cx, s):
        """Wide curved tightly squinted concentrating/wincing eye with outer lashes."""
        top = bezier_quad(
            (cx - s * 0.175, ey + 0.055),
            (cx + s * 0.015, ey - 0.005),
            (cx + s * 0.190, ey + 0.060),
            n=16,
        )
        bot = bezier_quad(
            (cx - s * 0.175, ey - 0.045),
            (cx + s * 0.015, ey + 0.000),
            (cx + s * 0.190, ey - 0.040),
            n=16,
        )
        c.stroke_var(top, (0.020, 0.032, 0.032), INK)
        c.stroke_var(bot, (0.018, 0.030, 0.028), INK)
        _petal_lash((cx + s * 0.162, ey + 0.045), (cx + s * 0.255, ey + 0.095), 0.034, curve_y=0.008)
        _petal_lash((cx + s * 0.175, ey - 0.020), (cx + s * 0.255, ey - 0.010), 0.030, curve_y=0.004)

    def brow(cx, s, y=0.345, tilt=0.0, curve=0.042):
        """Dainty, thin, high arched eyebrow."""
        p0 = rot_pt((cx - s * 0.100, y - 0.012), cx, y, tilt * s)
        pm = rot_pt((cx + s * 0.005, y + curve), cx, y, tilt * s)
        p1 = rot_pt((cx + s * 0.100, y - 0.012), cx, y, tilt * s)
        c.stroke_var(bezier_quad(p0, pm, p1, 14), (0.012, 0.022, 0.012), INK)

    def mouth_wavy_cat(y=-0.325, smile=0.0):
        """Wide, delicate flowing wavy cat smile (~w~) faithful to 66279111.jpg & 6d538f6a.jpg."""
        pts = (
            bezier_quad((-0.170, y + 0.022 + smile), (-0.085, y - 0.034), (0.0, y - 0.004), 14)
            + bezier_quad((0.0, y - 0.004), (0.085, y - 0.034), (0.170, y + 0.022 + smile), 14)[1:]
        )
        c.stroke_var(pts, (0.018, 0.024, 0.018), INK)

    def mouth_happy_d(y=-0.320, rx=0.170, ry=0.100, fang=False):
        """Wide dark-teal rounded happy D-smile (Pur 03 happy mouth_5.png)."""
        top = bezier_quad((-rx, y + 0.042), (0.0, y + 0.055), (rx, y + 0.042), 14)
        bot = bezier_cubic(
            (rx, y + 0.042),
            (rx * 1.04, y - ry * 0.95),
            (-rx * 1.04, y - ry * 0.95),
            (-rx, y + 0.042),
            20,
        )
        poly = top + bot[1:]
        c.d.polygon(c.pts(poly), fill=INK)
        if fang:
            c.d.polygon(c.pts([(0.06, y + 0.045), (0.095, y + 0.002), (0.12, y + 0.045)]), fill=SCR)

    def mouth_frown_v(y=-0.310):
        """Crisp delicate small inverted-V ^ mouth (ab7b8522.jpg & 7710bd40.jpg)."""
        pts = bezier_quad((-0.075, y - 0.028), (0.0, y + 0.038), (0.075, y - 0.028), 14)
        c.stroke_var(pts, (0.018, 0.024, 0.018), INK)

    def mouth_open_shout(y=-0.320):
        """Expressive open casting mouth."""
        top = bezier_quad((-0.140, y + 0.025), (0.0, y + 0.052), (0.140, y + 0.025), 14)
        bot = bezier_cubic(
            (0.140, y + 0.025),
            (0.130, y - 0.085),
            (-0.130, y - 0.085),
            (-0.140, y + 0.025),
            18,
        )
        c.d.polygon(c.pts(top + bot[1:]), fill=INK)

    def mouth_distressed(y=-0.320):
        """Slanted distressed open mouth (ref 516_y)."""
        pts = bezier_cubic(
            (-0.145, y + 0.032),
            (-0.040, y + 0.042),
            (0.080, y - 0.020),
            (0.145, y - 0.055),
            14,
        ) + bezier_cubic(
            (0.145, y - 0.055),
            (0.040, y - 0.072),
            (-0.105, y - 0.032),
            (-0.145, y + 0.032),
            14,
        )[1:]
        c.d.polygon(c.pts(pts), fill=INK)

    if expr == "idle01":
        eye_open(-ex, -1); eye_open(ex, 1)
        brow(-ex, -1, y=0.345, tilt=4); brow(ex, 1, y=0.345, tilt=4)
        mouth_wavy_cat()
    elif expr == "idle02":
        eye_relaxed_closed(-ex, -1); eye_relaxed_closed(ex, 1)
        brow(-ex, -1, y=0.335, tilt=3); brow(ex, 1, y=0.335, tilt=3)
        mouth_wavy_cat(smile=-0.008)
    elif expr == "action":
        eye_frustrated(-ex, -1); eye_frustrated(ex, 1)
        brow(-ex, -1, y=0.255, tilt=18, curve=0.02); brow(ex, 1, y=0.255, tilt=18, curve=0.02)
        mouth_open_shout()
    elif expr == "cheer01":
        eye_open(-ex, -1); eye_open(ex, 1)
        brow(-ex, -1, y=0.355, tilt=-5); brow(ex, 1, y=0.355, tilt=-5)
        mouth_happy_d()
    elif expr == "cheer02":
        eye_happy_arch(-ex, -1, arch_h=0.065); eye_happy_arch(ex, 1, arch_h=0.065)
        brow(-ex, -1, y=0.355, tilt=-5); brow(ex, 1, y=0.355, tilt=-5)
        mouth_happy_d()
    elif expr == "laugh":
        eye_happy_arch(-ex, -1, arch_h=0.085); eye_happy_arch(ex, 1, arch_h=0.085)
        brow(-ex, -1, y=0.365, tilt=-7); brow(ex, 1, y=0.365, tilt=-7)
        mouth_happy_d(rx=0.178, ry=0.112, fang=True)
    elif expr == "preAction":
        eye_open(-ex, -1); eye_happy_arch(ex, 1, arch_h=0.065)
        brow(-ex, -1, y=0.355, tilt=-4); brow(ex, 1, y=0.340, tilt=-2)
        mouth_wavy_cat(smile=0.012)
    elif expr == "preCast":
        eye_wince(-ex, -1); eye_wince(ex, 1)
        brow(-ex, -1, y=0.270, tilt=15, curve=0.02); brow(ex, 1, y=0.270, tilt=15, curve=0.02)
        mouth_wavy_cat(y=-0.325, smile=-0.012)
    elif expr == "startle01":
        eye_open(-ex, -1, small_pupil=True); eye_open(ex, 1, small_pupil=True)
        brow(-ex, -1, y=0.345, tilt=-13, curve=0.03); brow(ex, 1, y=0.345, tilt=-13, curve=0.03)
        mouth_frown_v()
    elif expr == "startle02":
        eye_wince(-ex, -1); eye_wince(ex, 1)
        brow(-ex, -1, y=0.305, tilt=-14, curve=0.03); brow(ex, 1, y=0.305, tilt=-14, curve=0.03)
        mouth_distressed()


def head(expr, rot=0.0):
    """Square-ish CRT monitor head with ears, side VOL knob, scanline face, and sticky-note whiskers."""
    c = C(-1.35, -1.35, 1.35, 1.35)

    # Cat ears on dark stalks
    _ear(c, -1)
    _ear(c, 1)

    # Right-side hardware module (VOL knob + speaker vents peeking on right edge)
    c.rrect(0.54, -0.28, 0.72, 0.14, 0.04, WSHADE, outline=True, lw=0.030)
    c.ell(0.71, 0.00, 0.052, 0.068, ORANGE, outline=True, lw=0.026)
    for vy in (-0.10, -0.15, -0.20):
        c.line([(0.66, vy), (0.71, vy)], DARK_SH, 0.018)

    # Monitor casing: 3D depth rim + crisp white front bezel (more square ~1.19:1 screen)
    c.rrect(-0.66, -0.60, 0.67, 0.54, 0.085, WSHADE, outline=True, lw=LW)
    c.rrect(-0.66, -0.56, 0.62, 0.54, 0.075, WHITE, outline=False)

    # Large recessed CRT screen (no white glare bar — clean continuous scanlines)
    sx0, sy0, sx1, sy1 = -0.59, -0.49, 0.55, 0.47
    c.rrect(sx0, sy0, sx1, sy1, 0.040, SCR, outline=True, lw=0.022)

    sub_bg = C(*c.b)
    sub_bg.rrect(sx0, sy0, sx1, sy1, 0.040, SCR, outline=False)
    sub_bg.line([(sx0 + 0.02, sy1 - 0.02), (sx1 - 0.02, sy1 - 0.02)], SCR_SH, 0.030)
    sub_bg.line([(sx0 + 0.02, sy1 - 0.02), (sx0 + 0.02, sy0 + 0.02)], SCR_SH, 0.026)
    _scanlines(sub_bg, sx0, sy0, sx1, sy1, step=0.036, band_seed=1)

    m_scr = Image.new("L", (c.w, c.h), 0)
    ImageDraw.Draw(m_scr).rounded_rectangle([*c.p(sx0, sy1), *c.p(sx1, sy0)], radius=0.040 * R, fill=255)
    c.im.paste(sub_bg.im, (0, 0), Image.composite(sub_bg.im, Image.new("RGBA", sub_bg.im.size), m_scr).split()[3])

    # Screen face ink clipped inside CRT glass
    sub_face = C(*c.b)
    screen_face(_Shift(sub_face, -0.02, -0.01), expr)
    c.im.paste(sub_face.im, (0, 0), Image.composite(sub_face.im, Image.new("RGBA", sub_face.im.size), m_scr).split()[3])

    # Sticky-note whiskers almost horizontal on outer monitor bezel edges
    _sticky(c, -0.78, -0.22, 2.0, -1)
    _sticky(c, 0.74, -0.22, -2.0, 1)

    return c, rot


# ------------------------------------------------------------------ body

def _pauldron_dome(c, x_inner, y_base, side):
    """Smooth curved white dome shoulder pauldron capping dark upper arm."""
    pts = (
        bezier_quad(
            (x_inner, y_base - 0.02),
            (x_inner + side * 0.14, y_base + 0.16),
            (x_inner + side * 0.31, y_base - 0.01),
            12,
        )
        + bezier_quad(
            (x_inner + side * 0.31, y_base - 0.01),
            (x_inner + side * 0.16, y_base - 0.05),
            (x_inner, y_base - 0.02),
            8,
        )[1:]
    )
    c.poly(pts, WHITE, lw=LW * 0.90)
    # Subtle cool-grey underside rim
    rim = bezier_quad(
        (x_inner + side * 0.03, y_base - 0.01),
        (x_inner + side * 0.16, y_base - 0.035),
        (x_inner + side * 0.28, y_base - 0.01),
        8,
    )
    c.line(rim, WSHADE, 0.020)


def body(variant):
    """Original PUR 03 torso: short neck, sleek PUR 03 chest box + hatch,
    hourglass ribbed waist, white/orange 03 pelvis + upper thighs, left pauldron."""
    c = C(-1.05, 0.0, 1.05, 1.80)
    cx = -0.14  # aligns with head at Unity (-0.16, 1.83)

    # Small recessed dark right shoulder socket tucked against chest box (right pauldron is on ArmFront)
    c.ell(cx + 0.34, 1.09, 0.08, 0.09, DARK, lw=LW * 0.8)

    # Short dark-grey cylindrical neck
    c.rrect(cx - 0.14, 1.18, cx + 0.14, 1.48, 0.04, DARK, lw=LW * 0.9)
    c.line([(cx - 0.06, 1.24), (cx - 0.06, 1.44)], DARK_HI, 0.04)

    # Upper thighs peeking out of the cloud (curved white armor + cool-grey flank)
    c.poly([
        (cx - 0.62, 0.04), (cx - 0.16, 0.04), (cx - 0.12, 0.34), (cx - 0.56, 0.36)
    ], WHITE, lw=LW * 0.95)
    c.poly([
        (cx + 0.16, 0.04), (cx + 0.62, 0.04), (cx + 0.56, 0.36), (cx + 0.12, 0.34)
    ], WHITE, lw=LW * 0.95)
    c.poly([(cx - 0.58, 0.06), (cx - 0.46, 0.06), (cx - 0.44, 0.28), (cx - 0.54, 0.28)], WSHADE, outline=False)
    c.poly([(cx + 0.46, 0.06), (cx + 0.58, 0.06), (cx + 0.54, 0.28), (cx + 0.44, 0.28)], WSHADE, outline=False)

    # Pelvis / hips: curved white armor + bold orange V-trim + stencil "03"
    pelvis_pts = _rounded_poly([
        (cx - 0.64, 0.38), (cx - 0.34, 0.56), (cx + 0.34, 0.56),
        (cx + 0.64, 0.38), (cx + 0.28, 0.09), (cx - 0.28, 0.09),
    ], r=0.18, steps=8)
    c.poly(pelvis_pts, WHITE, lw=LW)
    c.poly([
        (cx - 0.58, 0.40), (cx - 0.32, 0.54), (cx + 0.32, 0.54), (cx + 0.58, 0.40),
        (cx + 0.42, 0.35), (cx + 0.22, 0.45), (cx - 0.22, 0.45), (cx - 0.42, 0.35),
    ], ORANGE, outline=False)
    c.line([(cx - 0.56, 0.40), (cx - 0.22, 0.45), (cx + 0.22, 0.45), (cx + 0.56, 0.40)], ORANGE_D, 0.022)
    draw_stencil_text(c, "03", cx, 0.27, 0.13, DARK_HI, stroke_w=0.022)

    # Hourglass ribbed accordion waist
    waist_pts = [
        (cx - 0.26, 0.52), (cx - 0.19, 0.66), (cx - 0.25, 0.80),
        (cx + 0.25, 0.80), (cx + 0.19, 0.66), (cx + 0.26, 0.52),
    ]
    c.poly(waist_pts, DARK, lw=LW * 0.9)
    for wy in (0.58, 0.66, 0.74):
        c.line([(cx - 0.18, wy), (cx + 0.18, wy)], DARK_SH, 0.024)
        c.line([(cx - 0.15, wy + 0.022), (cx + 0.08, wy + 0.022)], DARK_HI, 0.016)

    # Sleeker single white chest box (width = 0.72)
    chest_box = _rounded_poly([
        (cx - 0.35, 0.76), (cx + 0.35, 0.76), (cx + 0.38, 1.02),
        (cx + 0.32, 1.24), (cx - 0.32, 1.24), (cx - 0.38, 1.02),
    ], r=0.10, steps=6)
    c.poly(chest_box, WHITE, lw=LW)
    c.poly([
        (cx - 0.34, 0.78), (cx + 0.34, 0.78), (cx + 0.35, 1.00), (cx - 0.35, 1.00)
    ], CHEST_LO, outline=False)
    c.line([(cx - 0.35, 1.00), (cx + 0.35, 1.00)], WSHADE, 0.022)

    # Stencil "PUR 03" with generous left/right margin
    draw_stencil_text(c, "PUR 03", cx, 1.12, 0.105, DARK, stroke_w=0.019)

    # Recessed front access hatch + tiny latch triangle + 2 corner rivets
    c.rrect(cx - 0.21, 0.79, cx + 0.21, 0.94, 0.02, WHITE, outline=True, lw=0.018)
    c.poly([(cx - 0.032, 0.92), (cx + 0.032, 0.92), (cx, 0.885)], METAL, outline=False)
    c.ell(cx - 0.28, 0.95, 0.020, 0.020, METAL, outline=False)
    c.ell(cx + 0.28, 0.95, 0.020, 0.020, METAL, outline=False)

    # Smooth wide curved white dome left shoulder pauldron (ArmBack renders behind Body)
    _pauldron_dome(c, cx - 0.33, 1.12, -1)

    rot = {"body": 0.0, "body_action": -6.0, "body_cheer": 4.0, "body_preAction": 5.0}[variant]
    return c, rot


# ------------------------------------------------------------------ arms & staff

def _robot_hand(c, x, y, r=0.14, ang=0.0):
    """Stylized Tricky-Towers-scale white robotic hand with clean finger lines."""
    c.ell(x, y, r, r * 0.94, WHITE, lw=LW * 0.9)
    # Highlight
    hx, hy = rot_pt((x - r * 0.30, y + r * 0.28), x, y, ang)
    c.ell(hx, hy, r * 0.28, r * 0.20, WHI, outline=False)
    # Subtle finger crease lines
    for dy in (-0.03, 0.03):
        p0 = rot_pt((x - r * 0.10, y + dy), x, y, ang)
        p1 = rot_pt((x + r * 0.55, y + dy), x, y, ang)
        c.line([p0, p1], WSHADE, 0.018)


def _gauntlet(c, a, b, w_elbow=0.19, w_cuff=0.31):
    """PUR 03's iconic flared megaphone forearm gauntlet + bold orange cuff."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux

    # Thin orange elbow ring at a
    c.ell(a[0], a[1], w_elbow * 0.56, w_elbow * 0.56, ORANGE, lw=0.026)

    # Flared white gauntlet body from a to 82% of b
    t_cuff = 0.80
    cx, cy = a[0] + dx * t_cuff, a[1] + dy * t_cuff
    w_mid = w_elbow + (w_cuff - w_elbow) * t_cuff

    body_pts = [
        (a[0] + nx * w_elbow * 0.5, a[1] + ny * w_elbow * 0.5),
        (cx + nx * w_mid * 0.5, cy + ny * w_mid * 0.5),
        (cx - nx * w_mid * 0.5, cy - ny * w_mid * 0.5),
        (a[0] - nx * w_elbow * 0.5, a[1] - ny * w_elbow * 0.5),
    ]
    c.poly(_rounded_poly(body_pts, r=0.14, steps=5), WHITE, lw=LW * 0.92)

    # Subtle cool-grey panel seam along outer/lower half
    seam_pts = [
        (a[0] + nx * w_elbow * 0.12, a[1] + ny * w_elbow * 0.12),
        (cx + nx * w_mid * 0.12, cy + ny * w_mid * 0.12),
        (cx - nx * w_mid * 0.42, cy - ny * w_mid * 0.42),
        (a[0] - nx * w_elbow * 0.42, a[1] - ny * w_elbow * 0.42),
    ]
    c.poly(seam_pts, WSHADE, outline=False)

    # Bold bright orange flared wrist cuff at b
    cuff_pts = [
        (cx + nx * w_mid * 0.52, cy + ny * w_mid * 0.52),
        (b[0] + nx * w_cuff * 0.52, b[1] + ny * w_cuff * 0.52),
        (b[0] - nx * w_cuff * 0.52, b[1] - ny * w_cuff * 0.52),
        (cx - nx * w_mid * 0.52, cy - ny * w_mid * 0.52),
    ]
    c.poly(_rounded_poly(cuff_pts, r=0.22, steps=5), ORANGE, lw=LW * 0.88)
    # Dark inner cuff recess
    c.ell(b[0], b[1], w_cuff * 0.34, w_cuff * 0.34, DARK_SH, outline=False)


def _staff(c, a, b):
    """Sleek tech-wizard staff with orange accents and glowing CRT-green scanline orb."""
    c.line([a, b], DARK_HI, 0.072, outline=True, lw=LW * 0.9)
    for t in (0.18, 0.56, 0.85):
        x = a[0] + (b[0] - a[0]) * t
        y = a[1] + (b[1] - a[1]) * t
        c.ell(x, y, 0.056, 0.056, ORANGE, lw=0.024)

    # Soft green glow + CRT scanline orb
    c.ell(b[0], b[1], 0.30, 0.30, (140, 228, 144, 68), outline=False)
    c.ell(b[0], b[1], 0.175, 0.175, SCR, lw=LW * 0.95)
    m = Image.new("L", (c.w, c.h), 0)
    pa, pb = c.p(b[0] - 0.17, b[1] + 0.17), c.p(b[0] + 0.17, b[1] - 0.17)
    ImageDraw.Draw(m).ellipse([pa[0], pa[1], pb[0], pb[1]], fill=255)
    lay = C(*c.b)
    _scanlines(lay, b[0] - 0.2, b[1] - 0.2, b[0] + 0.2, b[1] + 0.2, step=0.036)
    c.im.paste(lay.im, (0, 0), Image.composite(lay.im, Image.new("RGBA", lay.im.size), m).split()[3])
    c.ell(b[0] - 0.055, b[1] + 0.055, 0.055, 0.045, (232, 254, 228, 230), outline=False)


def arm_front(variant):
    """Viewer's right arm (placed at Unity +0.54, +1.10) with symmetric white dome pauldron."""
    if variant == "ArmFront":
        c = C(-0.55, -1.00, 0.45, 0.35)
        c.line([(-0.22, -0.02), (-0.02, -0.24)], DARK, 0.130, outline=True, lw=LW * 0.9)
        _pauldron_dome(c, -0.35, 0.02, 1)
        _gauntlet(c, (-0.02, -0.24), (0.08, -0.66), w_elbow=0.20, w_cuff=0.33)
        _robot_hand(c, 0.09, -0.78, r=0.140, ang=-82)
    else:  # cheer: fist raised up
        c = C(-0.55, -0.35, 0.78, 0.88)
        c.line([(-0.22, -0.02), (0.06, 0.10)], DARK, 0.130, outline=True, lw=LW * 0.9)
        _pauldron_dome(c, -0.35, 0.02, 1)
        _gauntlet(c, (0.06, 0.10), (0.34, 0.46), w_elbow=0.20, w_cuff=0.32)
        _robot_hand(c, 0.42, 0.58, r=0.145, ang=50)
    return c


def arm_back(variant):
    """Viewer's left arm + staff (placed at Unity -0.79, +1.20)."""
    if variant == "ArmBack":
        c = C(-1.00, -1.35, 0.55, 1.55)
        c.line([(0.20, -0.10), (-0.06, -0.06)], DARK, 0.130, outline=True, lw=LW * 0.9)
        _staff(c, (-0.54, -1.15), (-0.54, 1.25))
        _gauntlet(c, (-0.06, -0.06), (-0.42, -0.10), w_elbow=0.20, w_cuff=0.32)
        _robot_hand(c, -0.54, -0.11, r=0.145, ang=180)
    else:  # action: pointing staff left
        c = C(-2.20, -0.65, 0.60, 0.55)
        c.line([(0.20, -0.10), (-0.06, -0.02)], DARK, 0.130, outline=True, lw=LW * 0.9)
        _staff(c, (0.15, -0.02), (-1.85, 0.02))
        _gauntlet(c, (-0.06, -0.02), (-0.44, 0.00), w_elbow=0.20, w_cuff=0.32)
        _robot_hand(c, -0.55, 0.00, r=0.145, ang=180)
    return c


# ------------------------------------------------------------------ tail (cape slot)

def tail(frame, n=12):
    """Power-cable tail with stepped rubberized plug head (placed at Unity +1.13, +1.01)."""
    c = C(-1.0, -0.9, 1.0, 0.7)
    ph = 2 * math.pi * frame / n
    pts = []
    for i in range(25):
        t = i / 24.0
        x = -0.82 + 1.25 * t
        y = -0.52 + 0.42 * t + 0.14 * math.sin(ph + t * 3.1) * t
        pts.append((x, y))
    c.line(pts, DARK_SH, 0.066, outline=True, lw=0.036)
    ex, ey = pts[-1]
    # Strain-relief collar + blocky plug + metallic prongs
    c.rrect(ex - 0.06, ey - 0.05, ex + 0.04, ey + 0.05, 0.02, DARK, lw=0.024)
    c.rrect(ex + 0.01, ey - 0.085, ex + 0.18, ey + 0.085, 0.028, DARK_SH, lw=0.030)
    c.line([(ex + 0.18, ey + 0.042), (ex + 0.30, ey + 0.042)], METAL, 0.024, outline=True, lw=0.016)
    c.line([(ex + 0.18, ey - 0.042), (ex + 0.30, ey - 0.042)], METAL, 0.024, outline=True, lw=0.016)
    return c


# ------------------------------------------------------------------ procedural cloud & previews

def _draw_cloud_back(c, ox=0.0, oy=-0.14):
    puffs = [
        (ox - 1.25, oy - 0.18, 0.56, 0.48),
        (ox + 1.25, oy - 0.18, 0.56, 0.48),
        (ox - 0.70, oy - 0.02, 0.62, 0.54),
        (ox + 0.70, oy - 0.02, 0.62, 0.54),
        (ox, oy + 0.04, 0.70, 0.56),
        (ox - 0.85, oy - 0.48, 0.58, 0.46),
        (ox + 0.85, oy - 0.48, 0.58, 0.46),
        (ox, oy - 0.52, 0.68, 0.50),
    ]
    for x, y, rx, ry in puffs:
        c.ell(x, y, rx, ry, CLOUD_FILL, outline=True, lw=LW)
    for x, y, rx, ry in puffs:
        c.ell(x, y, rx, ry, CLOUD_FILL, outline=False)


def _draw_cloud_front(c, ox=-0.04, oy=-0.34):
    puffs = [
        (ox - 1.12, oy + 0.04, 0.44, 0.36),
        (ox + 1.12, oy + 0.04, 0.44, 0.36),
        (ox - 0.55, oy + 0.10, 0.48, 0.40),
        (ox + 0.55, oy + 0.10, 0.48, 0.40),
        (ox, oy + 0.12, 0.54, 0.42),
        (ox - 0.75, oy - 0.24, 0.52, 0.40),
        (ox + 0.75, oy - 0.24, 0.52, 0.40),
        (ox, oy - 0.30, 0.60, 0.44),
    ]
    for x, y, rx, ry in puffs:
        c.ell(x, y, rx, ry, CLOUD_SHADE, outline=False)
    for x, y, rx, ry in puffs:
        c.ell(x, y + 0.07, rx * 0.96, ry * 0.90, CLOUD_FILL, outline=False)


def _put(canvas, img, pivot, pos, ox, oy, ppu):
    x = ox + pos[0] * ppu - pivot[0] * img.width
    y = canvas.height - (oy + pos[1] * ppu) - (1.0 - pivot[1]) * img.height
    canvas.alpha_composite(img, (int(round(x)), int(round(y))))


def _compose_scene(out_dir, meta, face_name="gph_Wizard04Face_idle01",
                   body_name="gph_Wizard04Body", af_name="gph_Wizard04ArmFront",
                   ab_name="gph_Wizard04ArmBack", tail_frame=2, bg=(0, 0, 0, 0)):
    W = int(round(5.0 * PPU))
    H = int(round(4.6 * PPU))
    ox, oy = 2.4 * PPU, 1.3 * PPU
    canvas = Image.new("RGBA", (W, H), bg)

    cb = C(-2.4, -1.3, 2.6, 3.3)
    _draw_cloud_back(cb)
    cb_im = cb.im.resize((W, H), Image.LANCZOS)
    canvas.alpha_composite(cb_im, (0, 0))

    def load(n):
        m = meta[n]
        return Image.open(os.path.join(out_dir, f"{n}.png")).convert("RGBA"), (m["px"], m["py"])

    for n, pos in (
        (ab_name, (-0.79, 1.20)),
        (f"tail_{tail_frame}", (1.13, 1.01)),
        (body_name, (0.0, 0.0)),
        (face_name, (-0.16, 1.83)),
        (af_name, (0.54, 1.10)),
    ):
        im, p = load(n)
        _put(canvas, im, p, pos, ox, oy, PPU)

    cf = C(-2.4, -1.3, 2.6, 3.3)
    _draw_cloud_front(cf)
    cf_im = cf.im.resize((W, H), Image.LANCZOS)
    canvas.alpha_composite(cf_im, (0, 0))
    return canvas


def _fit(img, w, h, valign="bottom"):
    s = min(w / img.width, h / img.height)
    img = img.resize((max(1, int(round(img.width * s))), max(1, int(round(img.height * s)))), Image.LANCZOS)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    x = (w - img.width) // 2
    y = h - img.height if valign == "bottom" else (h - img.height) // 2
    out.alpha_composite(img, (x, y))
    return out


def _sunburst_bg(w, h):
    bg = Image.new("RGBA", (w, h), (255, 198, 64, 255))
    d = ImageDraw.Draw(bg)
    cx, cy = w * 0.5, h * 0.44
    rad = max(w, h) * 1.2
    for i in range(18):
        if i % 2 == 0:
            a0 = math.radians(i * 20)
            a1 = math.radians((i + 1) * 20)
            d.polygon([
                (cx, cy),
                (cx + rad * math.cos(a0), cy + rad * math.sin(a0)),
                (cx + rad * math.cos(a1), cy + rad * math.sin(a1)),
            ], fill=(255, 224, 98, 255))
    d.rectangle([0, 0, w - 1, h - 1], outline=OUT, width=10)
    return bg


def _load_font(size):
    for p in (r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def build_previews(out_dir, meta):
    # 1. 3 assembled poses (Idle on Tricky Towers sunburst frame, Action, Cheer)
    idle = _compose_scene(out_dir, meta, "gph_Wizard04Face_idle01", "gph_Wizard04Body",
                          "gph_Wizard04ArmFront", "gph_Wizard04ArmBack", 2)
    idle_bg = _sunburst_bg(idle.width, idle.height)
    idle_bg.alpha_composite(idle, (0, 0))

    action = _compose_scene(out_dir, meta, "gph_wizard04Face_action", "gph_Wizard04body_action",
                            "gph_Wizard04ArmFront", "gph_wizard04ArmBack_action", 5,
                            bg=(124, 178, 228, 255))
    cheer = _compose_scene(out_dir, meta, "gph_wizard04Face_cheer02", "gph_Wizard04body_cheer",
                           "gph_wizard04ArmFront_cheer", "gph_Wizard04ArmBack", 9,
                           bg=(124, 178, 228, 255))

    W, H = idle.width, idle.height
    poses = Image.new("RGBA", (W * 3 + 24, H + 46), (26, 28, 36, 255))
    pd = ImageDraw.Draw(poses)
    font = _load_font(22)
    for idx, (im, label) in enumerate([(idle_bg, "IDLE (v2)"), (action, "ACTION (v2)"), (cheer, "CHEER (v2)")]):
        x = idx * (W + 12)
        poses.alpha_composite(im, (x, 0))
        pd.text((x + W // 2, H + 22), label, fill=(240, 240, 240, 255), font=font, anchor="mm")
    poses.save(os.path.join(out_dir, "preview_v2_poses.png"))

    # 2. Labeled 5x2 contact sheet of all 10 facial expressions
    face_keys = [k for k in meta if "Face" in k]
    cw, ch = 281, 315
    sheet = Image.new("RGBA", (cw * 5, ch * 2), (112, 168, 218, 255))
    sd = ImageDraw.Draw(sheet)
    f_small = _load_font(18)
    for i, k in enumerate(face_keys):
        col, row = i % 5, i // 5
        x0, y0 = col * cw, row * ch
        im = Image.open(os.path.join(out_dir, f"{k}.png")).convert("RGBA")
        sheet.alpha_composite(im, (x0 + (cw - im.width) // 2, y0))
        short = k.split("Face_")[-1]
        sd.rectangle([x0 + 6, y0 + 281, x0 + cw - 6, y0 + 309], fill=(32, 36, 46, 210))
        sd.text((x0 + cw // 2, y0 + 295), short, fill=(245, 245, 245, 255), font=f_small, anchor="mm")
    sheet.save(os.path.join(out_dir, "preview_v2_faces.png"))

    # 3. Side-by-side comparison v1 (draft) vs v2 (faithful)
    v1_full_p = os.path.join(V1_RES, "gph_mainMenuLocalMPWizard04.png")
    v1_face_p = os.path.join(V1_RES, "gph_Wizard04Face_idle01.png")
    v2_full_p = os.path.join(out_dir, "gph_mainMenuLocalMPWizard04.png")
    v2_face_p = os.path.join(out_dir, "gph_Wizard04Face_idle01.png")
    if all(os.path.exists(p) for p in (v1_full_p, v1_face_p, v2_full_p, v2_face_p)):
        v1_full = Image.open(v1_full_p).convert("RGBA")
        v2_full = Image.open(v2_full_p).convert("RGBA")
        v1_face = Image.open(v1_face_p).convert("RGBA")
        v2_face = Image.open(v2_face_p).convert("RGBA")

        cw2 = 540
        ch2 = 660 + 290 + 60
        cmp_im = Image.new("RGBA", (cw2 * 2 + 20, ch2), (124, 178, 228, 255))
        cd = ImageDraw.Draw(cmp_im)
        for idx, (full, face, title) in enumerate([
            (v1_full, v1_face, "DRAFT v1"),
            (v2_full, v2_face, "FAITHFUL v2"),
        ]):
            x = idx * (cw2 + 20)
            cd.rectangle([x + 12, 12, x + cw2 - 12, 48], fill=(32, 36, 46, 230))
            cd.text((x + cw2 // 2, 30), title, fill=(245, 245, 245, 255), font=font, anchor="mm")
            cmp_im.alpha_composite(full, (x + (cw2 - full.width) // 2, 56))
            cmp_im.alpha_composite(face, (x + (cw2 - face.width) // 2, 710))
        cmp_im.save(os.path.join(out_dir, "preview_v1_vs_v2.png"))


# ------------------------------------------------------------------ build

def main(out=DEFAULT_OUT):
    os.makedirs(out, exist_ok=True)
    meta = {}

    faces = {
        "gph_Wizard04Face_idle01": ("idle01", 0),
        "gph_Wizard04Face_idle02": ("idle02", 0),
        "gph_wizard04Face_action": ("action", -10),
        "gph_wizard04Face_cheer01": ("cheer01", -5),
        "gph_wizard04Face_cheer02": ("cheer02", 5),
        "gph_wizard04Face_laugh": ("laugh", 7),
        "gph_wizard04Face_preAction": ("preAction", -6),
        "gph_wizard04Face_preCast": ("preCast", 7),
        "gph_wizard04Face_startle01": ("startle01", 0),
        "gph_wizard04Face_startle02": ("startle02", 0),
    }
    for name, (expr, rot) in faces.items():
        c, _ = head(expr)
        meta[name] = c.save(os.path.join(out, f"{name}.png"), rot)

    for name, v in (
        ("gph_Wizard04Body", "body"),
        ("gph_Wizard04body_action", "body_action"),
        ("gph_Wizard04body_cheer", "body_cheer"),
        ("gph_Wizard04body_preAction", "body_preAction"),
    ):
        c, rot = body(v)
        meta[name] = c.save(os.path.join(out, f"{name}.png"), rot)

    meta["gph_Wizard04ArmFront"] = arm_front("ArmFront").save(os.path.join(out, "gph_Wizard04ArmFront.png"))
    meta["gph_wizard04ArmFront_cheer"] = arm_front("cheer").save(os.path.join(out, "gph_wizard04ArmFront_cheer.png"))
    meta["gph_Wizard04ArmBack"] = arm_back("ArmBack").save(os.path.join(out, "gph_Wizard04ArmBack.png"))
    meta["gph_wizard04ArmBack_action"] = arm_back("action").save(os.path.join(out, "gph_wizard04ArmBack_action.png"))

    hat = C(-0.05, -0.05, 0.05, 0.05)
    meta["gph_Wizard04Hat"] = hat.save(os.path.join(out, "gph_Wizard04Hat.png"))

    for i in range(12):
        meta[f"tail_{i}"] = tail(i).save(os.path.join(out, f"tail_{i}.png"))

    for k, v in meta.items():
        v["ppu"] = PPU

    # Menu portraits & info icon
    big = _compose_scene(out, meta, "gph_Wizard04Face_idle01", tail_frame=2)
    big = big.crop(big.getbbox())

    sleepy = _compose_scene(out, meta, "gph_Wizard04Face_idle02", tail_frame=2)
    sleepy = sleepy.crop(sleepy.getbbox())
    sleepy = ImageEnhance.Color(sleepy).enhance(0.45)
    sleepy = ImageEnhance.Brightness(sleepy).enhance(0.85)

    for name, (w, h, ppu), img in (
        ("gph_playerSelectWizard04Sleeping", (212, 267, 26), sleepy),
        ("gph_mainMenuLocalMPWizard04", (253, 322, 26), big),
        ("gph_menuChallengeItemWizard04", (110, 108, 26), big),
    ):
        _fit(img, w * 2, h * 2).save(os.path.join(out, f"{name}.png"))
        meta[name] = {"w": w * 2, "h": h * 2, "px": 0.5, "py": 0.5, "ppu": ppu * 2}

    hc, _ = head("idle01")
    h_im = hc.im.resize((max(1, hc.w // SS), max(1, hc.h // SS)), Image.LANCZOS)
    h_im = h_im.crop(h_im.getbbox())
    _fit(h_im, 49 * 2, 56 * 2, "center").save(os.path.join(out, "icn_gameInfoWizard04.png"))
    meta["icn_gameInfoWizard04"] = {"w": 98, "h": 112, "px": 0.5, "py": 0.5, "ppu": 52}

    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)

    with open(os.path.join(out, "pur03.txt"), "w", encoding="utf-8", newline="\n") as f:
        for name, m in meta.items():
            f.write(f"{name} {m['px']:.5f} {m['py']:.5f} {m['ppu']}\n")

    build_previews(out, meta)
    return meta


if __name__ == "__main__":
    main()
