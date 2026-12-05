using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using PurBridge.Bot;

static class Replay
{
    static float F(string s) { return s == "NaN" ? float.NaN : float.Parse(s, CultureInfo.InvariantCulture); }
    static void Main(string[] a)
    {
        var lines = File.ReadAllLines(a[0]);
        string only = a.Length > 1 ? a[1] : null;
        for (int i = 0; i + 2 < lines.Length; i += 3)
        {
            var h = lines[i].Split(' ');
            if (only != null && h[3] != only) continue;
            var ctx = new PlanContext { Kind = (GameKind)Enum.Parse(typeof(GameKind), h[3]), FloorLeft = F(h[4]), FloorRight = F(h[5]), FloorTop = F(h[6]),
                TargetHeight = F(h[7]), RangeLeft = F(h[8]), RangeRight = F(h[9]), NudgeSnap = false };
            if (ctx.Kind == GameKind.Race) ctx.TargetHeight = float.NaN;
            float px = F(h[10]), py = F(h[11]);
            var b = lines[i + 1].Split(' ');
            var shape = new Shape();
            for (int k = 0; k + 3 < b.Length; k += 4) shape.Boxes.Add(new Box(F(b[k]), F(b[k + 1]), F(b[k + 2]), F(b[k + 3])));
            var sv = lines[i + 2].Split(' ');
            float x0 = F(sv[0]), dx = F(sv[1]);
            var sky = new Skyline(x0, x0 + (sv.Length - 3) * dx, 0.05f);
            for (int k = 2; k < sv.Length; k++)
                if (sv[k] != "N") { float x = x0 + (k - 2) * dx; sky.AddSegment(x - 0.05f, x + 0.05f, F(sv[k])); }
            ctx.StartY = py;
            var list = Planner.Evaluate(shape, px, sky, ctx);
            float cx = (ctx.FloorLeft + ctx.FloorRight) / 2;
            var best = list.Count > 0 ? list[0] : null;
            if (a.Length > 2 && best != null && h[1] == a[2])
            {
                var w = ctx.Weights ?? Weights.Default;
                for (int t = 0; t < Math.Min(8, list.Count); t++) Console.WriteLine("   #" + t + " " + list[t].ToString() + " x" + (list[t].PivotX - cx));
                foreach (var cand in list) if (a.Length > 3 && Math.Abs(cand.PivotX - cx - float.Parse(a[3], CultureInfo.InvariantCulture)) < 0.01f) {
                    Console.WriteLine("   probe " + cand);
                    for (int f = 0; f < Weights.Count; f++) if (cand.Features[f] != 0) Console.WriteLine("        " + Weights.Names[f] + " " + cand.Features[f].ToString("0.00") + " = " + (cand.Features[f] * w.Get(ctx.Kind, f)).ToString("0.0")); }
                for (int f = 0; f < Weights.Count; f++)
                    if (best.Features[f] != 0) Console.WriteLine("      " + Weights.Names[f] + " " + best.Features[f].ToString("0.00") + " x " + w.Get(ctx.Kind, f) + " = " + (best.Features[f] * w.Get(ctx.Kind, f)).ToString("0.0"));
            }
            Console.WriteLine(string.Format("{0} {1} {2,-9} old q{3} x{4:+0.0;-0.0} sc{5,6:0.0} | new {6}", h[0], h[1], h[2], h[12], F(h[13]) - cx, F(h[14]),
                best == null ? "none" : string.Format("q{0} x{1:+0.0;-0.0} y{2:0.0} sc{3:0.0} m{4:0.00} ct{5:0.00} h{6:0.00} v{7:0.00}{8}", best.QuarterTurns, best.PivotX - cx, best.PivotY - ctx.FloorTop, best.Score, best.SupportMargin, best.Contact, best.Holes, best.Void, best.Tuck ? " T" : "")));
        }
    }
}
