using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>Reads the live game state (towers, bricks, current brick, spells) into JSON.</summary>
    public static class StateReader
    {
        private static readonly Dictionary<string, FieldInfo> _fields = new Dictionary<string, FieldInfo>();
        private static readonly Dictionary<string, PropertyInfo> _props = new Dictionary<string, PropertyInfo>();

        public static object F(object obj, string name)
        {
            if (obj == null) return null;
            var t = obj.GetType();
            string key = t.FullName + "|" + name;
            FieldInfo fi;
            if (!_fields.TryGetValue(key, out fi))
            {
                fi = AccessTools.Field(t, name);
                _fields[key] = fi;
            }
            if (fi == null) return null;
            try { return fi.GetValue(obj); } catch { return null; }
        }

        public static object P(object obj, string name)
        {
            if (obj == null) return null;
            var t = obj.GetType();
            string key = t.FullName + "|" + name;
            PropertyInfo pi;
            if (!_props.TryGetValue(key, out pi))
            {
                pi = AccessTools.Property(t, name);
                _props[key] = pi;
            }
            if (pi == null) return null;
            try { return pi.GetValue(obj, null); } catch { return null; }
        }

        private static float Fl(object o, float def = float.NaN)
        {
            if (o is float) return (float)o;
            if (o is int) return (int)o;
            if (o is double) return (float)(double)o;
            return def;
        }

        /// <summary>Value of a game DataModel (DataModelString/Float/Int/Bool) or null.</summary>
        public static object ModelValue(object model)
        {
            return model == null ? null : P(model, "value");
        }

        public static string Build(IList<AbstractGameController> games, object gameMode, PurDevice device, string deviceSlot, bool includeColliders, Action<Json> extra = null)
        {
            var j = new Json();
            j.Obj();
            j.P("t", Time.realtimeSinceStartup);
            j.P("scene", UnityEngine.SceneManagement.SceneManager.GetActiveScene().name);

            j.Key("device").Obj();
            j.P("attached", device != null && device.IsAttached);
            j.P("slot", deviceSlot);
            j.EndObj();

            j.Key("mode");
            if (gameMode == null) j.Null();
            else
            {
                j.Obj();
                j.P("type", gameMode.GetType().Name);
                var target = P(gameMode, "targetHeight");
                if (target != null) j.P("targetHeight", Fl(target));
                var targetModel = F(gameMode, "_targetHeightModel");
                if (targetModel != null) j.P("targetHeightNow", Fl(ModelValue(targetModel)));
                var highest = F(gameMode, "_highestTowerModel");
                if (highest != null) j.P("highestTower", Fl(ModelValue(highest)));
                j.EndObj();
            }

            j.Key("games").Arr();
            foreach (var g in games)
            {
                try { WriteGame(j, g, includeColliders); }
                catch (Exception e) { j.Obj().P("error", e.GetType().Name + ": " + e.Message).EndObj(); }
            }
            j.EndArr();
            if (extra != null) extra(j);
            j.EndObj();
            return j.ToString();
        }

        private static void WriteGame(Json j, AbstractGameController g, bool includeColliders)
        {
            j.Obj();
            j.P("type", g.GetType().Name);
            j.P("id", g.id);
            j.P("index", (int)(F(g, "_gameIndex") ?? -1));
            j.P("wizardId", g.wizardId);
            j.P("finished", g.finished);
            var user = g.user;
            j.P("user", user != null ? SafeName(user) : null);
            var playerModel = F(g, "_playerModel");
            j.P("player", playerModel != null ? ModelValue(playerModel) as string : null);

            var container = F(g, "_gameWorldContainer") as GameObject;
            if (container != null)
            {
                var pos = container.transform.position;
                j.Key("origin").Arr().Num(pos.x).Num(pos.y).EndArr();
            }

            var data = g.gameData;
            if (data != null)
            {
                j.Key("data").Obj();
                j.P("towerHeight", Fl(ModelValue(data.towerHeight)));
                j.P("towerWidth", Fl(ModelValue(data.towerWidth)));
                j.P("brickCount", (int)(ModelValue(data.brickCount) ?? -1));
                j.P("bricksDropped", (int)(ModelValue(data.bricksDropped) ?? -1));
                j.P("bricksPlaced", (int)(ModelValue(data.bricksPlaced) ?? -1));
                j.P("next", ModelValue(data.nextBrick) as string);
                j.EndObj();
            }

            var tower = F(g, "_tower") as Tower;
            if (tower != null)
            {
                j.P("height", tower.height);
                // puzzle laser in world y (tower local frame offset taken from the floor)
                if (tower.floor != null)
                {
                    var fp = Bot.PurBot.Pivot(tower.floor);
                    float laser = Bot.PurBot.LaserWorldY(g, fp.y - tower.floor.y);
                    if (!float.IsNaN(laser)) j.P("laserY", laser);
                }
                var floor = tower.floor;
                if (floor != null)
                {
                    j.Key("floor").Obj();
                    j.P("x", floor.x).P("y", floor.y).P("top", floor.top).P("w", floor.width);
                    j.EndObj();
                    j.Key("floorPart");
                    WritePart(j, floor, true);
                }
                j.Key("tower").Arr();
                var parts = tower.towerParts;
                if (parts != null)
                    foreach (var part in parts)
                        WritePart(j, part, includeColliders);
                j.EndArr();
            }

            // local player: current brick, spells, controls
            var lgpc = F(g, "_localGamePlayController");
            if (lgpc != null)
            {
                j.P("controllerId", F(lgpc, "_gameControllerId") as string);
                var cur = F(lgpc, "_currentBrick") as TowerPart;
                j.Key("current");
                if (cur == null) j.Null(); else WritePart(j, cur, true);

                var spellControl = F(lgpc, "_spellControl");
                if (spellControl != null)
                {
                    j.Key("spells").Obj();
                    j.P("light", ModelValue(F(spellControl, "_spellModel")) as string);
                    j.P("dark", ModelValue(F(spellControl, "_spellModelDark")) as string);
                    j.EndObj();
                }
                var bc = F(lgpc, "_brickControl") as BrickControl;
                if (bc != null)
                {
                    j.Key("control").Obj();
                    j.P("moveStep", bc.brickMoveStep);
                    j.P("nudgeStep", bc.brickNudgeStep);
                    j.P("rotDeg", bc.brickRotationDegrees);
                    j.P("dropSpeed", Fl(P(bc, "currentBrickDropSpeed")));
                    j.P("paused", (bool)(P(bc, "paused") ?? false));
                    j.EndObj();
                }
                float wind = PurBridge.Bot.PurBot.Wind(lgpc);
                if (wind != 0) j.P("wind", wind);
            }
            j.EndObj();
        }

        private static string SafeName(IUser user)
        {
            try { return user.name; } catch { return null; }
        }

        public static void WritePart(Json j, TowerPart part, bool includeColliders)
        {
            if (part == null) { j.Null(); return; }
            j.Obj();
            j.P("k", part.GetType().Name);
            var brick = part as Brick;
            if (brick != null)
            {
                j.P("r", brick.resourceId);
                j.P("rot", brick.zRotation);
                j.P("st", brick.stable);
                j.P("ph", brick.physical);
            }
            j.P("x", part.x).P("y", part.y);
            j.P("top", part.top).P("bot", part.bottom);
            j.P("w", part.width).P("h", part.height);
            if (includeColliders)
            {
                var cols = part.colliders;
                if (cols != null)
                {
                    j.Key("col").Arr();
                    foreach (var c in cols) if (c != null && !c.isTrigger) WriteCollider(j, c);
                    j.EndArr();
                }
            }
            j.EndObj();
        }

        private static void WriteCollider(Json j, Collider2D c)
        {
            if (c == null) { j.Null(); return; }
            var tr = c.transform;
            var box = c as BoxCollider2D;
            if (box != null)
            {
                var o = box.offset;
                var h = box.size * 0.5f;
                j.Arr();
                Pt(j, tr.TransformPoint(new Vector3(o.x - h.x, o.y - h.y, 0)));
                Pt(j, tr.TransformPoint(new Vector3(o.x + h.x, o.y - h.y, 0)));
                Pt(j, tr.TransformPoint(new Vector3(o.x + h.x, o.y + h.y, 0)));
                Pt(j, tr.TransformPoint(new Vector3(o.x - h.x, o.y + h.y, 0)));
                j.EndArr();
                return;
            }
            var poly = c as PolygonCollider2D;
            if (poly != null)
            {
                for (int p = 0; p < poly.pathCount; p++)
                {
                    j.Arr();
                    foreach (var v in poly.GetPath(p))
                        Pt(j, tr.TransformPoint(new Vector3(v.x + poly.offset.x, v.y + poly.offset.y, 0)));
                    j.EndArr();
                }
                return;
            }
            var b = c.bounds;
            j.Arr();
            Pt(j, new Vector3(b.min.x, b.min.y, 0));
            Pt(j, new Vector3(b.max.x, b.min.y, 0));
            Pt(j, new Vector3(b.max.x, b.max.y, 0));
            Pt(j, new Vector3(b.min.x, b.max.y, 0));
            j.EndArr();
        }

        private static void Pt(Json j, Vector3 v)
        {
            j.Arr().Num(v.x).Num(v.y).EndArr();
        }

        /// <summary>One-time dump of types and members we touch, to check the map of the code.</summary>
        public static string Schema(IList<AbstractGameController> games)
        {
            var sb = new System.Text.StringBuilder();
            foreach (var g in games)
            {
                sb.AppendLine("game " + g.GetType().FullName + " id=" + g.id);
                var tower = F(g, "_tower") as Tower;
                if (tower != null && tower.towerParts != null)
                {
                    int n = 0;
                    foreach (var part in tower.towerParts)
                    {
                        if (n++ > 3) break;
                        sb.Append("  part " + part.GetType().Name);
                        var cols = part.colliders;
                        if (cols != null)
                        {
                            sb.Append(" colliders=" + cols.Length);
                            foreach (var c in cols) sb.Append(" " + (c == null ? "null" : c.GetType().Name));
                        }
                        sb.AppendLine();
                    }
                }
                var lgpc = F(g, "_localGamePlayController");
                if (lgpc != null)
                {
                    sb.AppendLine("  lgpc " + lgpc.GetType().FullName + " controllerId=" + F(lgpc, "_gameControllerId"));
                    var gah = F(lgpc, "_gameActionHandler");
                    sb.AppendLine("  actionHandler " + (gah == null ? "null" : gah.GetType().FullName));
                }
            }
            return sb.ToString();
        }
    }
}
