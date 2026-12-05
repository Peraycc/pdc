using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Сильные заклинания и удача (с 0.16).
    ///
    /// Как игра выбирает набор светлых заклинаний (RubberBandingSpellPicker): по правилам, первое подходящее.
    /// Сильные наборы (AUTO_BUILD, PETRIFY, MINIBASE…) включаются, когда игрок отстаёт от лидера по высоте
    /// (HIGHEST_TOWER − TOWER_HEIGHT) на 8 и 15 клеток. Делим эти пороги на StrongMult × удача игрока:
    /// при 1.5 сильные приходят заметно раньше (8 → 5.3, 15 → 10).
    ///
    /// Удача — множитель на игрока, по умолчанию 1. Её будут менять заклинания «удача+»/«удача−»;
    /// пока — через API /luck?slot=…&amp;v=1.5. Пороги пересчитываются на лету.
    /// </summary>
    internal static class Luck
    {
        internal static ConfigEntry<float> StrongMult;

        private class Cond { public DifferenceCompareConditionFloat C; public float Base; public GameModel Model; }
        private static readonly List<Cond> Conds = new List<Cond>();
        private static readonly Dictionary<string, float> Values = new Dictionary<string, float>();
        private static System.Reflection.FieldInfo _diff, _dm, _tdm;
        private static float _next;

        public static void Bind(ConfigFile cfg, Harmony h)
        {
            StrongMult = cfg.Bind("Spells", "StrongMult", 1.5f, "Во сколько раз легче получить сильные (жёлтые) заклинания: пороги отставания делятся на это число.");
            _diff = AccessTools.Field(typeof(DifferenceCompareConditionFloat), "_targetDifference");
            _dm = AccessTools.Field(typeof(CompareConditionFloatFactory), "_dataModelName");
            _tdm = AccessTools.Field(typeof(DifferenceCompareConditionFloatFactory), "_targetDataModelName");
            var m = AccessTools.Method(typeof(DifferenceCompareConditionFloatFactory), "CreateCondition");
            if (m == null || _diff == null) { Plugin.Log.LogWarning("[luck] CreateCondition not found"); return; }
            try { h.Patch(m, postfix: new HarmonyMethod(typeof(Luck), "CreatePostfix")); }
            catch (Exception e) { Plugin.Log.LogWarning("[luck] patch: " + e.Message); }
        }

        private static void CreatePostfix(DifferenceCompareConditionFloatFactory __instance, GameModel gameModel, AbstractCondition __result)
        {
            try
            {
                var c = __result as DifferenceCompareConditionFloat;
                if (c == null) return;
                if ((_dm.GetValue(__instance) as string) != "HIGHEST_TOWER" || (_tdm.GetValue(__instance) as string) != "TOWER_HEIGHT") return;
                var cond = new Cond { C = c, Base = (float)_diff.GetValue(c), Model = gameModel };
                Conds.Add(cond);
                Apply(cond, 1f);
            }
            catch (Exception e) { Plugin.Log.LogWarning("[luck] " + e.Message); }
        }

        private static void Apply(Cond c, float luck)
        {
            float k = Mathf.Max(0.1f, StrongMult.Value * luck);
            _diff.SetValue(c.C, c.Base / k);
        }

        public static float Get(string slot)
        {
            float v;
            return slot != null && Values.TryGetValue(slot, out v) ? v : 1f;
        }

        public static void Set(string slot, float v)
        {
            if (slot == null) return;
            Values[slot] = Mathf.Clamp(v, 0.1f, 10f);
            _next = 0f;
        }

        public static void Update()
        {
            if (Plugin.SeenGames.Count == 0) { if (Conds.Count > 0) Conds.Clear(); if (Values.Count > 0) Values.Clear(); return; }
            if (Time.realtimeSinceStartup < _next) return;
            _next = Time.realtimeSinceStartup + 1f;
            foreach (var c in Conds)
            {
                float luck = 1f;
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    object gm = null;
                    try { gm = StateReader.F(g, "_gameModel") ?? StateReader.F(g, "gameModel"); } catch { }
                    if (ReferenceEquals(gm, c.Model)) { luck = Get(Plugin.GameSlotId(g)); break; }
                }
                try { Apply(c, luck); } catch { }
            }
        }

        public static void Write(Json j)
        {
            j.Obj().P("strongMult", StrongMult != null ? StrongMult.Value : 1f).P("rules", Conds.Count);
            j.Key("luck").Obj();
            foreach (var kv in Values) j.P(kv.Key, kv.Value);
            j.EndObj();
            j.EndObj();
        }
    }
}
