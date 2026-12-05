using System;
using System.Collections.Generic;

namespace PurBridge.Bot
{
    /// <summary>One rigid thing in the tower: a brick (or the floor) as boxes in world space, with mass and centre of mass.</summary>
    public class Body
    {
        public readonly List<Box> Boxes = new List<Box>();
        public float Mass, ComX, ComY;
        public bool Static;   // floor, petrified brick: does not move and holds whatever leans on it
        public bool Ivy;      // grown with ivy: tied to the bricks it touches
        public bool Floor;    // the ground itself (ivy does not grow onto it)
        public float Bottom { get { float v = float.MaxValue; foreach (var b in Boxes) v = Math.Min(v, b.MinY); return v; } }

        public static Body FromBoxes(IEnumerable<Box> boxes, bool isStatic = false, bool ivy = false)
        {
            var b = new Body { Static = isStatic, Ivy = ivy };
            float m = 0, mx = 0, my = 0;
            foreach (var x in boxes)
            {
                b.Boxes.Add(x);
                float a = x.Area;
                m += a; mx += a * (x.MinX + x.MaxX) * 0.5f; my += a * (x.MinY + x.MaxY) * 0.5f;
            }
            b.Mass = m;
            b.ComX = m > 0 ? mx / m : 0;
            b.ComY = m > 0 ? my / m : 0;
            return b;
        }

        /// <summary>A collider outline → its bounding box (bricks rest at multiples of 90°, slightly tilted ones are close enough).</summary>
        public static Box BoundsOf(IList<float[]> poly)
        {
            float x0 = float.MaxValue, y0 = float.MaxValue, x1 = float.MinValue, y1 = float.MinValue;
            foreach (var p in poly) { x0 = Math.Min(x0, p[0]); y0 = Math.Min(y0, p[1]); x1 = Math.Max(x1, p[0]); y1 = Math.Max(y1, p[1]); }
            return new Box(x0, y0, x1, y1);
        }
    }

    /// <summary>
    /// A rough static model of the tower: who rests on whom, how much weight each brick carries and where.
    /// Weight goes down from the top; a brick (or a group tied by ivy) holds if the centre of everything it carries
    /// stays over its supports — or if it is pinned on the other side (a lever under a ledge) or leans on a neighbour.
    /// Used to ask "does this placement make something fall?" and "does it hold something that would fall?" (counterweight).
    /// </summary>
    public class Structure
    {
        private const float Gap = 0.15f;
        public readonly List<Body> Bodies = new List<Body>();

        // contacts between the existing bodies, computed once
        private readonly List<Contact> _contacts = new List<Contact>();
        private float _baseTip = float.NaN;

        private struct Contact
        {
            public int Upper, Lower;   // Upper rests on Lower (Kind 0), Lower presses on Upper from above (Kind 1 = pin), side by side (Kind 2)
            public int Kind;
            public float X0, X1;       // horizontal extent (support/pin) or the touching height (side: X0 = x of the face)
            public int SideDir;        // side contact: +1 → the other body is to the right of Upper
        }

        public Structure(IEnumerable<Body> bodies)
        {
            Bodies.AddRange(bodies);
            for (int i = 0; i < Bodies.Count; i++)
                for (int j = 0; j < Bodies.Count; j++)
                    if (i != j) Touch(Bodies, i, j, _contacts, true);
        }

        /// <summary>Contacts of body i with body j where i is the upper/left party (each unordered pair is seen twice).</summary>
        private static void Touch(List<Body> bodies, int i, int j, List<Contact> res, bool onlyOneWay)
        {
            var a = bodies[i]; var b = bodies[j];
            foreach (var p in a.Boxes)
                foreach (var q in b.Boxes)
                {
                    float ox0 = Math.Max(p.MinX, q.MinX), ox1 = Math.Min(p.MaxX, q.MaxX);
                    float oy0 = Math.Max(p.MinY, q.MinY), oy1 = Math.Min(p.MaxY, q.MaxY);
                    // a rests on b
                    if (ox1 - ox0 > 0.05f && Math.Abs(p.MinY - q.MaxY) < Gap)
                        res.Add(new Contact { Upper = i, Lower = j, Kind = 0, X0 = ox0, X1 = ox1 });
                    // b sits on top of a (a is pressed down there)
                    if (ox1 - ox0 > 0.05f && Math.Abs(p.MaxY - q.MinY) < Gap)
                        res.Add(new Contact { Upper = i, Lower = j, Kind = 1, X0 = ox0, X1 = ox1 });
                    // b beside a
                    if (oy1 - oy0 > 0.2f)
                    {
                        if (Math.Abs(p.MaxX - q.MinX) < Gap) res.Add(new Contact { Upper = i, Lower = j, Kind = 2, X0 = p.MaxX, X1 = p.MaxX, SideDir = 1 });
                        if (Math.Abs(p.MinX - q.MaxX) < Gap) res.Add(new Contact { Upper = i, Lower = j, Kind = 2, X0 = p.MinX, X1 = p.MinX, SideDir = -1 });
                    }
                }
        }

        /// <summary>Per group: members, mass with load, centre, support span, margin, pinned/leaning (for debugging).</summary>
        public static List<string> Debug = null;

        public class Result
        {
            /// <summary>Weighted amount of tipping in the whole tower (0 = everything holds).</summary>
            public float Tip;
            /// <summary>How far the added body's group is from tipping (its own support margin, ≥ 0 when it holds).</summary>
            public float Margin;
            public bool Pinned, Leaning, Fused;
        }

        /// <summary>Tipping of the tower as it is now.</summary>
        public float BaseTip
        {
            get
            {
                if (float.IsNaN(_baseTip)) _baseTip = Solve(Bodies, _contacts, -1).Tip;
                return _baseTip;
            }
        }

        /// <summary>The tower with one more body.</summary>
        public Result With(Body extra)
        {
            var bodies = new List<Body>(Bodies) { extra };
            var contacts = new List<Contact>(_contacts);
            int e = bodies.Count - 1;
            for (int i = 0; i < Bodies.Count; i++)
            {
                // quick reject: far away
                if (!Near(extra, Bodies[i])) continue;
                Touch(bodies, e, i, contacts, true);
                Touch(bodies, i, e, contacts, true);
            }
            return Solve(bodies, contacts, e);
        }

        private static bool Near(Body a, Body b)
        {
            foreach (var p in a.Boxes)
                foreach (var q in b.Boxes)
                    if (p.MinX - Gap < q.MaxX && q.MinX - Gap < p.MaxX && p.MinY - Gap < q.MaxY && q.MinY - Gap < p.MaxY) return true;
            return false;
        }

        private static int Find(int[] parent, int i)
        {
            while (parent[i] != i) { parent[i] = parent[parent[i]]; i = parent[i]; }
            return i;
        }

        private static Result Solve(List<Body> bodies, List<Contact> contacts, int extra)
        {
            int n = bodies.Count;
            // ivy ties a brick to every brick it touches into one rigid group (not to the floor)
            var parent = new int[n];
            for (int i = 0; i < n; i++) parent[i] = i;
            foreach (var c in contacts)
            {
                var u = bodies[c.Upper]; var l = bodies[c.Lower];
                if ((u.Ivy || l.Ivy) && !u.Floor && !l.Floor)
                {
                    int a = Find(parent, c.Upper), b = Find(parent, c.Lower);
                    if (a != b) parent[a] = b;
                }
            }
            var groupOf = new int[n];
            var groups = new Dictionary<int, Group>();
            for (int i = 0; i < n; i++)
            {
                int r = Find(parent, i);
                groupOf[i] = r;
                Group g;
                if (!groups.TryGetValue(r, out g)) { g = new Group(); groups[r] = g; }
                g.Members.Add(i);
                var b = bodies[i];
                g.Mass += b.Mass; g.MX += b.Mass * b.ComX;
                g.Bottom = Math.Min(g.Bottom, b.Bottom);
                if (b.Static) g.Static = true;
            }
            // contacts between groups
            foreach (var c in contacts)
            {
                int gu = groupOf[c.Upper], gl = groupOf[c.Lower];
                if (gu == gl) continue;
                var G = groups[gu];
                var other = groups[gl];
                if (c.Kind == 0) G.Supports.Add(new Seg { X0 = c.X0, X1 = c.X1, Other = gl });
                else if (c.Kind == 1 && other.Static) G.Pins.Add(new Seg { X0 = c.X0, X1 = c.X1, Other = gl });
                else if (c.Kind == 2) G.Sides.Add(new Seg { X0 = c.X0, X1 = c.X1, Other = gl, Dir = c.SideDir });
            }
            // weight goes down: highest groups first
            var order = new List<int>(groups.Keys);
            order.Sort((a, b) => groups[b].Bottom.CompareTo(groups[a].Bottom));
            var res = new Result { Margin = 5f };
            float tip = 0;
            foreach (var k in order)
            {
                var g = groups[k];
                if (g.Static) continue;
                float mass = g.Mass + g.LoadMass;
                float com = mass > 0 ? (g.MX + g.LoadMX) / mass : 0;
                bool isExtra = extra >= 0 && groupOf[extra] == k;
                if (isExtra) res.Fused = g.Members.Count > 1;
                if (g.Supports.Count == 0)
                {
                    // nothing under it: it is falling (or wedged — not counted on)
                    if (isExtra) res.Margin = -2f;
                    tip += Math.Min(4f, mass / 4f) * 2f;
                    continue;
                }
                float lo = float.MaxValue, hi = float.MinValue;
                foreach (var s in g.Supports) { lo = Math.Min(lo, s.X0); hi = Math.Max(hi, s.X1); }
                float margin = Math.Min(com - lo, hi - com);
                bool pinned = false, leaning = false;
                float supportLen = 0;
                foreach (var s in g.Supports) supportLen += s.X1 - s.X0;
                if (margin < 0)
                {
                    bool right = com > hi; // tips over the right edge
                    float pivot = right ? hi : lo;
                    // a lever needs a real grip: at least most of a cell resting inside the notch
                    if (supportLen >= 0.6f)
                    foreach (var p in g.Pins)
                        if (right ? p.X0 < pivot - 0.3f : p.X1 > pivot + 0.3f) { pinned = true; break; }
                    if (!pinned)
                        foreach (var s in g.Sides)
                            if (s.Dir == (right ? 1 : -1) && (groups[s.Other].Static || groups[s.Other].Supports.Count > 0)) { leaning = true; break; }
                }
                if (isExtra)
                {
                    res.Margin = pinned ? 0.3f : margin;
                    res.Pinned = pinned;
                    res.Leaning = leaning;
                }
                if (margin < 0 && !pinned && !leaning)
                    tip += Math.Min(4f, mass / 4f) * Math.Min(1.5f, -margin);
                else if (margin >= 0 && !pinned)
                {
                    // statically it holds, but bricks land with a bump and the tower rocks: a heavy load balanced on a
                    // narrow support rolls off sooner or later (a 7-brick pile on a 1-cell peg did exactly that). The heavier
                    // the load, the more room its centre needs from the support's edge.
                    float need = Math.Min(0.8f, 0.3f + 0.04f * mass / 4f);
                    if (margin < need) tip += 0.6f * Math.Min(4f, mass / 4f) * (need - margin);
                }
                if (Debug != null)
                    Debug.Add(string.Format("g{0} n{1} mass {2:0.0} com {3:0.00} support {4:0.00}..{5:0.00} margin {6:0.00}{7}{8}",
                        k, g.Members.Count, mass, com, lo, hi, margin, pinned ? " PINNED" : "", leaning ? " LEANING" : ""));
                // pass the weight down to whoever holds it, at the point over each support nearest to the centre
                float total = 0;
                foreach (var s in g.Supports) total += Math.Max(0.05f, s.X1 - s.X0);
                foreach (var s in g.Supports)
                {
                    var h = groups[s.Other];
                    if (h.Static) continue;
                    float share = mass * Math.Max(0.05f, s.X1 - s.X0) / total;
                    float at = Math.Max(s.X0, Math.Min(s.X1, com));
                    h.LoadMass += share;
                    h.LoadMX += share * at;
                }
            }
            res.Tip = tip;
            return res;
        }

        private class Group
        {
            public readonly List<int> Members = new List<int>();
            public float Mass, MX, LoadMass, LoadMX;
            public float Bottom = float.MaxValue;
            public bool Static;
            public readonly List<Seg> Supports = new List<Seg>(), Pins = new List<Seg>(), Sides = new List<Seg>();
        }

        private struct Seg { public float X0, X1; public int Other, Dir; }
    }
}
