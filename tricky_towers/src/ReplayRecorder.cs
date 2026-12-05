using System;
using System.Collections.Generic;
using System.IO;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Records every match to BepInEx/pur_replays/&lt;date&gt;_&lt;mode&gt;.jsonl for the replay viewer (http://127.0.0.1:7777/replay)
    /// and for offline analysis. One JSON object per line:
    ///   {"k":"start", mode, version, pur, players}
    ///   {"k":"shape", id, r, polys}          — outline of a tower part in its own (unrotated, unscaled) frame, once
    ///   {"k":"f", t, kf?, g:[{id, p:[[id,x,y,rot,scale]], x:[removed ids], c:currentId, laser, fin, h}], b:{bot}, o:[[x,y]]}
    ///                                        — 15 per second; only parts that moved since the last frame (kf = all of them)
    ///   {"k":"e", t, ev}                     — events (place, lose, spell, finish, replan, orb …)
    ///   {"k":"d", t, d}                      — Pur's decisions (the same object as in pur_bot.jsonl)
    ///   {"k":"end", t}
    /// </summary>
    public class ReplayRecorder
    {
        public string Dir;
        public bool Enabled = true;
        public int KeepFiles = 60;

        private StreamWriter _w;
        private object _mode;
        private float _t0, _nextFrame, _nextKey, _lastSeen, _nextFlush;
        private int _eventSeq, _decisionSeq;
        private readonly Dictionary<object, int> _ids = new Dictionary<object, int>();
        private readonly Dictionary<int, float[]> _last = new Dictionary<int, float[]>();
        private readonly Dictionary<string, HashSet<int>> _present = new Dictionary<string, HashSet<int>>();
        private int _nextId = 1;
        public string CurrentFile;

        public void Tick(float now, List<AbstractGameController> games, object mode, Bot.PurBot bot, string purSlot)
        {
            if (!Enabled || string.IsNullOrEmpty(Dir)) { Close(now); return; }
            if (games.Count > 0) _lastSeen = now;
            if (_w != null && (now - _lastSeen > 3f || (mode != null && !ReferenceEquals(mode, _mode)))) Close(now);
            if (_w == null)
            {
                if (games.Count == 0 || mode == null) return;
                Open(now, games, mode, purSlot);
            }
            if (now < _nextFrame) return;
            _nextFrame = now + 1f / 15f;
            bool key = now >= _nextKey;
            if (key) _nextKey = now + 5f;
            try { Frame(now, games, bot, key); } catch (Exception e) { Plugin.Log.LogWarning("Replay: " + e.Message); Close(now); }
            if (now >= _nextFlush) { _nextFlush = now + 1f; try { _w.Flush(); } catch { } }
        }

        private void Open(float now, List<AbstractGameController> games, object mode, string purSlot)
        {
            try
            {
                Directory.CreateDirectory(Dir);
                Prune();
                string name = DateTime.Now.ToString("yyyy-MM-dd_HH-mm-ss") + "_" + mode.GetType().Name.Replace("GameMode", "") + ".jsonl";
                CurrentFile = name;
                _w = new StreamWriter(Path.Combine(Dir, name), false, new System.Text.UTF8Encoding(false));
                _mode = mode;
                _t0 = now;
                _nextFrame = 0;
                _nextKey = 0;
                _ids.Clear();
                _last.Clear();
                _present.Clear();
                _nextId = 1;
                _eventSeq = Events.Count;
                var j = new Json().Obj().P("k", "start").P("mode", mode.GetType().Name).P("version", Plugin.Version)
                    .P("time", DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss")).P("pur", purSlot);
                j.Key("players").Arr();
                foreach (var g in games)
                    j.Obj().P("id", g.id).P("wizard", g.wizardId).P("pur", g.id == purSlot).EndObj();
                j.EndArr().EndObj();
                _w.WriteLine(j.ToString());
            }
            catch (Exception e)
            {
                Plugin.Log.LogWarning("Replay: cannot open: " + e.Message);
                _w = null;
            }
        }

        private void Prune()
        {
            try
            {
                var files = new List<string>(Directory.GetFiles(Dir, "*.jsonl"));
                files.Sort(StringComparer.Ordinal);
                while (files.Count >= KeepFiles) { File.Delete(files[0]); files.RemoveAt(0); }
            }
            catch { }
        }

        public void Close(float now)
        {
            if (_w == null) return;
            try
            {
                _w.WriteLine("{\"k\":\"end\",\"t\":" + F(now - _t0) + "}");
                _w.Close();
            }
            catch { }
            _w = null;
            _mode = null;
        }

        private int Id(object o)
        {
            int id;
            if (!_ids.TryGetValue(o, out id)) { id = _nextId++; _ids[o] = id; }
            return id;
        }

        private void Frame(float now, List<AbstractGameController> games, Bot.PurBot bot, bool key)
        {
            float t = now - _t0;
            // events and decisions first, so the viewer sees them at their time
            foreach (var ev in Events.Since(_eventSeq, out _eventSeq))
                _w.WriteLine("{\"k\":\"e\",\"t\":" + F(t) + ",\"ev\":" + ev + "}");
            if (Bot.PurBot.DecisionSeq != _decisionSeq && Bot.PurBot.LastDecision != null)
            {
                _decisionSeq = Bot.PurBot.DecisionSeq;
                _w.WriteLine("{\"k\":\"d\",\"t\":" + F(t) + ",\"d\":" + Bot.PurBot.LastDecision + "}");
            }

            var shapes = new List<string>();
            var j = new Json().Obj().P("k", "f").P("t", t);
            if (key) j.P("kf", 1);
            j.Key("g").Arr();
            foreach (var g in games)
            {
                var tower = StateReader.F(g, "_tower") as Tower;
                if (tower == null) continue;
                HashSet<int> present;
                if (!_present.TryGetValue(g.id, out present)) { present = new HashSet<int>(); _present[g.id] = present; }
                var now_ = new HashSet<int>();
                j.Obj().P("id", g.id);
                j.Key("p").Arr();
                var parts = new List<TowerPart>();
                if (tower.floor != null) parts.Add(tower.floor);
                if (tower.towerParts != null) foreach (var p in tower.towerParts) if (p != null && !ReferenceEquals(p, tower.floor)) parts.Add(p);
                // the falling brick and the roof are not tower parts yet
                var lgpc = StateReader.F(g, "_localGamePlayController") ?? StateReader.F(g, "_remoteGamePlayController");
                var cur = StateReader.F(lgpc, "_currentBrick") as Brick;
                var roofCtl = StateReader.F(g, "_roofController");
                var roof = StateReader.F(roofCtl, "_currentBrick") as Brick;
                if (cur != null && !parts.Contains(cur)) parts.Add(cur);
                if (roof != null && !parts.Contains(roof)) parts.Add(roof);
                foreach (var part in parts)
                {
                    GameObject go = null;
                    try { go = part.hasGameObject ? part.gameObject : null; } catch { }
                    if (go == null) continue;
                    int id = Id(part);
                    now_.Add(id);
                    if (!_last.ContainsKey(id)) shapes.Add(Shape(id, part, go));
                    var tr = go.transform;
                    var pos = tr.position;
                    float rot = tr.eulerAngles.z;
                    float sc = tr.lossyScale.x;
                    var v = new[] { pos.x, pos.y, rot, sc };
                    float[] prev;
                    bool moved = !_last.TryGetValue(id, out prev) || Mathf.Abs(prev[0] - v[0]) > 0.005f || Mathf.Abs(prev[1] - v[1]) > 0.005f
                        || Mathf.Abs(Mathf.DeltaAngle(prev[2], v[2])) > 0.3f || Mathf.Abs(prev[3] - v[3]) > 0.01f;
                    if (moved || key)
                    {
                        _last[id] = v;
                        j.Arr().Num(id).Num(R2(v[0])).Num(R2(v[1])).Num(R1(v[2]));
                        if (Mathf.Abs(sc - 1f) > 0.01f) j.Num(R2(sc));
                        j.EndArr();
                    }
                }
                j.EndArr();
                var gone = new List<int>();
                foreach (var id in present) if (!now_.Contains(id)) gone.Add(id);
                if (gone.Count > 0)
                {
                    j.Key("x").Arr();
                    foreach (var id in gone) { j.Num(id); _last.Remove(id); }
                    j.EndArr();
                }
                _present[g.id] = now_;
                if (cur != null && cur.hasGameObject) j.P("c", Id(cur));
                if (roof != null && roof.hasGameObject) j.P("roof", Id(roof));
                float offY = 0;
                try { if (cur != null) offY = Bot.PurBot.Pivot(cur).y - cur.y; } catch { }
                float laser = Bot.PurBot.LaserWorldY(g, offY);
                if (!float.IsNaN(laser)) j.P("laser", R2(laser));
                if (_mode != null && Bot.PurBot.KindOf(_mode) == Bot.GameKind.Race)
                {
                    var tm = StateReader.ModelValue(StateReader.F(_mode, "_targetHeightModel"));
                    if (tm is float) j.P("fin", R2((float)tm));
                }
                j.P("h", R2(tower.height));
                if (g.finished) j.P("done", 1);
                j.EndObj();
            }
            j.EndArr();
            // Pur's hands
            if (bot != null && bot.Enabled)
            {
                j.Key("b").Obj().P("ph", bot.State.ToString()).P("n", bot.Note).P("game", bot.GameId);
                if (bot.Plan != null && bot.Plan.Shape != null && (bot.State != Bot.PurBot.Phase.Waiting))
                {
                    j.Key("plan").Arr();
                    foreach (var b in bot.Plan.Shape.Boxes)
                        j.Arr().Num(R2(bot.PlanPivotX + b.MinX)).Num(R2(bot.PlanPivotY + b.MinY)).Num(R2(bot.PlanPivotX + b.MaxX)).Num(R2(bot.PlanPivotY + b.MaxY)).EndArr();
                    j.EndArr();
                    if (bot.Plan.Tuck) j.P("tuckY", R2(bot.Plan.TuckY)).P("dropX", R2(bot.Plan.DropX));
                }
                j.EndObj();
            }
            // floating orbs (extra life) and SLOW balloons ([x, y, 1])
            var pts = new System.Collections.Generic.List<float[]>();
            lock (Patches.Orbs)
                foreach (var o in Patches.Orbs)
                {
                    try { if (o != null && o.hasGameObject && o.gameObject != null && o.gameObject.activeInHierarchy) { var p = o.gameObject.transform.position; pts.Add(new[] { p.x, p.y, 0f }); } }
                    catch { }
                }
            lock (Patches.Balloons)
                foreach (var o in Patches.Balloons)
                {
                    try { if (o != null && o.hasGameObject && o.gameObject != null && o.gameObject.activeInHierarchy) { var p = o.gameObject.transform.position; pts.Add(new[] { p.x, p.y, 1f }); } }
                    catch { }
                }
            if (pts.Count > 0)
            {
                j.Key("o").Arr();
                foreach (var p in pts)
                {
                    j.Arr().Num(R2(p[0])).Num(R2(p[1]));
                    if (p[2] > 0) j.Num(1);
                    j.EndArr();
                }
                j.EndArr();
            }
            j.EndObj();
            foreach (var s in shapes) _w.WriteLine(s);
            _w.WriteLine(j.ToString());
        }

        /// <summary>Outline of a part in its own frame (rotation and scale undone), so frames only need position, angle and scale.</summary>
        private static string Shape(int id, TowerPart part, GameObject go)
        {
            var j = new Json().Obj().P("k", "shape").P("id", id);
            var brick = part as Brick;
            j.P("r", brick != null ? brick.resourceId : part.GetType().Name);
            j.Key("polys").Arr();
            var canon = brick != null ? Bot.PurBot.CanonBoxes(brick.resourceId) : null;
            if (canon != null)
            {
                // the real prefab shape: a falling brick's colliders are shrunk and still growing when first seen
                foreach (var b in canon)
                    j.Arr().Arr().Num(b.MinX).Num(b.MinY).EndArr().Arr().Num(b.MaxX).Num(b.MinY).EndArr()
                        .Arr().Num(b.MaxX).Num(b.MaxY).EndArr().Arr().Num(b.MinX).Num(b.MaxY).EndArr().EndArr();
                return j.EndArr().EndObj().ToString();
            }
            var root = go.transform;
            foreach (var poly in Bot.PurBot.Polygons(part))
            {
                j.Arr();
                foreach (var p in poly)
                {
                    // world → root frame without scale: undo position and rotation, divide the scale out
                    var local = root.InverseTransformPoint(new Vector3(p[0], p[1], 0));
                    j.Arr().Num(R2(local.x)).Num(R2(local.y)).EndArr();
                }
                j.EndArr();
            }
            j.EndArr().EndObj();
            return j.ToString();
        }

        private static float R2(float v) { return Mathf.Round(v * 100f) / 100f; }
        private static float R1(float v) { return Mathf.Round(v * 10f) / 10f; }
        private static string F(float v) { return R2(v).ToString(System.Globalization.CultureInfo.InvariantCulture); }
    }
}
