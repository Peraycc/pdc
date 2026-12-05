using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using PurBridge.Bot;

/// <summary>
/// Fits PurBot's feature weights to a player's moves (examples extracted from replays).
/// For every move: all candidates the planner sees, their features, and which one the player chose.
/// Maximises the softmax probability of the player's choice, with a pull toward the default weights.
/// Usage: trainer.exe examples.txt [out_weights.txt]
/// </summary>
static class Trainer
{
    static readonly Dictionary<string, Box[]> Canon = new Dictionary<string, Box[]>
    {
        { "BRICK_I", new[] { new Box(-2f, -0.5f, 2f, 0.5f) } },
        { "BRICK_O", new[] { new Box(-1f, -1f, 1f, 1f) } },
        { "BRICK_T", new[] { new Box(-1.5f, 0f, 1.5f, 1f), new Box(-0.5f, -1f, 0.5f, 0f) } },
        { "BRICK_L", new[] { new Box(-1.5f, 0f, 1.5f, 1f), new Box(-1.5f, -1f, -0.5f, 0f) } },
        { "BRICK_J", new[] { new Box(-1.5f, 0f, 1.5f, 1f), new Box(0.5f, -1f, 1.5f, 0f) } },
        { "BRICK_S", new[] { new Box(-1.5f, -1f, 0.5f, 0f), new Box(-0.5f, 0f, 1.5f, 1f) } },
        { "BRICK_Z", new[] { new Box(-0.5f, -1f, 1.5f, 0f), new Box(-1.5f, 0f, 0.5f, 1f) } },
    };

    class Example { public GameKind Kind; public float[][] F; public int Chosen; public string Who; public float BestGap; }

    static float P(string s) { return s == "NaN" ? float.NaN : float.Parse(s, CultureInfo.InvariantCulture); }

    static void Main(string[] args)
    {
        var lines = File.ReadAllLines(args[0]);
        var examples = new List<Example>();
        int skippedLost = 0, noMatch = 0;
        var sw = System.Diagnostics.Stopwatch.StartNew();
        for (int i = 0; i < lines.Length; i++)
        {
            if (!lines[i].StartsWith("E ")) continue;
            var h = lines[i].Split(' ');
            var parts = new Dictionary<int, List<IList<float[]>>>();
            var floorPolys = new List<IList<float[]>>();
            int j = i + 1;
            for (; j < lines.Length && lines[j] != "."; j++)
            {
                var t = lines[j].Split(' ');
                var poly = new List<float[]>();
                for (int k = 2; k + 1 < t.Length; k += 2) poly.Add(new[] { P(t[k]), P(t[k + 1]) });
                int pid = int.Parse(t[1]);
                if (t[0] == "F") floorPolys.Add(poly);
                else { List<IList<float[]>> l; if (!parts.TryGetValue(pid, out l)) parts[pid] = l = new List<IList<float[]>>(); l.Add(poly); }
            }
            i = j;
            if (h[13] == "1") { skippedLost++; continue; }
            var kind = (GameKind)Enum.Parse(typeof(GameKind), h[2]);
            float fl = P(h[3]), fr = P(h[4]), top = P(h[5]), tgt = P(h[6]), px = P(h[7]), py = P(h[8]);
            int q = int.Parse(h[10]);
            float xf = P(h[11]), yf = P(h[12]);
            Box[] canon;
            if (!Canon.TryGetValue(h[9], out canon)) continue;
            int q0 = h.Length > 14 ? int.Parse(h[14]) : 0;
            var shape = new Shape(canon).RotateCcw(q0);
            float cx = (fl + fr) / 2;
            var ctx = new PlanContext { Kind = kind, FloorLeft = fl, FloorRight = fr, FloorTop = top, NudgeSnap = false,
                RangeLeft = cx - 15f, RangeRight = cx + 15f, StartY = py };
            if (kind == GameKind.Puzzle) ctx.TargetHeight = tgt;
            else if (kind == GameKind.Race && !float.IsNaN(tgt)) ctx.FinishY = tgt;
            var sky = new Skyline(fl - 8, fr + 8, 0.05f);
            var all = new List<IList<float[]>>(floorPolys);
            foreach (var l in parts.Values) all.AddRange(l);
            foreach (var p in all) sky.AddPolygon(p);
            var occ = Planner.BuildOccupancy(sky, ctx, all);
            var bodies = new List<Body>();
            var fb = Body.FromBoxes(floorPolys.Select(Body.BoundsOf), true); fb.Floor = true; bodies.Add(fb);
            foreach (var l in parts.Values) bodies.Add(Body.FromBoxes(l.Select(Body.BoundsOf)));
            ctx.Struct = new Structure(bodies);
            var list = Planner.Evaluate(shape, px, sky, ctx, occ);
            // the player's move: same orientation, nearest position
            string sig = shape.RotateCcw(q).Signature();
            int best = -1; float bestD = float.MaxValue;
            for (int k = 0; k < list.Count; k++)
            {
                var c = list[k];
                if (c.Shape.Signature() != sig) continue;
                float d = Math.Abs(c.PivotX - xf) + 0.5f * Math.Abs(c.PivotY - yf);
                if (d < bestD) { bestD = d; best = k; }
            }
            if (best < 0 || bestD > 0.6f)
            {
                noMatch++;
                Candidate near = null; float nd = float.MaxValue;
                foreach (var c in list) { float d = Math.Abs(c.PivotX - xf) + Math.Abs(c.PivotY - yf); if (d < nd) { nd = d; near = c; } }
                if (Environment.GetEnvironmentVariable("SHOWMISS") != null)
                    Console.WriteLine(string.Format("  miss {0} {1} q{2} final x{3:+0.00;-0.00} y{4:0.00} | sameRot {5} | nearest {6}", kind, h[9], q, xf - cx, yf - top,
                        best < 0 ? "none" : string.Format("x{0:+0.00;-0.00} y{1:0.00}", list[best].PivotX - cx, list[best].PivotY - top), near == null ? "-" : near.ToString()));
                continue;
            }
            if (list[best].Tuck) { int[] tc; if (!TuckStats.TryGetValue(kind, out tc)) TuckStats[kind] = tc = new int[3]; tc[0]++; if (list[best].Features[Weights.TuckDepth] > 0) tc[1]++; if (list[best].Features[Weights.TuckDepth] > 6) tc[2]++; }
            { int[] tc; if (!TuckStats.TryGetValue(kind, out tc)) TuckStats[kind] = tc = new int[3]; }
            MoveCount[kind] = (MoveCount.ContainsKey(kind) ? MoveCount[kind] : 0) + 1;
            var ex = new Example { Kind = kind, Chosen = best, Who = h[1], F = list.Select(c => c.Features).ToArray(), BestGap = list[0].Score - list[best].Score };
            examples.Add(ex);
        }
        Console.WriteLine("examples " + examples.Count + " (lost skipped " + skippedLost + ", no matching candidate " + noMatch + ") in " + sw.ElapsedMilliseconds + " ms");

        foreach (var kv in TuckStats) Console.WriteLine(string.Format("tucks {0}: {1} of {2} moves, deeper than 2 below the top: {3}, deeper than 8: {4}", kv.Key, kv.Value[0], MoveCount[kv.Key], kv.Value[1], kv.Value[2]));
        var w0 = Weights.Default;
        var lines2 = new List<string>();
        foreach (GameKind kind in new[] { GameKind.Race, GameKind.Survival, GameKind.Puzzle, GameKind.Other })
        {
            var exAll = examples.Where(e => e.Kind == kind).ToList();
            // hold out every 5th move to see whether the fit generalises
            var ex = exAll.Where((e, i) => i % 5 != 4).ToList();
            var hold = exAll.Where((e, i) => i % 5 == 4).ToList();
            if (ex.Count < 10) { Console.WriteLine(kind + ": " + ex.Count + " examples, too few"); continue; }
            int n = Weights.Count;
            var w = new double[n];
            var d0 = new double[n];
            for (int f = 0; f < n; f++) d0[f] = w[f] = w0.Get(kind, f);
            Console.WriteLine("== " + kind + ": " + ex.Count + " moves");
            Report("default", ex, w);
            Report("  held", hold, w);
            { var w2 = (double[])w.Clone(); w2[Weights.TuckF] = 0; w2[Weights.TuckDepth] = 0; Report("no-tuckpen", exAll, w2); Report("all", exAll, w); }
            if (Environment.GetEnvironmentVariable("ONLYREPORT") != null) continue;
            // feature scale for the prior (so rare/large features are not pulled equally)
            double lambda = Lambda, lr = 0.02;
            var m = new double[n]; var v = new double[n];
            for (int it = 1; it <= 1500; it++)
            {
                var g = new double[n];
                foreach (var e in ex)
                {
                    var s = e.F.Select(f => Dot(w, f) / Temp).ToArray();
                    double mx = s.Max(), z = 0;
                    var p = new double[s.Length];
                    for (int k = 0; k < s.Length; k++) { p[k] = Math.Exp(s[k] - mx); z += p[k]; }
                    for (int k = 0; k < s.Length; k++)
                    {
                        double pk = p[k] / z;
                        for (int f = 0; f < n; f++) g[f] += pk * e.F[k][f] / Temp;
                    }
                    for (int f = 0; f < n; f++) g[f] -= e.F[e.Chosen][f] / Temp;
                }
                for (int f = 0; f < n; f++)
                {
                    g[f] = g[f] / ex.Count + lambda * (w[f] - d0[f]);
                    // Adam
                    m[f] = 0.9 * m[f] + 0.1 * g[f]; v[f] = 0.999 * v[f] + 0.001 * g[f] * g[f];
                    double mh = m[f] / (1 - Math.Pow(0.9, it)), vh = v[f] / (1 - Math.Pow(0.999, it));
                    w[f] -= lr * 10 * mh / (Math.Sqrt(vh) + 1e-8);
                }
            }
            Report("fitted", ex, w);
            Report("  held", hold, w);
            string mode = kind.ToString().ToLowerInvariant();
            for (int f = 0; f < n; f++)
            {
                if (Math.Abs(w[f] - d0[f]) > 0.05 * Math.Max(1, Math.Abs(d0[f])))
                    Console.WriteLine(string.Format("   {0,-14} {1,7:0.00} -> {2,7:0.00}", Weights.Names[f], d0[f], w[f]));
                lines2.Add(mode + "." + Weights.Names[f] + " = " + w[f].ToString("0.###", CultureInfo.InvariantCulture));
            }
        }
        if (args.Length > 1) File.WriteAllText(args[1], "# fitted on player moves from replays " + DateTime.Now.ToString("yyyy-MM-dd HH:mm") + "\n" + string.Join("\n", lines2) + "\n");
    }

    static Dictionary<GameKind, int[]> TuckStats = new Dictionary<GameKind, int[]>();
    static Dictionary<GameKind, int> MoveCount = new Dictionary<GameKind, int>();
    static double Temp = double.Parse(Environment.GetEnvironmentVariable("TEMP_FIT") ?? "1", CultureInfo.InvariantCulture);
    static double Lambda = double.Parse(Environment.GetEnvironmentVariable("LAMBDA") ?? "0.02", CultureInfo.InvariantCulture);

    static double Dot(double[] w, float[] f) { double s = 0; for (int i = 0; i < f.Length; i++) s += w[i] * f[i]; return s; }

    static void Report(string what, List<Example> ex, double[] w)
    {
        int top1 = 0, top3 = 0, tucks = 0; double ll = 0;
        foreach (var e in ex)
        {
            var s = e.F.Select(f => Dot(w, f)).ToArray();
            int am = 0; for (int k = 1; k < s.Length; k++) if (s[k] > s[am]) am = k;
            if (e.F[am][Weights.TuckF] > 0) tucks++;
            double c = s[e.Chosen];
            int rank = s.Count(x => x > c + 1e-9);
            if (rank == 0) top1++;
            if (rank < 3) top3++;
            double mx = s.Max(); ll += c - mx - Math.Log(s.Sum(x => Math.Exp(x - mx)));
        }
        Console.WriteLine(string.Format("   {0,-8} top1 {1:0%}  top3 {2:0%}  logloss {3:0.00}  picks a tuck {4:0%}", what, (double)top1 / ex.Count, (double)top3 / ex.Count, -ll / ex.Count, (double)tucks / ex.Count));
    }
}
