using System;
using System.Collections.Generic;
using PurBridge.Bot;

static class PlannerTests
{
    // shapes as stored in the game prefabs (spawn orientation), pivot at the prefab origin
    static Shape I() { return new Shape(new[] { B(0, 0, 4, 1) }); }
    static Shape O() { return new Shape(new[] { B(0, 0, 2, 2) }); }
    static Shape T() { return new Shape(new[] { B(0, 0.5f, 3, 1), B(0, -0.5f, 1, 1) }); }
    static Shape L() { return new Shape(new[] { B(0, 0.5f, 3, 1), B(-1, -0.5f, 1, 1) }); }
    static Shape J() { return new Shape(new[] { B(0, 0.5f, 3, 1), B(1, -0.5f, 1, 1) }); }
    static Shape S() { return new Shape(new[] { B(-0.5f, -0.5f, 2, 0.98f), B(0.5f, 0.5f, 2, 0.98f) }); }
    static Shape Z() { return new Shape(new[] { B(0.5f, -0.5f, 2, 0.98f), B(-0.5f, 0.5f, 2, 0.98f) }); }

    // centre + size → box
    static Box B(float cx, float cy, float w, float h) { return new Box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2); }

    static int failures;

    static void Check(bool ok, string what)
    {
        Console.WriteLine((ok ? "  ok   " : "  FAIL ") + what);
        if (!ok) failures++;
    }

    static Skyline Floor(float left, float right, float top)
    {
        var sky = new Skyline(left - 6, right + 6, 0.05f);
        sky.AddSegment(left, right, top);
        return sky;
    }

    static PlanContext Ctx(GameKind kind, float left, float right, float top, float target = float.NaN)
    {
        return new PlanContext { Kind = kind, FloorLeft = left, FloorRight = right, FloorTop = top, TargetHeight = target };
    }

    static IList<float[]> Rect(float x0, float y0, float x1, float y1)
    {
        return new List<float[]> { new[] { x0, y0 }, new[] { x1, y0 }, new[] { x1, y1 }, new[] { x0, y1 } };
    }

    static void AddBox(Skyline sky, float x0, float y0, float x1, float y1)
    {
        sky.AddPolygon(new List<float[]> { new[] { x0, y0 }, new[] { x1, y0 }, new[] { x1, y1 }, new[] { x0, y1 } });
    }

    static void Main()
    {
        Console.WriteLine("rotation");
        var t90 = T().RotateCcw(1);
        Check(Math.Abs(t90.MaxX - t90.MinX - 2f) < 0.01f && Math.Abs(t90.MaxY - t90.MinY - 3f) < 0.01f, "T rotated 90 is 2 wide, 3 tall");
        Check(T().RotateCcw(4).Signature() == T().Signature(), "4 quarter turns = identity");
        Check(O().RotateCcw(1).Signature() == O().Signature(), "O is symmetric");
        Check(I().RotateCcw(2).Signature() == I().Signature(), "I repeats after 180");

        Console.WriteLine("landing");
        var sky = Floor(-3, 3, 0);
        var c = Planner.Place(I(), 0, sky, Ctx(GameKind.Puzzle, -3, 3, 0));
        Check(Math.Abs(c.PivotY - 0.5f) < 0.06f && c.Holes < 0.01f, "I lies flat on the floor (pivot y 0.5, no holes): " + c);
        c = Planner.Place(T(), 0, sky, Ctx(GameKind.Puzzle, -3, 3, 0));
        Check(c.Holes > 1.5f && c.Contact < 1.1f, "T stem-down leaves holes under the bar: " + c);

        Console.WriteLine("puzzle on an empty floor");
        foreach (var kv in new Dictionary<string, Shape> { { "I", I() }, { "T", T() }, { "L", L() }, { "J", J() }, { "O", O() } })
        {
            var list = Planner.Evaluate(kv.Value, 0, sky, Ctx(GameKind.Puzzle, -3, 3, 0, 3.2f));
            var best = list[0];
            Check(best.Holes < 0.05f && best.TopAfter <= 2.05f, kv.Key + " best lies flat without holes: " + best);
        }

        Console.WriteLine("filling a step");
        // left half raised by 1: an L/J should hook into the step, a T stem should not leave a gap
        sky = Floor(-3, 3, 0);
        AddBox(sky, -3, 0, 0, 1);
        var ctx = Ctx(GameKind.Puzzle, -3, 3, 0, 5f);
        var bestJ = Planner.Evaluate(J(), 0, sky, ctx)[0];
        Check(bestJ.Holes < 0.05f, "J fits the step without holes: " + bestJ);
        sky = Floor(-3, 5, 0);
        AddBox(sky, -3, 0, 0, 1);
        ctx = Ctx(GameKind.Puzzle, -3, 5, 0, 5f);
        var bestI = Planner.Evaluate(I(), 0, sky, ctx)[0];
        Check(bestI.Holes < 0.05f && bestI.Void < 0.05f, "I goes into the low half without hanging off: " + bestI);

        Console.WriteLine("support and overhang");
        sky = Floor(-1, 1, 0); // narrow floor, 2 wide
        ctx = Ctx(GameKind.Survival, -1, 1, 0);
        var listO = Planner.Evaluate(O(), 0, sky, ctx);
        Check(Math.Abs(listO[0].PivotX) < 0.3f, "O stays on a narrow floor: " + listO[0]);
        var off = Planner.Place(O(), 1.8f, sky, ctx);
        Check(off.SupportMargin < 0 && off.Score < listO[0].Score - 20, "O hanging off the edge is rejected: " + off);

        Console.WriteLine("race prefers growth, but not at any cost");
        sky = Floor(-3, 3, 0);
        ctx = Ctx(GameKind.Race, -3, 3, 0, 30f);
        var raceI = Planner.Evaluate(I(), 0, sky, ctx)[0];
        Check(raceI.SupportMargin >= 0, "race I is stable: " + raceI);

        Console.WriteLine("tilted brick in the tower");
        sky = Floor(-3, 3, 0);
        sky.AddPolygon(new List<float[]> { new[] { -1f, 0f }, new[] { 1f, 0.3f }, new[] { 0.85f, 1.3f }, new[] { -1.15f, 1f } });
        var tilted = Planner.Place(O(), 0, sky, Ctx(GameKind.Puzzle, -3, 3, 0));
        Check(tilted.PivotY > 1.9f && tilted.PivotY < 2.5f, "O rests on top of a tilted brick: " + tilted);

        Console.WriteLine("normalised shape of a falling brick");
        var shrunk = new Shape(new[] { new Box(-1.425f, 0.075f, 1.425f, 0.925f), new Box(-0.425f, -0.925f, 0.425f, -0.075f) });
        Check(shrunk.Normalized().Signature() == T().Signature(), "shrunk T colliders round back to the real T");

        Console.WriteLine("no half-cell slivers");
        sky = Floor(-3, 3, 0);
        AddBox(sky, -3, 0, -1, 1);
        ctx = Ctx(GameKind.Survival, -3, 3, 0);
        var bestO = Planner.Evaluate(O(), 0, sky, ctx)[0];
        Check(bestO.Wells <= 0.01f, "O is placed flush, without a 0.5 well: " + bestO);
        var sliver = Planner.Place(O(), 0.5f, sky, ctx);
        Check(sliver.Wells > 0.3f && sliver.Score < bestO.Score, "O half a cell off leaves a narrow well and scores lower: " + sliver);

        Console.WriteLine("puzzle: range is the move limit, not the floor");
        sky = new Skyline(-12, 12, 0.05f);
        var pillars = new List<IList<float[]>> {
            Rect(-0.5f, -13, 0.5f, 0), Rect(0.5f, -22, 1.5f, -9) };
        foreach (var pl in pillars) sky.AddPolygon(pl);
        ctx = new PlanContext { Kind = GameKind.Puzzle, FloorLeft = -0.5f, FloorRight = 1.5f, FloorTop = 0, TargetHeight = 3.2f, RangeLeft = -5, RangeRight = 5 };
        var occ = Planner.BuildOccupancy(sky, ctx, pillars);
        var puzzleJ = Planner.Evaluate(J(), 0, sky, ctx, occ);
        Check(puzzleJ.Count > 10, "J has many places around the pillars: " + puzzleJ.Count);
        Console.WriteLine("    best: " + puzzleJ[0]);

        Console.WriteLine("tuck under an overhang with a nudge");
        var polys = new List<IList<float[]>> { Rect(-3, -1, 3, 0), Rect(-3, 0, -2, 2), Rect(-2, 1, 0, 2) };
        sky = new Skyline(-9, 9, 0.05f);
        foreach (var pl in polys) sky.AddPolygon(pl);
        ctx = new PlanContext { Kind = GameKind.Puzzle, FloorLeft = -3, FloorRight = 3, FloorTop = 0, TargetHeight = 5f, NudgeSnap = false, RangeLeft = -4, RangeRight = 4 };
        occ = Planner.BuildOccupancy(sky, ctx, polys);
        var tuckList = Planner.Evaluate(I(), 0, sky, ctx, occ);
        Candidate tuck = null;
        foreach (var cand in tuckList) if (cand.Tuck && Math.Abs(cand.PivotY - 0.5f) < 0.1f && cand.PivotX < 1.01f) { tuck = cand; break; }
        Check(tuck != null && Math.Abs(tuck.TuckNudges) == 1, "I can slide under the roof with one nudge: " + tuck);
        bool riskyDouble = false;
        foreach (var cand in tuckList) if (cand.Tuck && Math.Abs(cand.TuckNudges) == 2 && cand.TuckWindow < 0.35f) riskyDouble = true;
        Check(!riskyDouble, "no double nudges into a narrow window");

        Console.WriteLine("nudge snap");
        Check(Math.Abs(Planner.SnapY(3.4f, 0) - 3f) < 1e-4 && Math.Abs(Planner.SnapY(3.6f, 0) - 3.6f) < 1e-4, "snap goes down only when the fraction is <= 0.5");
        Check(Math.Abs(Planner.SnapY(3.4f, 0.25f) - 3.25f) < 1e-4, "snap works in the tower's local grid");

        Console.WriteLine("race: no spires");
        sky = Floor(-3, 3, 0);
        AddBox(sky, -3, 0, 3, 2);      // a flat base 2 high
        AddBox(sky, -0.5f, 2, 0.5f, 7); // a thin column on top
        ctx = Ctx(GameKind.Race, -3, 3, 0, 30f);
        var raceBest = Planner.Evaluate(I(), 0, sky, ctx)[0];
        Check(raceBest.PivotY < 8f, "I is not stacked on top of the spire: " + raceBest);

        Console.WriteLine("no half-cell overhang at the floor edge");
        sky = Floor(-1.5f, 1.5f, 0);
        ctx = Ctx(GameKind.Puzzle, -1.5f, 1.5f, 0, 6f);
        var zFlush = Planner.Place(Z().RotateCcw(0), 0, sky, ctx);
        var zHalf = Planner.Place(Z().RotateCcw(0), 0.5f, sky, ctx);
        Check(zHalf.Score < zFlush.Score, "Z flush with the floor edge beats Z hanging half a cell: " + zFlush + " | " + zHalf);

        Console.WriteLine("petrify lets a brick bridge a gap");
        sky = Floor(-4, 4, 0);
        AddBox(sky, -4, 0, -1, 3);
        AddBox(sky, 1, 0, 4, 3);
        ctx = Ctx(GameKind.Race, -4, 4, 0, 30f);
        var normal = Planner.Place(O(), -1.5f, sky, ctx);
        ctx.Spell = SpellUse.Petrify;
        var stone = Planner.Place(O(), -1.5f, sky, ctx);
        Check(stone.Score > normal.Score, "a petrified O hanging over the edge is acceptable: " + normal.Score + " -> " + stone.Score);

        Console.WriteLine("weights from text");
        var wt = Weights.Load("race.holes = -9\n# comment\npuzzle.top = -1.5\n");
        Check(Math.Abs(wt.Get(GameKind.Race, Weights.Holes) + 9) < 1e-4 && Math.Abs(wt.Get(GameKind.Puzzle, Weights.Top) + 1.5f) < 1e-4
            && Math.Abs(wt.Get(GameKind.Race, Weights.Void) - Weights.Default.Get(GameKind.Race, Weights.Void)) < 1e-4, "overrides apply, the rest stays default");

        Console.WriteLine("skill");
        sky = Floor(-3, 3, 0);
        var all = Planner.Evaluate(T(), 0, sky, Ctx(GameKind.Puzzle, -3, 3, 0, 3.2f));
        var rng = new Random(1);
        int bestPicks = 0;
        for (int k = 0; k < 200; k++) if (Planner.Choose(all, 1f, rng).Score >= all[0].Score - 0.3f) bestPicks++;
        int weakPicks = 0;
        for (int k = 0; k < 200; k++) if (Planner.Choose(all, 0.1f, rng).Score >= all[0].Score - 0.3f) weakPicks++;
        Check(bestPicks > 120, "skill 1 mostly picks the best (" + bestPicks + "/200)");
        Check(weakPicks < bestPicks, "skill 0.1 picks the best less often (" + weakPicks + "/200)");
        Console.WriteLine("candidates for T: " + all.Count + ", best " + all[0]);

        Console.WriteLine("pro puzzle: notched pillars, the top is full — use the sides");
        {
            var pro = new List<IList<float[]>> {
                Rect(-0.5f, -13, 0.5f, 0),
                Rect(0.5f, -22, 1.5f, -9), Rect(0.5f, -1, 1.5f, 0), Rect(0.5f, -3, 1.5f, -2), Rect(0.5f, -7, 1.5f, -6), Rect(0.5f, -8, 1.5f, -7),
                Rect(-1.5f, -22, -0.5f, -9), Rect(-1.5f, -2, -0.5f, -1), Rect(-1.5f, -3, -0.5f, -2), Rect(-1.5f, -8, -0.5f, -7), Rect(-1.5f, -9, -0.5f, -8),
                // the top already holds an O and a vertical I (as in the real game): no room under the laser up there
                Rect(-0.5f, 0, 1.5f, 2), Rect(-1.5f, -1, -0.5f, 3), Rect(0.5f, 2, 1.5f, 3) };
            var psky = new Skyline(-12, 12, 0.05f);
            foreach (var pl in pro) psky.AddPolygon(pl);
            var pctx = new PlanContext { Kind = GameKind.Puzzle, FloorLeft = -1.5f, FloorRight = 1.5f, FloorTop = 0, TargetHeight = 3.2f,
                RangeLeft = -7, RangeRight = 7, NudgeSnap = false, StartY = 12f };
            var pocc = Planner.BuildOccupancy(psky, pctx, pro);
            var fbx = new List<Box>();
            for (int k = 0; k < 11; k++) fbx.Add(Body.BoundsOf(pro[k]));
            var pfloor = Body.FromBoxes(fbx, true); pfloor.Floor = true;
            pctx.Struct = new Structure(new[] { pfloor, Body.FromBoxes(new[] { Body.BoundsOf(pro[11]) }),
                Body.FromBoxes(new[] { Body.BoundsOf(pro[12]) }), Body.FromBoxes(new[] { Body.BoundsOf(pro[13]) }) });
            var sw = System.Diagnostics.Stopwatch.StartNew();
            Candidate bestAny = null;
            foreach (var kv in new Dictionary<string, Shape> { { "I", I() }, { "O", O() }, { "T", T() }, { "L", L() }, { "J", J() }, { "S", S() }, { "Z", Z() } })
            {
                var pl2 = Planner.Evaluate(kv.Value, 0, psky, pctx, pocc);
                var b = pl2.Count > 0 ? pl2[0] : null;
                Console.WriteLine("    " + kv.Key + " (" + pl2.Count + "): " + b);
                Check(b != null && b.Features[Weights.LaserOver] == 0 && b.PivotY < 0.5f, kv.Key + " goes below the floor top, under the laser");
                if (kv.Key == "I") bestAny = b;
            }
            Console.WriteLine("    7 bricks planned in " + sw.ElapsedMilliseconds + " ms");
            sw.Reset(); sw.Start();
            var la = Planner.Evaluate(O(), 0, psky, pctx, pocc);
            Planner.Lookahead(la, I(), 0, psky, pctx, pocc, 6, 0.6f);
            Console.WriteLine("    O with a look at the next I: " + la[0] + " next " + la[0].NextScore + " (" + sw.ElapsedMilliseconds + " ms)");
            Check(!float.IsNaN(la[0].NextScore) && sw.ElapsedMilliseconds < 400, "lookahead runs and is quick enough");
            Check(sw.ElapsedMilliseconds < 700, "fast enough");
        }

        Console.WriteLine("structure: weight, levers, counterweight, ivy");
        {
            // a ledge: floor block 0..2 wide at y -1..0, a static roof above x 0..1 at y 1..2 (a notch of height 1 at x 0..1)
            var floorB = Body.FromBoxes(new[] { new Box(-2, -1, 1, 0), new Box(-2, 1, 1, 2), new Box(-2, 0, -1, 1) }, true); floorB.Floor = true;
            var st = new Structure(new[] { floorB });
            // I flat, inserted a full cell into the notch (x -1..3): pinned under the roof → holds
            var deep = st.With(Body.FromBoxes(new[] { new Box(0, 0, 4, 1) }));
            Check(deep.Pinned && deep.Tip - st.BaseTip < 0.01f, "I with one full cell in the notch (3 hanging out) is held like a shelf (pinned " + deep.Pinned + ", tip " + deep.Tip + ")");
            // only half a cell in (x 0.5..4.5): not enough grip → tips
            var shallow = st.With(Body.FromBoxes(new[] { new Box(0.5f, 0, 4.5f, 1) }));
            Check(!shallow.Pinned && shallow.Tip > 0.5f, "half a cell in the notch does not hold (tip " + shallow.Tip + ")");

            // counterweight: a plank on a 1-wide post hangs out to the right and tips; a weight on its left end saves it
            var ground = Body.FromBoxes(new[] { new Box(-6, -1, 6, 0) }, true); ground.Floor = true;
            var post = Body.FromBoxes(new[] { new Box(-0.5f, 0, 0.5f, 3) });
            var plank = Body.FromBoxes(new[] { new Box(-1.5f, 3, 3.5f, 4) });
            var st2 = new Structure(new[] { ground, post, plank });
            Check(st2.BaseTip > 0.1f, "plank hanging out tips on its own (" + st2.BaseTip + ")");
            var weight = st2.With(Body.FromBoxes(new[] { new Box(-1.5f, 4, -0.5f, 6) }));
            Check(weight.Tip < st2.BaseTip - 0.1f, "a brick on the short end is a counterweight (" + st2.BaseTip + " -> " + weight.Tip + ")");
            var worse = st2.With(Body.FromBoxes(new[] { new Box(2.5f, 4, 3.5f, 6) }));
            Check(worse.Tip > st2.BaseTip, "a brick on the long end makes it worse (" + worse.Tip + ")");

            // ivy: a brick reaching out sideways from a pinned brick holds only when tied
            var st3 = new Structure(new[] { floorB, Body.FromBoxes(new[] { new Box(0, 0, 4, 1) }) });
            var reach = Body.FromBoxes(new[] { new Box(3, 1, 7, 2) });
            var plain = st3.With(reach);
            var tied = st3.With(Body.FromBoxes(new[] { new Box(3, 1, 7, 2) }, false, true));
            Check(plain.Tip > tied.Tip + 0.5f && tied.Fused, "ivy ties the outward brick to the pinned one (" + plain.Tip + " -> " + tied.Tip + ")");
        }

        Console.WriteLine("race: the winning brick");
        {
            var rsky = Floor(-3, 3, 0);
            AddBox(rsky, -3, 0, 3, 8);
            var rctx = Ctx(GameKind.Race, -3, 3, 0, 10f);
            rctx.FinishY = 10.5f;
            var rl = Planner.Evaluate(I(), 0, rsky, rctx);
            Check(rl[0].Finisher && rl[0].QuarterTurns % 2 == 1, "a standing I crosses the line and wins: " + rl[0]);
        }

        Console.WriteLine("lookahead keeps room for the next brick");
        {
            // a 4-wide well and a flat shelf: an O into the well would leave a 2-wide gap; the next brick is an I
            var lsky = Floor(-4, 4, 0);
            AddBox(lsky, -4, 0, -2, 4); AddBox(lsky, 2, 0, 4, 4);
            var lctx = Ctx(GameKind.Puzzle, -4, 4, 0, 6f);
            var plainO = Planner.Evaluate(O(), 0, lsky, lctx);
            var withNext = Planner.Evaluate(O(), 0, lsky, lctx);
            Planner.Lookahead(withNext, I(), 0, lsky, lctx, null, 6, 0.6f);
            Console.WriteLine("    plain best " + plainO[0] + " | with next " + withNext[0] + " next " + withNext[0].NextScore);
            Check(withNext.Count == plainO.Count && !float.IsNaN(withNext[0].NextScore), "same candidates, each top one looked ahead");
        }

        Console.WriteLine(failures == 0 ? "ALL OK" : failures + " FAILED");
        Environment.Exit(failures == 0 ? 0 : 1);
    }
}
