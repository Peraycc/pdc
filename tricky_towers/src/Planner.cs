using System;
using System.Collections.Generic;

namespace PurBridge.Bot
{
    /// <summary>Axis-aligned box relative to the brick pivot (valid when the brick sits at a multiple of 90°).</summary>
    public struct Box
    {
        public float MinX, MinY, MaxX, MaxY;

        public Box(float minX, float minY, float maxX, float maxY)
        {
            MinX = minX; MinY = minY; MaxX = maxX; MaxY = maxY;
        }

        public float Area { get { return (MaxX - MinX) * (MaxY - MinY); } }

        /// <summary>Rotate 90° counter-clockwise around the pivot: (x, y) → (−y, x).</summary>
        public Box RotateCcw()
        {
            return new Box(-MaxY, MinX, -MinY, MaxX);
        }

        public override string ToString()
        {
            return string.Format("[{0:0.##},{1:0.##} .. {2:0.##},{3:0.##}]", MinX, MinY, MaxX, MaxY);
        }
    }

    public class Shape
    {
        public readonly List<Box> Boxes = new List<Box>();

        public Shape() { }
        public Shape(IEnumerable<Box> boxes) { Boxes.AddRange(boxes); }

        public Shape RotateCcw(int quarterTurns)
        {
            var s = new Shape(Boxes);
            int q = ((quarterTurns % 4) + 4) % 4;
            for (int k = 0; k < q; k++)
                for (int i = 0; i < s.Boxes.Count; i++)
                    s.Boxes[i] = s.Boxes[i].RotateCcw();
            return s;
        }

        public float MinX { get { float v = float.MaxValue; foreach (var b in Boxes) v = Math.Min(v, b.MinX); return v; } }
        public float MaxX { get { float v = float.MinValue; foreach (var b in Boxes) v = Math.Max(v, b.MaxX); return v; } }
        public float MinY { get { float v = float.MaxValue; foreach (var b in Boxes) v = Math.Min(v, b.MinY); return v; } }
        public float MaxY { get { float v = float.MinValue; foreach (var b in Boxes) v = Math.Max(v, b.MaxY); return v; } }

        public float Area { get { float a = 0; foreach (var b in Boxes) a += b.Area; return a; } }

        public float CentroidX
        {
            get
            {
                float a = 0, ax = 0;
                foreach (var b in Boxes) { a += b.Area; ax += b.Area * (b.MinX + b.MaxX) * 0.5f; }
                return a > 0 ? ax / a : 0;
            }
        }

        /// <summary>
        /// Real brick size: the falling brick's colliders are shrunk by the game (0.15) and S/Z are 0.98 tall.
        /// Round every box to whole half-cells around its centre.
        /// </summary>
        public Shape Normalized()
        {
            var s = new Shape();
            foreach (var b in Boxes)
            {
                float cx = (b.MinX + b.MaxX) * 0.5f, cy = (b.MinY + b.MaxY) * 0.5f;
                float w = Math.Max(0.5f, (float)Math.Round((b.MaxX - b.MinX) * 2) / 2);
                float h = Math.Max(0.5f, (float)Math.Round((b.MaxY - b.MinY) * 2) / 2);
                cx = (float)Math.Round(cx * 4) / 4;
                cy = (float)Math.Round(cy * 4) / 4;
                s.Boxes.Add(new Box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2));
            }
            return s;
        }

        /// <summary>Canonical signature to compare two shapes (cells rounded to 0.25).</summary>
        public string Signature()
        {
            var parts = new List<string>();
            foreach (var b in Boxes)
                parts.Add(R(b.MinX) + "," + R(b.MinY) + "," + R(b.MaxX) + "," + R(b.MaxY));
            parts.Sort(StringComparer.Ordinal);
            return string.Join(";", parts.ToArray());
        }

        private static string R(float v) { return (Math.Round(v * 4) / 4).ToString("0.##", System.Globalization.CultureInfo.InvariantCulture); }
    }

    /// <summary>Height profile of the tower: the highest solid point at every x (world units).</summary>
    public class Skyline
    {
        public const float NoSupport = -1e6f;
        public readonly float X0;
        public readonly float Dx;
        public readonly float[] H;

        public Skyline(float x0, float x1, float dx)
        {
            X0 = x0;
            Dx = dx;
            int n = Math.Max(2, (int)Math.Ceiling((x1 - x0) / dx) + 1);
            H = new float[n];
            for (int i = 0; i < n; i++) H[i] = NoSupport;
        }

        public Skyline Clone()
        {
            var s = new Skyline(X0, X0 + (H.Length - 1) * Dx, Dx);
            Array.Copy(H, s.H, H.Length);
            return s;
        }

        public int Index(float x) { return (int)Math.Round((x - X0) / Dx); }
        public float XAt(int i) { return X0 + i * Dx; }

        public float At(float x)
        {
            int i = Index(x);
            return (i < 0 || i >= H.Length) ? NoSupport : H[i];
        }

        public void AddSegment(float xa, float xb, float y)
        {
            int ia = Math.Max(0, (int)Math.Ceiling((xa - X0) / Dx - 1e-4));
            int ib = Math.Min(H.Length - 1, (int)Math.Floor((xb - X0) / Dx + 1e-4));
            for (int i = ia; i <= ib; i++) if (y > H[i]) H[i] = y;
        }

        /// <summary>Raises the profile to the upper boundary of a closed polygon (a collider outline in world space).</summary>
        public void AddPolygon(IList<float[]> pts)
        {
            int n = pts.Count;
            if (n < 2) return;
            for (int k = 0; k < n; k++)
            {
                var a = pts[k];
                var b = pts[(k + 1) % n];
                float xa = a[0], ya = a[1], xb = b[0], yb = b[1];
                if (xa > xb) { float t = xa; xa = xb; xb = t; t = ya; ya = yb; yb = t; }
                int ia = Math.Max(0, (int)Math.Ceiling((xa - X0) / Dx - 1e-4));
                int ib = Math.Min(H.Length - 1, (int)Math.Floor((xb - X0) / Dx + 1e-4));
                for (int i = ia; i <= ib; i++)
                {
                    float x = XAt(i);
                    float y = xb - xa < 1e-5f ? Math.Max(ya, yb) : ya + (yb - ya) * (x - xa) / (xb - xa);
                    if (y > H[i]) H[i] = y;
                }
            }
        }

        public float Max(float xa, float xb)
        {
            float m = NoSupport;
            int ia = Math.Max(0, (int)Math.Ceiling((xa - X0) / Dx - 1e-4));
            int ib = Math.Min(H.Length - 1, (int)Math.Floor((xb - X0) / Dx + 1e-4));
            for (int i = ia; i <= ib; i++) if (H[i] > m) m = H[i];
            return m;
        }

        public float Min(float xa, float xb)
        {
            float m = float.MaxValue;
            int ia = Math.Max(0, (int)Math.Ceiling((xa - X0) / Dx - 1e-4));
            int ib = Math.Min(H.Length - 1, (int)Math.Floor((xb - X0) / Dx + 1e-4));
            for (int i = ia; i <= ib; i++) if (H[i] < m) m = H[i];
            return m;
        }
    }

    /// <summary>Solid cells of the tower around its top, to find cavities and check sliding paths.</summary>
    public class Occupancy
    {
        public readonly float X0, Y0, D;
        public readonly int W, Hh;
        private readonly bool[] _c;

        public Occupancy(float x0, float x1, float y0, float y1, float d)
        {
            X0 = x0; Y0 = y0; D = d;
            W = Math.Max(1, (int)Math.Ceiling((x1 - x0) / d));
            Hh = Math.Max(1, (int)Math.Ceiling((y1 - y0) / d));
            _c = new bool[W * Hh];
        }

        // summed-area table: any box is checked with four lookups
        private int[] _sum;

        public bool Solid(int i, int j)
        {
            if (i < 0 || i >= W || j < 0 || j >= Hh) return false;
            return _c[j * W + i];
        }

        public float Top { get { return Y0 + Hh * D; } }

        private Occupancy(Occupancy o)
        {
            X0 = o.X0; Y0 = o.Y0; D = o.D; W = o.W; Hh = o.Hh;
            _c = (bool[])o._c.Clone();
        }

        public Occupancy Clone() { return new Occupancy(this); }

        public void AddBox(Box b)
        {
            AddPolygon(new List<float[]> { new[] { b.MinX, b.MinY }, new[] { b.MaxX, b.MinY }, new[] { b.MaxX, b.MaxY }, new[] { b.MinX, b.MaxY } });
        }

        private void Seal()
        {
            int w1 = W + 1;
            _sum = new int[w1 * (Hh + 1)];
            for (int j = 0; j < Hh; j++)
            {
                int row = 0;
                for (int i = 0; i < W; i++)
                {
                    if (_c[j * W + i]) row++;
                    _sum[(j + 1) * w1 + i + 1] = _sum[j * w1 + i + 1] + row;
                }
            }
        }

        /// <summary>Number of solid cells with i0..i1, j0..j1 (inclusive, clamped to the window).</summary>
        public int Count(int i0, int j0, int i1, int j1)
        {
            if (_sum == null) Seal();
            if (i0 < 0) i0 = 0;
            if (j0 < 0) j0 = 0;
            if (i1 > W - 1) i1 = W - 1;
            if (j1 > Hh - 1) j1 = Hh - 1;
            if (i0 > i1 || j0 > j1) return 0;
            int w1 = W + 1;
            return _sum[(j1 + 1) * w1 + i1 + 1] - _sum[j0 * w1 + i1 + 1] - _sum[(j1 + 1) * w1 + i0] + _sum[j0 * w1 + i0];
        }

        /// <summary>Solid below the skyline (down to the window bottom): for callers that only have a height profile.</summary>
        public static Occupancy FromSkyline(Skyline sky, float x0, float x1, float y0, float y1)
        {
            var o = new Occupancy(x0, x1, y0, y1, 0.1f);
            for (int i = 0; i < o.W; i++)
            {
                float x = x0 + (i + 0.5f) * o.D;
                float h = sky.Max(x - 0.049f, x + 0.049f);
                if (h <= Skyline.NoSupport / 2) continue;
                int jTop = (int)Math.Floor((h - y0) / o.D);
                for (int j = 0; j < Math.Min(o.Hh, jTop); j++) o._c[j * o.W + i] = true;
            }
            return o;
        }

        /// <summary>Marks every cell whose centre lies inside the polygon.</summary>
        public void AddPolygon(IList<float[]> pts)
        {
            _sum = null;
            int n = pts.Count;
            if (n < 3) return;
            float minX = float.MaxValue, maxX = float.MinValue, minY = float.MaxValue, maxY = float.MinValue;
            foreach (var p in pts)
            {
                minX = Math.Min(minX, p[0]); maxX = Math.Max(maxX, p[0]);
                minY = Math.Min(minY, p[1]); maxY = Math.Max(maxY, p[1]);
            }
            int i0 = Math.Max(0, (int)Math.Floor((minX - X0) / D)), i1 = Math.Min(W - 1, (int)Math.Ceiling((maxX - X0) / D));
            int j0 = Math.Max(0, (int)Math.Floor((minY - Y0) / D)), j1 = Math.Min(Hh - 1, (int)Math.Ceiling((maxY - Y0) / D));
            for (int j = j0; j <= j1; j++)
            {
                float y = Y0 + (j + 0.5f) * D;
                for (int i = i0; i <= i1; i++)
                {
                    float x = X0 + (i + 0.5f) * D;
                    if (Inside(pts, x, y)) _c[j * W + i] = true;
                }
            }
        }

        private static bool Inside(IList<float[]> pts, float x, float y)
        {
            bool inside = false;
            int n = pts.Count;
            for (int a = 0, b = n - 1; a < n; b = a++)
            {
                float xa = pts[a][0], ya = pts[a][1], xb = pts[b][0], yb = pts[b][1];
                if (((ya > y) != (yb > y)) && (x < (xb - xa) * (y - ya) / (yb - ya) + xa)) inside = !inside;
            }
            return inside;
        }

        /// <summary>
        /// Does the shape at this pivot touch any solid cell? The falling brick is narrower than its cells
        /// (horizontal margin), vertically only a hair of tolerance.
        /// </summary>
        public bool Overlaps(Shape s, float px, float py, float margin, float vMargin = 0.06f)
        {
            foreach (var b in s.Boxes)
            {
                float x0 = px + b.MinX + margin, x1 = px + b.MaxX - margin;
                float y0 = py + b.MinY + vMargin, y1 = py + b.MaxY - vMargin;
                int i0 = (int)Math.Floor((x0 - X0) / D), i1 = (int)Math.Floor((x1 - X0) / D);
                int j0 = (int)Math.Floor((y0 - Y0) / D), j1 = (int)Math.Floor((y1 - Y0) / D);
                if (Count(i0, j0, i1, j1) > 0) return true;
            }
            return false;
        }

        /// <summary>Is there something solid right above x (within dist of y)?</summary>
        public bool SolidAbove(float x, float y, float dist)
        {
            int i = (int)Math.Floor((x - X0) / D);
            int j0 = (int)Math.Floor((y + 0.01f - Y0) / D), j1 = (int)Math.Floor((y + dist - Y0) / D);
            return Count(i, j0, i, j1) > 0;
        }

        /// <summary>Lowers the shape from a free position until it would touch something; NaN if it starts blocked or falls out of the window.</summary>
        public float DropFrom(Shape s, float px, float py, float margin, float maxDrop)
        {
            if (Overlaps(s, px, py, margin)) return float.NaN;
            float step = D * 0.5f;
            float y = py;
            for (float d = 0; d < maxDrop; d += step)
            {
                float next = y - step;
                if (next + s.MinY < Y0) return float.NaN;
                if (Overlaps(s, px, next, margin)) return y + 0.04f; // the shrunk brick sinks a little, then grows back
                y = next;
            }
            return float.NaN;
        }

        /// <summary>Distance from y down to the first solid cell at x, or +inf when there is nothing within maxDist.</summary>
        public float GapBelow(float x, float y, float maxDist)
        {
            int i = (int)Math.Floor((x - X0) / D);
            if (i < 0 || i >= W) return float.PositiveInfinity;
            int jStart = (int)Math.Floor((y - Y0) / D);
            int jEnd = (int)Math.Floor((y - maxDist - Y0) / D);
            for (int j = Math.Min(Hh - 1, jStart); j >= Math.Max(0, jEnd); j--)
                if (_c[j * W + i]) return Math.Max(0f, y - (Y0 + (j + 1) * D));
            return float.PositiveInfinity;
        }
    }

    public enum GameKind { Race, Survival, Puzzle, Other }

    public enum SpellUse { None, Petrify, Ivy }

    /// <summary>
    /// Feature weights per game mode. Defaults are hand-tuned; a text file (mode.feature = value per line)
    /// overrides them — that is where weights fitted on human games go.
    /// </summary>
    public class Weights
    {
        public static readonly string[] Names =
        {
            "tip", "tipDepth", "margin", "precarious", "contact", "outside", "holes", "wells", "void", "slivers",
            "bump", "top", "dtop", "offCentre", "tallNarrow", "laserOver", "laserNear", "spire", "lean",
            "lowContact", "pieceTop", "windRisk", "windLean",
            "offGrid", "structTip", "counterweight", "leaning", "finish", "tuckDepth", "tuck",
        };
        public const int Tip = 0, TipDepth = 1, Margin = 2, Precarious = 3, Contact = 4, Outside = 5, Holes = 6, Wells = 7,
            Void = 8, Slivers = 9, Bump = 10, Top = 11, DTop = 12, OffCentre = 13, TallNarrow = 14, LaserOver = 15,
            LaserNear = 16, Spire = 17, Lean = 18, LowContact = 19, PieceTop = 20, WindRisk = 21, WindLean = 22,
            OffGrid = 23, StructTip = 24, Counterweight = 25, Leaning = 26, Finish = 27, TuckDepth = 28, TuckF = 29;
        public static int Count { get { return Names.Length; } }

        public static readonly Weights Default = MakeDefault();
        private readonly float[][] _w = new float[4][]; // by GameKind

        private static Weights MakeDefault()
        {
            var w = new Weights();
            for (int k = 0; k < 4; k++)
            {
                w._w[k] = new float[Count];
                w.Set(k, "tip", -25); w.Set(k, "tipDepth", -30); w.Set(k, "margin", 3); w.Set(k, "precarious", -16);
                w.Set(k, "contact", 1.5f); w.Set(k, "slivers", -3); w.Set(k, "lowContact", -6);
                w.Set(k, "windRisk", -8); w.Set(k, "windLean", -4);
                w.Set(k, "offGrid", -1.5f); w.Set(k, "structTip", -12); w.Set(k, "counterweight", 6); w.Set(k, "leaning", -3);
            }
            w.Set((int)GameKind.Race, "finish", 40);
            // race: wide, flat and centred; height comes by itself
            foreach (var k in new[] { (int)GameKind.Race, (int)GameKind.Other })
            {
                w.Set(k, "outside", -6); w.Set(k, "holes", -3); w.Set(k, "wells", -3); w.Set(k, "void", -5); w.Set(k, "bump", -1.5f);
                w.Set(k, "dtop", 0f); w.Set(k, "offCentre", -3); w.Set(k, "tallNarrow", -2.5f); w.Set(k, "spire", -6f); w.Set(k, "lean", -8);
            }
            int sv = (int)GameKind.Survival;
            w.Set(sv, "outside", -5); w.Set(sv, "holes", -5); w.Set(sv, "wells", -3); w.Set(sv, "void", -6); w.Set(sv, "bump", -1f);
            w.Set(sv, "dtop", -1f); w.Set(sv, "offCentre", -2); w.Set(sv, "tallNarrow", -1.5f); w.Set(sv, "spire", -2f); w.Set(sv, "lean", -8);
            // puzzle: everything under the laser, as low as possible; the space beside and below the floor counts too
            int pz = (int)GameKind.Puzzle;
            w.Set(pz, "holes", -6); w.Set(pz, "wells", -5); w.Set(pz, "void", -0.5f); w.Set(pz, "bump", -0.6f); w.Set(pz, "top", -2.5f);
            w.Set(pz, "laserOver", -100); w.Set(pz, "laserNear", -6); w.Set(pz, "pieceTop", -0.6f); w.Set(pz, "lowContact", -4);
            w.Set(pz, "offGrid", -2.5f); w.Set(pz, "counterweight", 8);

            // 0.9: fitted on the player's moves from replays (race: halfway between hand-set and fitted; puzzle: the clear signals).
            // The player builds wide and dense from the bottom up in the race, and in the puzzle fills the top under the laser
            // first and then hangs bricks down the sides — not the other way round.
            foreach (var k in new[] { (int)GameKind.Race, (int)GameKind.Other })
            {
                w.Set(k, "tip", -23); w.Set(k, "margin", 2); w.Set(k, "contact", 0.7f); w.Set(k, "outside", -5.6f); w.Set(k, "holes", -2.2f);
                w.Set(k, "wells", -2.7f); w.Set(k, "void", -4.5f); w.Set(k, "slivers", -2); w.Set(k, "bump", -0.9f); w.Set(k, "top", -0.4f);
                w.Set(k, "dtop", -0.4f); w.Set(k, "offCentre", -2.1f); w.Set(k, "tallNarrow", -2.1f); w.Set(k, "spire", -3.5f);
                w.Set(k, "lowContact", -5.2f); w.Set(k, "pieceTop", 0.35f); w.Set(k, "offGrid", -1.1f); w.Set(k, "structTip", -9.3f);
            }
            w.Set(pz, "tip", -20); w.Set(pz, "margin", 0.5f); w.Set(pz, "contact", 0.9f); w.Set(pz, "holes", -3); w.Set(pz, "void", -1.2f);
            w.Set(pz, "top", -3); w.Set(pz, "tallNarrow", -1); w.Set(pz, "lowContact", -2.5f); w.Set(pz, "pieceTop", 1.0f);
            w.Set(pz, "offGrid", -1.2f); w.Set(pz, "structTip", -6);

            // 0.10: second fit (≈ 225 puzzle and 190 Tallest moves, checked on held-out moves). Only the preferences
            // about shape are taken; the player's tolerance for "tipping" placements is not — the model cannot see the
            // friction and precision that make those hold for a person, and for Pur they cost lives.
            w.Set(pz, "offGrid", -4.5f); w.Set(pz, "contact", 2.2f); w.Set(pz, "structTip", -8);
            int ot = (int)GameKind.Other; // the Tallest mode of TrickyMultiplayerPlus and anything unknown
            w.Set(ot, "void", -5.5f); w.Set(ot, "wells", -4f); w.Set(ot, "slivers", -3f);
            // 0.11: deep tucks beside a tower of loose bricks (not the puzzle's pillars)
            // and any tuck there: people tuck 1–2% of bricks in race and survival, Pur 7%, and half of hers were lost
            foreach (var k in new[] { (int)GameKind.Race, (int)GameKind.Survival, (int)GameKind.Other }) w.Set(k, "tuckDepth", -0.6f);
            // survival, first fit (≈ 200 moves of the player): the player does not keep to the centre and minds holes less
            w.Set(sv, "offCentre", -0.5f); w.Set(sv, "holes", -3.5f);
            w.Set((int)GameKind.Race, "tuck", -4); w.Set((int)GameKind.Survival, "tuck", -5); w.Set(ot, "tuck", -3);
            return w;
        }

        public Weights Clone()
        {
            var c = new Weights();
            for (int k = 0; k < 4; k++) c._w[k] = (float[])_w[k].Clone();
            return c;
        }

        public void Set(int kind, string name, float v)
        {
            int i = Array.IndexOf(Names, name);
            if (i >= 0) _w[kind][i] = v;
        }

        public float Get(GameKind kind, int feature) { return _w[(int)kind][feature]; }

        public float Score(GameKind kind, SpellUse spell, float[] f)
        {
            var w = _w[(int)kind];
            float s = 0;
            bool finisher = f.Length > Finish && f[Finish] > 0;
            for (int i = 0; i < f.Length; i++)
            {
                float wi = w[i];
                // the brick that wins the race only has to hold for the countdown: the tower's future does not matter
                if (finisher && (i == Holes || i == Wells || i == Bump || i == Spire || i == Lean || i == OffCentre || i == TallNarrow
                    || i == Void || i == OffGrid || i == Slivers || i == DTop || i == Leaning)) wi *= 0.2f;
                if (spell == SpellUse.Petrify && (i == Tip || i == TipDepth || i == Precarious || i == Void || i == Lean || i == WindRisk || i == LowContact || i == StructTip)) wi *= 0.1f;
                if (spell == SpellUse.Petrify && i == Slivers) wi *= 0.5f;
                if (spell == SpellUse.Ivy && (i == Tip || i == TipDepth)) wi *= 0.4f;
                if (spell == SpellUse.Ivy && i == Precarious) wi *= 0.3f;
                if (spell == SpellUse.Ivy && i == Contact) wi *= 1.5f;
                s += wi * f[i];
            }
            return s;
        }

        /// <summary>Lines like "race.holes = -3"; unknown names are ignored. Returns a copy of the defaults with overrides.</summary>
        public static Weights Load(string text)
        {
            var w = Default.Clone();
            foreach (var raw in text.Split('\n'))
            {
                var line = raw.Trim();
                if (line.Length == 0 || line.StartsWith("#")) continue;
                int eq = line.IndexOf('=');
                int dot = line.IndexOf('.');
                if (eq < 0 || dot < 0 || dot > eq) continue;
                string mode = line.Substring(0, dot).Trim().ToLowerInvariant();
                string name = line.Substring(dot + 1, eq - dot - 1).Trim();
                float v;
                if (!float.TryParse(line.Substring(eq + 1).Trim(), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out v)) continue;
                int k = mode == "race" ? 0 : mode == "survival" ? 1 : mode == "puzzle" ? 2 : mode == "other" ? 3 : -1;
                if (k >= 0) w.Set(k, name, v);
            }
            return w;
        }

        public string ToText()
        {
            var sb = new System.Text.StringBuilder();
            string[] modes = { "race", "survival", "puzzle", "other" };
            for (int k = 0; k < 4; k++)
                for (int i = 0; i < Count; i++)
                    if (_w[k][i] != 0) sb.Append(modes[k]).Append('.').Append(Names[i]).Append(" = ").Append(_w[k][i].ToString(System.Globalization.CultureInfo.InvariantCulture)).Append('\n');
            return sb.ToString();
        }
    }

    public class PlanContext
    {
        public GameKind Kind = GameKind.Race;
        public float FloorLeft, FloorRight, FloorTop;
        /// <summary>Finish line (race) or laser line (puzzle) height above the floor top; NaN if unknown.</summary>
        public float TargetHeight = float.NaN;
        public float MoveStep = 0.5f;
        public float NudgeStep = 1f;
        /// <summary>The game drops a nudged brick onto the whole-unit grid of the tower (local y).</summary>
        public bool NudgeSnap = true;
        /// <summary>World y of local y = 0 of the tower (for the nudge snap).</summary>
        public float LocalOffsetY;
        /// <summary>Where the brick pivot may go (the game's horizontal move limit). NaN → floor ± Reach.</summary>
        public float RangeLeft = float.NaN, RangeRight = float.NaN;
        public float Reach = 3f;
        /// <summary>The falling brick is narrower than when it rests (the game shrinks it by 0.15).</summary>
        public float Margin = 0.08f;
        public bool AllowTucks = true;
        /// <summary>Spell put on the current brick: changes what is risky (stone does not fall, ivy holds).</summary>
        public SpellUse Spell = SpellUse.None;
        /// <summary>Wind on the tower top (race pro): sign = direction it pushes (+ right), 0..1 strength.</summary>
        public float Wind;
        /// <summary>Height of the brick pivot when planning starts (NaN → above everything).</summary>
        public float StartY = float.NaN;
        /// <summary>Race finish line in world y (NaN when there is none).</summary>
        public float FinishY = float.NaN;
        /// <summary>Who rests on whom: weight, centres of mass, levers, ivy (optional).</summary>
        public Structure Struct;
        public Weights Weights;

        public PlanContext Clone() { return (PlanContext)MemberwiseClone(); }

        public float PivotMin(Shape s) { return float.IsNaN(RangeLeft) ? FloorLeft - Reach - s.MaxX : RangeLeft; }
        public float PivotMax(Shape s) { return float.IsNaN(RangeRight) ? FloorRight + Reach - s.MinX : RangeRight; }
    }

    public class Candidate
    {
        public int QuarterTurns;   // CCW quarter turns from the current orientation
        public int Steps;          // half-steps (MoveStep) from the current pivot x to the drop column
        public float PivotX, PivotY;
        public Shape Shape;
        public float Score;
        public float TopAfter;
        public float Holes, Bumpiness, SupportMargin, Void, Contact, Wells;
        /// <summary>Hangs over its support edge but the far end is pinned under something (a lever in a notch).</summary>
        public bool Anchored;
        /// <summary>Tied by ivy to bricks it touches; leaning on a neighbour; wins the race.</summary>
        public bool Fused, Leaning, Finisher;
        /// <summary>Best score of the next brick after this one (lookahead), NaN when not looked at.</summary>
        public float NextScore = float.NaN;
        public bool Valid;
        public string Note = "";
        public float[] Features;
        // tuck: drop at DropX down to TuckY, then nudge TuckNudges times (sign = direction) into PivotX
        public bool Tuck;
        public float DropX, TuckY, TuckWindow;
        public int TuckNudges;

        public override string ToString()
        {
            return string.Format("q={0} x={1:0.##} y={2:0.##} score={3:0.##} top={4:0.##} holes={5:0.##} wells={6:0.##} bump={7:0.##} margin={8:0.##} void={9:0.##} contact={10:0.##}{11} {12}",
                QuarterTurns, PivotX, PivotY, Score, TopAfter, Holes, Wells, Bumpiness, SupportMargin, Void, Contact,
                Tuck ? string.Format(" tuck from {0:0.##} at {1:0.##} x{2}", DropX, TuckY, TuckNudges) : "", Note);
        }
    }

    /// <summary>
    /// Brick placement planner. For every rotation and reachable column the brick is dropped onto the skyline;
    /// with an occupancy grid it also tries sliding the brick sideways with nudges into cavities under overhangs.
    /// Pure geometry, no Unity types.
    /// </summary>
    public static class Planner
    {
        private const float ContactGap = 0.12f;

        public static Occupancy BuildOccupancy(Skyline sky, PlanContext ctx, IEnumerable<IList<float[]>> polygons)
        {
            float top = float.MinValue, bottom = float.MaxValue, lowest = float.MaxValue;
            float l = ctx.FloorLeft - 8, r = ctx.FloorRight + 8;
            if (!float.IsNaN(ctx.RangeLeft)) l = Math.Min(l, ctx.RangeLeft - 3);
            if (!float.IsNaN(ctx.RangeRight)) r = Math.Max(r, ctx.RangeRight + 3);
            for (int i = 0; i < sky.H.Length; i++)
            {
                float h = sky.H[i];
                if (h <= Skyline.NoSupport / 2) continue;
                top = Math.Max(top, h);
                bottom = Math.Min(bottom, h);
            }
            var list = new List<IList<float[]>>(polygons);
            foreach (var p in list) foreach (var v in p) lowest = Math.Min(lowest, v[1]);
            if (top < bottom) { top = ctx.FloorTop; bottom = ctx.FloorTop; }
            // down to the lowest solid thing (puzzle pillars reach far below the floor top), but not endlessly
            float y0 = Math.Max(Math.Min(bottom - 4f, lowest - 0.5f), top - 34f);
            var occ = new Occupancy(l, r, y0, top + 8f, 0.1f);
            foreach (var p in list) occ.AddPolygon(p);
            return occ;
        }

        /// <summary>
        /// Where a shape (one rotation) ends up when let go at any column/height: for every reachable pivot column
        /// (MoveStep apart) and every height (0.05 apart) whether the shape fits there and where it lands from there.
        /// </summary>
        private class FallMap
        {
            public float X0, Dx, Y0, Dy = 0.05f;
            public int Nx, Ny;
            public bool[] Free;
            public float[] Land; // NaN: blocked; -inf: falls out of the world (lost)

            public float X(int ix) { return X0 + ix * Dx; }
            public float Y(int iy) { return Y0 + iy * Dy; }
            public int IY(float y) { return (int)Math.Round((y - Y0) / Dy); }
            public bool IsFree(int ix, int iy) { return ix >= 0 && ix < Nx && iy >= 0 && iy < Ny && Free[iy * Nx + ix]; }
            public float LandAt(int ix, int iy) { return (ix < 0 || ix >= Nx || iy < 0 || iy >= Ny) ? float.NaN : Land[iy * Nx + ix]; }

            public static FallMap Build(Shape s, Occupancy occ, float x0, int nx, float dx, float startY, PlanContext ctx)
            {
                var m = new FallMap { X0 = x0, Dx = dx, Nx = nx };
                m.Y0 = occ.Y0 - s.MinY + 0.05f;
                float y1 = Math.Max(startY, occ.Top - s.MinY);
                m.Ny = Math.Max(2, (int)Math.Ceiling((y1 - m.Y0) / m.Dy) + 1);
                m.Free = new bool[m.Nx * m.Ny];
                m.Land = new float[m.Nx * m.Ny];
                for (int ix = 0; ix < m.Nx; ix++)
                {
                    float px = m.X(ix);
                    for (int iy = 0; iy < m.Ny; iy++)
                    {
                        int k = iy * m.Nx + ix;
                        bool free = !occ.Overlaps(s, px, m.Y(iy), ctx.Margin);
                        m.Free[k] = free;
                        if (!free) m.Land[k] = float.NaN;
                        else if (iy == 0) m.Land[k] = float.NegativeInfinity;
                        else if (!m.Free[k - m.Nx]) m.Land[k] = m.Y(iy) + 0.04f; // the shrunk brick sinks a little, then grows back
                        else m.Land[k] = m.Land[k - m.Nx];
                    }
                }
                return m;
            }
        }

        public static List<Candidate> Evaluate(Shape current, float pivotX, Skyline sky, PlanContext ctx, Occupancy occ = null, bool allRotations = true)
        {
            var list = new List<Candidate>();
            var seen = new HashSet<string>();
            int maxQ = allRotations ? 4 : 1;
            float wellsBefore = NarrowWells(sky, ctx);
            if (occ == null) occ = SkyOccupancy(sky, ctx);
            float skyTop = TopOf(sky, ctx);
            for (int q = 0; q < maxQ; q++)
            {
                var shape = current.RotateCcw(q);
                if (!seen.Add(shape.Signature())) continue; // O and I repeat after 90/180 degrees
                int minSteps = (int)Math.Ceiling((ctx.PivotMin(shape) - pivotX) / ctx.MoveStep - 1e-3);
                int maxSteps = (int)Math.Floor((ctx.PivotMax(shape) - pivotX) / ctx.MoveStep + 1e-3);
                if (maxSteps < minSteps) continue;
                float startY = float.IsNaN(ctx.StartY) ? skyTop + 3f - shape.MinY : ctx.StartY;
                var map = FallMap.Build(shape, occ, pivotX + minSteps * ctx.MoveStep, maxSteps - minSteps + 1, ctx.MoveStep, startY, ctx);
                int iyS = Math.Min(map.Ny - 1, map.IY(startY));
                var straight = new float[map.Nx];
                for (int ix = 0; ix < map.Nx; ix++)
                {
                    straight[ix] = map.LandAt(ix, iyS);
                    float land = straight[ix];
                    if (float.IsNaN(land) || float.IsNegativeInfinity(land)) continue;
                    var c = Place(shape, map.X(ix), sky, ctx, occ, land, wellsBefore);
                    c.QuarterTurns = q;
                    c.Steps = minSteps + ix;
                    c.DropX = c.PivotX;
                    if (c.Valid) list.Add(c);
                }
                if (ctx.AllowTucks)
                    AddTucks(shape, q, minSteps, map, iyS, straight, sky, ctx, occ, wellsBefore, list);
            }
            list.Sort((a, b) => b.Score.CompareTo(a.Score));
            return list;
        }

        private static Occupancy SkyOccupancy(Skyline sky, PlanContext ctx)
        {
            float top = TopOf(sky, ctx);
            float l = ctx.FloorLeft - 8, r = ctx.FloorRight + 8;
            if (!float.IsNaN(ctx.RangeLeft)) l = Math.Min(l, ctx.RangeLeft - 3);
            if (!float.IsNaN(ctx.RangeRight)) r = Math.Max(r, ctx.RangeRight + 3);
            return Occupancy.FromSkyline(sky, l, r, Math.Max(ctx.FloorTop - 6f, top - 34f), top + 8f);
        }

        /// <summary>
        /// Let the brick fall in a column and push it sideways with a nudge (one or two cells) at some height:
        /// into a notch in a pillar, under an overhang, into a slot in the floor. Every distinct landing that a
        /// straight drop cannot reach becomes a candidate; the nudge height is the middle of the window where it works.
        /// </summary>
        private static void AddTucks(Shape shape, int q, int minSteps, FallMap map, int iyS, float[] straight,
            Skyline sky, PlanContext ctx, Occupancy occ, float wellsBefore, List<Candidate> list)
        {
            int nh = Math.Max(1, (int)Math.Round(ctx.NudgeStep / ctx.MoveStep));
            float near = Math.Max(2f, shape.MaxX - shape.MinX) + 2.5f;
            var best = new Dictionary<long, int[]>(); // landing key → {ix, k, iyTop, iyBottom}
            var landOf = new Dictionary<long, float>();
            for (int ix = 0; ix < map.Nx; ix++)
            {
                float x = map.X(ix);
                if (x < ctx.FloorLeft - near || x > ctx.FloorRight + near) continue;
                // the straight fall path in this column: from the start height down to where it lands
                float sLand = straight[ix];
                if (float.IsNaN(sLand)) continue;
                int iyEnd = float.IsNegativeInfinity(sLand) ? 0 : Math.Max(0, map.IY(sLand - 0.04f));
                for (int k = -2; k <= 2; k++)
                {
                    if (k == 0) continue;
                    int ix2 = ix + k * nh;
                    if (ix2 < 0 || ix2 >= map.Nx) continue;
                    long runKey = long.MinValue;
                    int runTop = -1;
                    for (int iy = iyS; iy >= iyEnd - 1; iy--)
                    {
                        long key = long.MinValue;
                        if (iy >= iyEnd)
                        {
                            bool clear = true;
                            int dir = Math.Sign(k);
                            for (int s = 1; s <= Math.Abs(k) * nh && clear; s++) if (!map.IsFree(ix + dir * s, iy)) clear = false;
                            if (clear)
                            {
                                int iy2 = iy;
                                if (ctx.NudgeSnap) iy2 = map.IY(SnapY(map.Y(iy), ctx.LocalOffsetY));
                                float l2 = map.IsFree(ix2, iy2) ? map.LandAt(ix2, iy2) : float.NaN;
                                float s2 = straight[ix2];
                                bool reachable = !float.IsNaN(l2) && !float.IsNegativeInfinity(l2);
                                bool newPlace = float.IsNaN(s2) || float.IsNegativeInfinity(s2) || l2 < s2 - 0.3f;
                                if (reachable && newPlace)
                                {
                                    key = ((long)ix2 << 32) | (uint)(int)Math.Round(l2 * 20);
                                    landOf[key] = l2;
                                }
                            }
                        }
                        if (key != runKey)
                        {
                            // close the previous run
                            if (runKey != long.MinValue)
                            {
                                int[] have;
                                int len = runTop - iy;
                                // two nudges come ~0.1 s apart (the brick falls ~0.25 between them): only with a tall window
                                bool usable = Math.Abs(k) == 1 ? len >= 2 : len >= 8;
                                // the same landing: fewer nudges first, then the taller window
                                if (usable && (!best.TryGetValue(runKey, out have) || Math.Abs(have[1]) > Math.Abs(k)
                                    || (Math.Abs(have[1]) == Math.Abs(k) && have[2] - have[3] < len)))
                                    best[runKey] = new[] { ix, k, runTop, iy + 1 };
                            }
                            runKey = key;
                            runTop = iy;
                        }
                    }
                }
            }
            foreach (var kv in best)
            {
                int ix = kv.Value[0], k = kv.Value[1], top = kv.Value[2], bottom = kv.Value[3];
                if (top - bottom < 1) continue;
                int ix2 = ix + k * nh;
                var c = Place(shape, map.X(ix2), sky, ctx, occ, landOf[kv.Key], wellsBefore);
                if (!c.Valid) continue;
                c.QuarterTurns = q;
                c.Steps = minSteps + ix;
                c.Tuck = true;
                c.DropX = map.X(ix);
                c.TuckY = map.Y((top + bottom) / 2);
                c.TuckNudges = k;
                c.TuckWindow = (top - bottom) * map.Dy;
                // a narrow window is hard to hit at full speed: a little less attractive
                // a narrow window is harder to hit: a double nudge needs a tall one (checked above), a single one may be tight —
                // players thread long bricks into one-cell notches all the time
                // deep tucks: the brick slides down beside the tower and is pushed in far below its top. Against the
                // static pillars of a puzzle that is the way to build; beside a tower of loose bricks any sway or a late
                // nudge loses it (survival 0.10: four of six lost bricks were tucks 10–20 below the top)
                float depth = TopOf(sky, ctx) - (c.PivotY + shape.MaxY);
                c.Features[Weights.TuckDepth] = Math.Min(20f, Math.Max(0f, depth - 2f));
                c.Features[Weights.TuckF] = 1f;
                c.Score = (ctx.Weights ?? Weights.Default).Score(ctx.Kind, ctx.Spell, c.Features);
                if (c.TuckWindow < 0.3f) c.Score -= (0.3f - c.TuckWindow) * (Math.Abs(k) == 1 ? 8f : 16f);
                list.Add(c);
            }
        }

        /// <summary>The game's nudge snap: local y goes down to the whole unit when the fraction is ≤ 0.5.</summary>
        public static float SnapY(float worldY, float localOffsetY)
        {
            float local = worldY - localOffsetY;
            float f = (float)Math.Floor(local);
            return (local - f) <= 0.5f ? f + localOffsetY : worldY;
        }

        /// <summary>Place the shape at pivot x; landing height from the skyline (straight drop) or given (tuck).</summary>
        public static Candidate Place(Shape shape, float px, Skyline sky, PlanContext ctx, Occupancy occ = null, float landingY = float.NaN, float wellsBefore = float.NaN)
        {
            var c = new Candidate { Shape = shape, PivotX = px };
            float eps = ctx.Margin;

            float py = landingY;
            if (float.IsNaN(py))
            {
                py = Skyline.NoSupport;
                foreach (var b in shape.Boxes)
                {
                    float top = sky.Max(px + b.MinX + eps, px + b.MaxX - eps);
                    if (top <= Skyline.NoSupport / 2) continue;
                    py = Math.Max(py, top - b.MinY);
                }
                if (py <= Skyline.NoSupport / 2) { c.Valid = false; c.Note = "no support"; return c; }
            }
            c.PivotY = py;

            // contact, holes and hanging over the void along the bottom of every box
            float contactLen = 0, holes = 0, voidLen = 0;
            float spanL = float.MaxValue, spanR = float.MinValue;
            float slivers = 0;
            foreach (var b in shape.Boxes)
            {
                float yBottom = py + b.MinY;
                int ia = Math.Max(0, (int)Math.Ceiling((px + b.MinX + eps - sky.X0) / sky.Dx));
                int ib = Math.Min(sky.H.Length - 1, (int)Math.Floor((px + b.MaxX - eps - sky.X0) / sky.Dx));
                float run = 0;
                bool boxTouches = false;
                var runs = new List<float>();
                for (int i = ia; i <= ib; i++)
                {
                    float x = sky.XAt(i);
                    if (IsCoveredBelow(shape, b, x - px)) { if (run > 0) runs.Add(run); run = 0; continue; }
                    float gap;
                    if (occ != null) gap = occ.GapBelow(x, yBottom + 0.05f, 3.2f) - 0.05f;
                    else gap = sky.H[i] <= Skyline.NoSupport / 2 ? float.PositiveInfinity : yBottom - sky.H[i];
                    if (float.IsPositiveInfinity(gap) || gap > 3f) { voidLen += sky.Dx; run += sky.Dx; continue; }
                    if (run > 0) runs.Add(run);
                    run = 0;
                    if (gap < ContactGap)
                    {
                        contactLen += sky.Dx;
                        boxTouches = true;
                        spanL = Math.Min(spanL, x);
                        spanR = Math.Max(spanR, x);
                    }
                    else holes += Math.Min(gap, 3f) * sky.Dx;
                }
                if (run > 0) runs.Add(run);
                // a box hanging over an edge by less than a cell: off the grid by half a cell
                if (boxTouches) foreach (var rl in runs) if (rl > 0.1f && rl < 0.9f) slivers += 1f;
            }
            c.Contact = contactLen;
            c.Holes = holes;
            c.Void = voidLen;
            float comX = px + shape.CentroidX;
            c.SupportMargin = spanR >= spanL ? Math.Min(comX - spanL, spanR - comX) : -5f;
            if (contactLen < 0.05f) { c.Valid = false; c.Note = "no contact"; return c; }
            // a lever: it hangs over a support edge, but the other end is pinned under something (a notch in a pillar,
            // an overhang) so it cannot swing up — that holds like a shelf
            if (c.SupportMargin < 0.3f && occ != null && spanR >= spanL && contactLen >= 0.6f)
            {
                bool pinnedLeft = false, pinnedRight = false;
                foreach (var b in shape.Boxes)
                {
                    float yTop = py + b.MaxY;
                    for (float x = px + b.MinX + 0.15f; x <= px + b.MaxX - 0.15f; x += 0.2f)
                    {
                        if (!occ.SolidAbove(x, yTop, 0.15f)) continue;
                        if (x < spanR - 0.3f) pinnedLeft = true;
                        if (x > spanL + 0.3f) pinnedRight = true;
                    }
                }
                if ((comX > spanR - 0.3f && pinnedLeft) || (comX < spanL + 0.3f && pinnedRight))
                {
                    c.Anchored = true;
                    c.SupportMargin = 0.3f;
                }
            }

            // the whole tower: does this brick make something tip, or hold something up as a counterweight?
            float structTip = 0, counter = 0;
            if (ctx.Struct != null)
            {
                var boxes = new List<Box>();
                foreach (var b in shape.Boxes) boxes.Add(new Box(px + b.MinX, py + b.MinY, px + b.MaxX, py + b.MaxY));
                var body = Body.FromBoxes(boxes, ctx.Spell == SpellUse.Petrify, ctx.Spell == SpellUse.Ivy);
                var r = ctx.Struct.With(body);
                float delta = r.Tip - ctx.Struct.BaseTip;
                structTip = Math.Max(0f, delta);
                counter = Math.Max(0f, -delta);
                c.Fused = r.Fused;
                c.Leaning = r.Leaning && c.SupportMargin < 0;
                if (r.Pinned) { c.Anchored = true; c.SupportMargin = Math.Max(c.SupportMargin, 0.3f); }
                else if (r.Fused) c.SupportMargin = Math.Max(c.SupportMargin, Math.Min(1f, r.Margin));
                else if (c.Leaning) c.SupportMargin = 0.05f;
            }

            // the surface after placement
            var after = sky.Clone();
            foreach (var b in shape.Boxes)
                after.AddSegment(px + b.MinX, px + b.MaxX, py + b.MaxY);
            float topBefore = TopOf(sky, ctx) - ctx.FloorTop;
            float topAfter = TopOf(after, ctx) - ctx.FloorTop;
            c.TopAfter = topAfter;
            c.Bumpiness = Bumpiness(after, ctx);
            if (float.IsNaN(wellsBefore)) wellsBefore = NarrowWells(sky, ctx);
            c.Wells = NarrowWells(after, ctx) - wellsBefore;

            // features → weighted score (weights per mode, see Weights; trainable from human games)
            var f = new float[Weights.Count];
            float m = c.SupportMargin;
            if (m < 0) { f[Weights.Tip] = 1; f[Weights.TipDepth] = Math.Min(2f, -m); }
            else { f[Weights.Margin] = Math.Min(m, 1f); f[Weights.Precarious] = Math.Max(0f, 0.35f - m); }
            f[Weights.Contact] = contactLen;
            float centre = (ctx.FloorLeft + ctx.FloorRight) * 0.5f;
            float halfFloor = Math.Max(1f, (ctx.FloorRight - ctx.FloorLeft) * 0.5f);
            f[Weights.Outside] = Math.Max(0f, Math.Max(ctx.FloorLeft - comX, comX - ctx.FloorRight));
            f[Weights.Holes] = holes;
            f[Weights.Wells] = c.Wells;
            f[Weights.Void] = voidLen;
            f[Weights.Slivers] = slivers;
            f[Weights.Bump] = c.Bumpiness;
            f[Weights.Top] = topAfter;
            f[Weights.DTop] = topAfter - topBefore;
            f[Weights.OffCentre] = Math.Abs(comX - centre) / halfFloor;
            float shapeW = shape.MaxX - shape.MinX, shapeH = shape.MaxY - shape.MinY;
            f[Weights.TallNarrow] = shapeH > shapeW * 2.5f ? 1f : 0f;
            if (!float.IsNaN(ctx.TargetHeight))
            {
                float pieceTop = py + shape.MaxY - ctx.FloorTop;
                if (pieceTop > ctx.TargetHeight - 0.05f) f[Weights.LaserOver] = 1f + (pieceTop - ctx.TargetHeight);
                else f[Weights.LaserNear] = Math.Max(0f, pieceTop - (ctx.TargetHeight - 1.5f));
            }
            f[Weights.Spire] = Spire(after, ctx, topAfter);
            float lean = Lean(after, ctx, centre, halfFloor);
            f[Weights.Lean] = lean * lean;
            f[Weights.LowContact] = Math.Max(0f, 1f - contactLen);
            f[Weights.StructTip] = structTip;
            f[Weights.Counterweight] = Math.Min(3f, counter);
            f[Weights.Leaning] = c.Leaning ? 1f : 0f;
            // half a cell off the floor's grid: wastes space and leaves slivers (people line bricks up with the cells)
            foreach (var b in shape.Boxes)
            {
                float g = px + b.MinX - ctx.FloorLeft;
                if (Math.Abs(g - (float)Math.Round(g)) > 0.25f) { f[Weights.OffGrid] = 1f; break; }
            }
            if (!float.IsNaN(ctx.FinishY) && py + shape.MaxY >= ctx.FinishY + 0.2f && c.SupportMargin > -0.05f)
            {
                f[Weights.Finish] = 1f;
                c.Finisher = true;
            }
            f[Weights.PieceTop] = Math.Max(0f, py + shape.MaxY - ctx.FloorTop);
            if (ctx.Wind != 0)
            {
                // wind pushes the top rows toward its side: a brick must not lean that way over its support,
                // and the tower must not grow toward the leeward side
                float dir = Math.Sign(ctx.Wind), str = Math.Min(1f, Math.Abs(ctx.Wind));
                float lee = spanR >= spanL ? (dir > 0 ? spanR - comX : comX - spanL) : -1f;
                if (c.Anchored) lee = Math.Max(lee, 0.5f);
                f[Weights.WindRisk] = str * Math.Max(0f, 0.7f - lee);
                float signedLean = LeanSigned(after, ctx, centre, halfFloor);
                f[Weights.WindLean] = str * Math.Max(0f, signedLean * dir);
            }
            c.Features = f;
            c.Score = (ctx.Weights ?? Weights.Default).Score(ctx.Kind, ctx.Spell, f);
            c.Valid = true;
            return c;
        }

        /// <summary>How thin the top of the tower is: 3 − width of everything within 1.5 of the top (0 when wide).</summary>
        private static float Spire(Skyline after, PlanContext ctx, float topAfter)
        {
            if (topAfter < 3f) return 0f;
            float topW = topAfter + ctx.FloorTop;
            float l = ctx.FloorLeft - 6, r = ctx.FloorRight + 6;
            int ia = Math.Max(0, after.Index(l)), ib = Math.Min(after.H.Length - 1, after.Index(r));
            float width = 0;
            for (int i = ia; i <= ib; i++) if (after.H[i] >= topW - 1.5f) width += after.Dx;
            return Math.Max(0f, 3f - width);
        }

        /// <summary>How far the tower's mass (area under the skyline) sits from the floor centre, in half-floors.</summary>
        private static float Lean(Skyline after, PlanContext ctx, float centre, float halfFloor)
        {
            return Math.Abs(LeanSigned(after, ctx, centre, halfFloor));
        }

        private static float LeanSigned(Skyline after, PlanContext ctx, float centre, float halfFloor)
        {
            float l = ctx.FloorLeft - 6, r = ctx.FloorRight + 6;
            int ia = Math.Max(0, after.Index(l)), ib = Math.Min(after.H.Length - 1, after.Index(r));
            double a = 0, ax = 0;
            for (int i = ia; i <= ib; i++)
            {
                float h = after.H[i] - ctx.FloorTop;
                if (after.H[i] <= Skyline.NoSupport / 2 || h <= 0) continue;
                a += h; ax += h * after.XAt(i);
            }
            if (a <= 0) return 0f;
            return (float)((ax / a - centre) / halfFloor);
        }

        private static float TopOf(Skyline sky, PlanContext ctx)
        {
            float l = ctx.FloorLeft - 8, r = ctx.FloorRight + 8;
            float m = sky.Max(l, r);
            return m <= Skyline.NoSupport / 2 ? ctx.FloorTop : m;
        }

        /// <summary>True if another box of the same shape lies directly below box b at local x.</summary>
        private static bool IsCoveredBelow(Shape shape, Box b, float localX)
        {
            foreach (var o in shape.Boxes)
                if (o.MaxY <= b.MinY + 0.01f && o.MaxY > b.MinY - 0.6f && localX > o.MinX && localX < o.MaxX)
                    return true;
            return false;
        }

        /// <summary>Sum of height jumps between 0.5-wide columns over the supported part of the tower.</summary>
        public static float Bumpiness(Skyline sky, PlanContext ctx)
        {
            // over the platform only: the drop from the tower's side to the ledges below is not unevenness
            float sum = 0;
            float prev = float.NaN;
            float l = ctx.FloorLeft - 0.5f, r = ctx.FloorRight + 0.5f;
            for (float x = l + 0.25f; x <= r - 0.25f; x += 0.5f)
            {
                float h = sky.Max(x - 0.24f, x + 0.24f);
                if (h <= Skyline.NoSupport / 2) { prev = float.NaN; continue; }
                h = Math.Max(h, ctx.FloorTop - 1f);
                if (!float.IsNaN(prev)) sum += Math.Min(Math.Abs(h - prev), 2.5f);
                prev = h;
            }
            return sum;
        }

        /// <summary>Total width of wells narrower than one cell (no brick fits there; they appear when bricks sit half a cell apart).</summary>
        public static float NarrowWells(Skyline sky, PlanContext ctx)
        {
            const float reach = 0.42f, depth = 0.4f;
            int r = (int)Math.Round(reach / sky.Dx);
            float len = 0;
            for (int i = 0; i < sky.H.Length; i++)
            {
                float h = sky.H[i];
                if (h <= Skyline.NoSupport / 2) continue;
                float hl = Skyline.NoSupport, hr = Skyline.NoSupport;
                for (int k = 1; k <= r; k++)
                {
                    if (i - k >= 0) hl = Math.Max(hl, sky.H[i - k]);
                    if (i + k < sky.H.Length) hr = Math.Max(hr, sky.H[i + k]);
                }
                if (hl > h + depth && hr > h + depth) len += sky.Dx;
            }
            return len;
        }

        /// <summary>
        /// Look one brick ahead: for the best few places, put the brick there and see how well the next brick
        /// (known from the game's preview) can be placed afterwards. A place that leaves room keeps its score,
        /// one that spoils the next move loses. Scores of the others get the worst of those, so they do not jump ahead.
        /// </summary>
        public static void Lookahead(List<Candidate> list, Shape next, float spawnX, Skyline sky, PlanContext ctx, Occupancy occ,
            int k = 5, float gamma = 0.5f)
        {
            if (next == null || list.Count == 0) return;
            if (occ == null) occ = SkyOccupancy(sky, ctx);
            int n = Math.Min(k, list.Count);
            float worst = float.MaxValue;
            for (int i = 0; i < n; i++)
            {
                var c = list[i];
                var occ2 = occ.Clone();
                var sky2 = sky.Clone();
                var boxes = new List<Box>();
                foreach (var b in c.Shape.Boxes)
                {
                    var w = new Box(c.PivotX + b.MinX, c.PivotY + b.MinY, c.PivotX + b.MaxX, c.PivotY + b.MaxY);
                    boxes.Add(w);
                    occ2.AddBox(w);
                    sky2.AddSegment(w.MinX, w.MaxX, w.MaxY);
                }
                var ctx2 = ctx.Clone();
                ctx2.StartY = float.NaN;
                ctx2.Spell = SpellUse.None;
                if (ctx.Struct != null)
                {
                    var bodies = new List<Body>(ctx.Struct.Bodies) { Body.FromBoxes(boxes, ctx.Spell == SpellUse.Petrify, ctx.Spell == SpellUse.Ivy) };
                    ctx2.Struct = new Structure(bodies);
                }
                var nl = Evaluate(next, spawnX, sky2, ctx2, occ2);
                float bestNext = nl.Count > 0 ? nl[0].Score : -150f;
                c.NextScore = bestNext;
                worst = Math.Min(worst, bestNext);
            }
            for (int i = 0; i < list.Count; i++)
            {
                var c = list[i];
                c.Score += gamma * (i < n ? c.NextScore : worst);
            }
            list.Sort((a, b) => b.Score.CompareTo(a.Score));
        }

        /// <summary>Pick a candidate: skill 1 → the best; lower skill → softmax over scores.</summary>
        public static Candidate Choose(List<Candidate> list, float skill, Random rng)
        {
            if (list.Count == 0) return null;
            skill = Math.Max(0f, Math.Min(1f, skill));
            float temperature = 0.1f + (1f - skill) * 2f;
            float best = list[0].Score;
            double total = 0;
            var w = new double[list.Count];
            for (int i = 0; i < list.Count; i++)
            {
                w[i] = Math.Exp((list[i].Score - best) / temperature);
                total += w[i];
            }
            double r = rng.NextDouble() * total;
            for (int i = 0; i < list.Count; i++)
            {
                r -= w[i];
                if (r <= 0) return list[i];
            }
            return list[0];
        }
    }
}
