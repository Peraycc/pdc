using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Жизни в выживании (с 0.21).
    ///  • StartLives — сколько сердец со старта (0 — как в игре, обычно 3).
    ///  • ExtraCells — пустые запасные ячейки: их заполняют «+1 жизнь» (PUR_SURVIVE) и шар лишней жизни.
    /// Почему раньше «+1 сверх нормы» не работало: у модели HEALTH есть maxValue (= жизни со старта), и
    /// DataModelInt._SetValue молча отбрасывает значения больше него. А сердечки (WizardHealthView) рисуются
    /// по значению модели в момент создания. Поэтому: после SurvivalGameMode._FillGameModel ставим
    /// maxValue = жизни + запас и значение = жизни + запас (сердечек нарисуется с запасом), а сразу после
    /// создания вида значение опускаем до жизней — запасные сердечки остаются пустыми.
    /// У соперников по сети maxValue большой: их жизни приходят от их клиента, отбрасывать нельзя.
    /// </summary>
    internal static class Health
    {
        internal static ConfigEntry<int> StartLives;
        internal static ConfigEntry<int> ExtraCells;

        private class Pend { public DataModelInt Model; public int Lives; public float At; }
        private static readonly List<Pend> Pending = new List<Pend>();
        private static readonly Dictionary<DataModelInt, int> Lives = new Dictionary<DataModelInt, int>();
        private static string _note;

        public static void Bind(ConfigFile cfg, Harmony h)
        {
            StartLives = cfg.Bind("Health", "StartLives", 5, "Выживание: сердец со старта (0 — как в игре, обычно 3). По сети берётся у хоста.");
            ExtraCells = cfg.Bind("Health", "ExtraCells", 1, "Выживание: пустые запасные ячейки здоровья, их заполняют «+1 жизнь» и шар лишней жизни.");
            try
            {
                var fill = AccessTools.Method(typeof(SurvivalGameMode), "_FillGameModel");
                if (fill != null) h.Patch(fill, postfix: new HarmonyMethod(typeof(Health), "FillPostfix"));
                else _note = "SurvivalGameMode._FillGameModel not found";
                var view = AccessTools.TypeByName("WizardHealthView");
                if (view != null) foreach (var c in view.GetConstructors()) h.Patch(c, postfix: new HarmonyMethod(typeof(Health), "ViewPostfix"));
            }
            catch (Exception e) { _note = e.Message; Plugin.Log.LogWarning("[health] " + e.Message); }
        }

        private static void FillPostfix(GameModel __0, AbstractGameController __1)
        {
            try
            {
                var m = __0 != null ? __0.GetDataModel<DataModelInt>("HEALTH") : null;
                if (m == null) return;
                int lives = StartLives.Value > 0 ? StartLives.Value : m.value;
                int cap = lives + Mathf.Max(0, ExtraCells.Value);
                // у соперника по сети — столько же сердечек (настройки у всех от хоста), но значения приходят от его клиента
                m.maxValue = __1 is LocalGameController ? cap : 99;
                m.value = cap;               // вид нарисует cap сердечек
                Lives[m] = lives;
                Pending.Add(new Pend { Model = m, Lives = lives, At = Time.time });
            }
            catch (Exception e) { _note = "fill: " + e.Message; }
        }

        private static void ViewPostfix(object __instance, DataModelInt model)
        {
            for (int i = Pending.Count - 1; i >= 0; i--)
                if (ReferenceEquals(Pending[i].Model, model))
                {
                    try { model.value = Pending[i].Lives; } catch { }
                    Pending.RemoveAt(i);
                }
        }

        public static void Update()
        {
            try { CheckEnd(); } catch (Exception e) { _note = "end: " + e.Message; }
            if (Plugin.SeenGames.Count == 0 && Lives.Count > 0 && Pending.Count == 0) Lives.Clear();
            // вид так и не создался (или создался раньше) — всё равно вернуть стартовые жизни
            for (int i = Pending.Count - 1; i >= 0; i--)
                if (Time.time - Pending[i].At > 3f) { try { Pending[i].Model.value = Pending[i].Lives; } catch { } Pending.RemoveAt(i); }
        }

        // ---------------- конец раунда (0.21.3) ----------------
        // Выживание кончается, когда все, кроме одного, потеряли жизни (LastCompoundCondition над условиями «HEALTH ≤ 0»).
        // Бывало, что соперник выбыл, а раунд не кончался. Страховка: локальная игра, выбыли все, кроме одного,
        // прошло 2.5 с, а условие так и не сработало — запускаем его сами (тот же путь, что у игры: _OnSuccess
        // составного условия → конец режима с победителем). В лог — состояние условия, чтобы найти причину.
        private static object _endMode;
        private static float _soloSince = -1f;
        private static bool _endForced;
        internal static int EndFixes;

        private static void CheckEnd()
        {
            var mode = Plugin.CurrentMode as SurvivalGameMode;
            if (mode == null) return;
            if (!ReferenceEquals(mode, _endMode)) { _endMode = mode; _endForced = false; _soloSince = -1f; }
            if (_endForced) return;
            int total = 0;
            AbstractGameController alive = null;
            int aliveN = 0;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (g == null) continue;
                if (!(g is LocalGameController)) return; // по сети конец решает сама игра
                total++;
                if (!g.finished) { alive = g; aliveN++; }
            }
            if (total < 2 || aliveN != 1) { _soloSince = -1f; return; }
            try { var w = StateReader.F(alive, "_wizard") as AbstractWizard; if (w != null && w.winner) { _endForced = true; return; } } catch { }
            float now = Time.time;
            if (_soloSince < 0f) { _soloSince = now; return; }
            if (now - _soloSince < 2.5f) return;
            _endForced = true;

            var comp = Traverse.Create(mode).Field("_livesEndCondition").GetValue() as AbstractCompoundCondition;
            if (comp == null) { Plugin.Log.LogWarning("[endfix] нет _livesEndCondition"); return; }
            var conds = Traverse.Create(comp).Field("_conditions").GetValue() as List<AbstractCondition>;
            var succ = Traverse.Create(comp).Field("_succeededConditions").GetValue() as List<AbstractCondition>;
            bool done = false;
            try { done = (bool)Traverse.Create(comp).Field("_succeeded").GetValue(); } catch { }
            var hm = PurSpells.Health(alive);
            AbstractCondition win = null;
            if (conds != null)
                foreach (var c in conds)
                {
                    var cm = c is CompareConditionInt ? Traverse.Create(c).Field("_model").GetValue() as DataModelInt : null;
                    if (cm != null && ReferenceEquals(cm, hm)) { win = c; break; }
                }
            if (win == null && conds != null) foreach (var c in conds) if (succ == null || !succ.Contains(c)) { win = c; break; }
            Plugin.Log.LogWarning("[endfix] раунд не кончился: условий " + (conds != null ? conds.Count : -1) + ", выполнено " + (succ != null ? succ.Count : -1)
                + ", флаг " + done + ", игроков " + total + ", остался " + alive.id + " (жизней " + (hm != null ? hm.value : -1) + ")");
            if (done || win == null) return; // игра сама засчитала конец — не вмешиваемся
            var m = AccessTools.Method(typeof(AbstractCondition), "_OnSuccess");
            if (m == null) { Plugin.Log.LogWarning("[endfix] нет AbstractCondition._OnSuccess"); return; }
            try { Traverse.Create(comp).Field("_succeeded").SetValue(true); } catch { }
            m.Invoke(comp, new object[] { win });
            EndFixes++;
            Events.Add("endfix", alive.id, "forced");
        }

        /// <summary>Жизни со старта для этой модели (без запасных ячеек), или -1.</summary>
        internal static int StartOf(DataModelInt m)
        {
            int v;
            return m != null && Lives.TryGetValue(m, out v) ? v : -1;
        }

        /// <summary>+n жизней: сначала в пустые ячейки; если их нет — сверх (maxValue растёт, сердечко не рисуется).</summary>
        internal static bool Add(DataModelInt m, int n, out bool hidden)
        {
            hidden = false;
            if (m == null) return false;
            int want = m.value + n;
            if (want > m.maxValue) { m.maxValue = want; hidden = true; }
            m.value = want;
            return m.value == want;
        }

        public static void Write(Json j)
        {
            j.Obj().P("startLives", StartLives != null ? StartLives.Value : 0).P("extraCells", ExtraCells != null ? ExtraCells.Value : 0).P("pending", Pending.Count).P("endFixes", EndFixes).P("note", _note).EndObj();
        }
    }
}
