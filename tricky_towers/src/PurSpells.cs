using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Светлые заклинания Пура и выбор заклинаний (с 0.17).
    ///
    /// Светлые (на себя):
    ///  PUR_SURVIVE       — +1 жизнь сверх нормы (только в режимах с жизнями);
    ///  PUR_SURVIVE_FULL  — сильное: золотой шар полного восстановления жизней. Как EXTRA_LIFE, его надо поймать
    ///                      падающим блоком, но он выше, мельче и летит быстрее (0.20; выпадает в сильных наборах);
    ///  PUR_LUCK_UP       — удача ×1.5 до конца матча (больше вариантов выбора и сильные заклинания чаще);
    ///  PUR_CANNON        — твой следующий блок — пушка 2×4 (Cannon.cs).
    /// Тёмное:
    ///  PUR_LUCK_DOWN     — следующий выбор заклинания у цели сгорает.
    ///  PUR_KAZ           — твой следующий блок — КАЗ 3×2 (Cannon.cs).
    ///  PUR_EMP           — тёмное «Помехи»: у цели пушки и КАЗ не работают EmpSeconds.
    ///  PUR_FORTIFY       — «Укрепление»: лиана + окаменение на текущем блоке — неподвижная связка с соседями.
    ///
    /// Выбор: когда приходит светлое заклинание, у игрока 3 варианта (с удачей ≥1.4 — 4, с удачей ≤0.7 — 2).
    /// Пока висит выбор (3 с, каждое нажатие продлевает на 2.5 с), кнопка «светлое заклинание» листает варианты,
    /// а не применяет; потом выбор фиксируется и кнопка работает как обычно. Варианты рисуются над волшебником.
    /// У Пур выбора нет — она получает выпавшее. Всё — только локальная игра.
    /// </summary>
    internal static class PurSpells
    {
        internal const string Survive = "PUR_SURVIVE", SurviveFull = "PUR_SURVIVE_FULL", LuckUp = "PUR_LUCK_UP", LuckDown = "PUR_LUCK_DOWN", Kaz = "PUR_KAZ", Emp = "PUR_EMP", Fortify = "PUR_FORTIFY";

        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<float> LightShare;
        internal static ConfigEntry<float> LuckDownShare;
        internal static ConfigEntry<float> EmpShare;
        internal static ConfigEntry<bool> ChoiceOn;
        internal static ConfigEntry<float> ChoiceTime;

        private static readonly System.Reflection.FieldInfo FAvail = AccessTools.Field(typeof(AbstractSpellPicker), "_availableSpells");
        private static readonly System.Reflection.FieldInfo FSpell = AccessTools.Field(typeof(AbstractSpellPicker), "_spellModel");
        private static readonly System.Reflection.FieldInfo FPreview = AccessTools.Field(typeof(InstantSpellPicker), "_spellPreviewModel");
        private static readonly System.Reflection.FieldInfo FUnique = AccessTools.Field(typeof(InstantSpellPicker), "_uniqueAvailableSpells");

        // состояние матча
        /// <summary>Шары полного лечения (0.20): когда появились; подготовлены ли (подняты, уменьшены, окрашены).</summary>
        internal static readonly Dictionary<FloatingSpellOrb, float> HardOrbs = new Dictionary<FloatingSpellOrb, float>();
        private static readonly HashSet<FloatingSpellOrb> HardReady = new HashSet<FloatingSpellOrb>();
        internal static ConfigEntry<float> FullOrbPush, FullOrbScale, FullOrbLift;
        private static readonly HashSet<string> LuckDownPending = new HashSet<string>();
        private static readonly Dictionary<AbstractGameController, int> LastHealth = new Dictionary<AbstractGameController, int>();
        private static readonly Dictionary<AbstractGameController, int> StartHealth = new Dictionary<AbstractGameController, int>();

        private class Choice
        {
            public AbstractGameController Game;
            public DataModelString Model;
            public List<string> Options;
            public int Index;
            public float Until;
        }
        private static readonly Dictionary<object, Choice> Choices = new Dictionary<object, Choice>();
        private static readonly Dictionary<string, Sprite> IconCache = new Dictionary<string, Sprite>();
        private static string _note;
        private static int _cast;

        public static void Bind(ConfigFile cfg, Harmony h)
        {
            Enabled = cfg.Bind("PurSpells", "Enabled", true, "Светлые заклинания выживание/полное лечение/удача+ и тёмное удача−.");
            LightShare = cfg.Bind("PurSpells", "LightShare", 0.25f, "Доля новых светлых среди выпадающих светлых заклинаний.");
            LuckDownShare = cfg.Bind("PurSpells", "LuckDownShare", 0.1f, "Доля тёмного «удача−» среди тёмных.");
            EmpShare = cfg.Bind("PurSpells", "EmpShare", 0.12f, "Доля тёмного «Помехи» среди тёмных (только когда в матче есть пушки или КАЗ).");
            ChoiceOn = cfg.Bind("PurSpells", "Choice", false, "Выбор из 3–4 светлых заклинаний (кнопка заклинания листает варианты первые секунды). С 0.20 по умолчанию выключен; включается здесь или кнопкой в меню.");
            var choiceReset = cfg.Bind("PurSpells", "ChoiceReset020", false, "Служебное: выбор заклинаний уже выключен при переходе на 0.20.");
            if (!choiceReset.Value) { ChoiceOn.Value = false; choiceReset.Value = true; }
            FullOrbPush = cfg.Bind("PurSpells", "FullOrbPush", 1.1f, "Полное лечение: добавочная сила вбок к шару (у обычной жизни 1) — чем больше, тем быстрее улетает.");
            FullOrbScale = cfg.Bind("PurSpells", "FullOrbScale", 0.7f, "Полное лечение: размер шара относительно обычного шара жизни.");
            FullOrbLift = cfg.Bind("PurSpells", "FullOrbLift", 2.5f, "Полное лечение: насколько выше обычного шара жизни он появляется.");
            ChoiceTime = cfg.Bind("PurSpells", "ChoiceTime", 1.5f, "Сколько секунд длится выбор (каждое нажатие продлевает). С 0.21 — 1,5 вместо 3.");
            if (Mathf.Approximately(ChoiceTime.Value, 3f)) ChoiceTime.Value = 1.5f; // прежнее умолчание: долго

            DarkSpells.RegisterIcon("PUR_SURVIVE_FULL_SPELL_ICON", "icon_survive_full.png", "UNDO_SPELL_ICON");
            DarkSpells.RegisterIcon("PUR_SURVIVE_SPELL_ICON", "icon_survive.png", "UNDO_SPELL_ICON");
            DarkSpells.RegisterIcon("PUR_LUCK_UP_SPELL_ICON", "icon_luck_up.png", "UNDO_SPELL_ICON");
            DarkSpells.RegisterIcon("PUR_LUCK_DOWN_SPELL_ICON", "icon_luck_down.png", "FAST_SPELL_ICON");
            DarkSpells.RegisterIcon("PUR_KAZ_SPELL_ICON", "icon_kaz.png", "UNDO_SPELL_ICON");
            DarkSpells.RegisterIcon("PUR_EMP_SPELL_ICON", "icon_emp.png", "FAST_SPELL_ICON");
            DarkSpells.RegisterIcon("PUR_FORTIFY_SPELL_ICON", "icon_fortify.png", "IVY_SPELL_ICON");

            Patch(h, AccessTools.Method(typeof(InitSpellsCommand), "Execute"), null, "RegisterPostfix");
            Patch(h, AccessTools.Method(typeof(InstantSpellPicker), "_SetAvailableSpells"), "AvailablePrefix", null);
            Patch(h, AccessTools.Method(typeof(InstantSpellPicker), "_UpdateDarkSpells"), "DarkPrefix", "DarkPostfix");
            Patch(h, AccessTools.Method(typeof(RubberBandingSpellPicker), "_UpdateDarkSpells"), "DarkPrefix", "DarkPostfix");
            Patch(h, AccessTools.Method(typeof(InstantSpellPicker), "_StopPicking"), null, "StopPostfix");
            Patch(h, AccessTools.Method(typeof(SpellControl), "Activate"), "ActivatePrefix", null);
            Patch(h, AccessTools.Method(typeof(FloatingSpellOrb), "FixedUpdate"), null, "OrbFixedPostfix");
        }

        private static void Patch(Harmony h, System.Reflection.MethodInfo m, string pre, string post)
        {
            if (m == null) { Plugin.Log.LogWarning("[purspells] method not found for " + (pre ?? post)); return; }
            try { h.Patch(m, pre != null ? new HarmonyMethod(typeof(PurSpells), pre) : null, post != null ? new HarmonyMethod(typeof(PurSpells), post) : null); }
            catch (Exception e) { Plugin.Log.LogWarning("[purspells] patch " + m.Name + ": " + e.Message); }
        }

        // ---------------- регистрация ----------------

        private static void RegisterPostfix() { Register(); }

        public static void Register()
        {
            try
            {
                var sm = Singleton<SpellManager>.instance;
                if (sm == null) return;
                foreach (var suffix in new[] { "", "_SINGLE_PLAYER" })
                {
                    AbstractSpell light = null, dark = null;
                    if (sm.HasSpell("UNDO" + suffix)) light = sm.GetSpell("UNDO" + suffix);
                    if (sm.HasSpell("FAST" + suffix)) dark = sm.GetSpell("FAST" + suffix);
                    if (light != null)
                    {
                        Reg(sm, light, Survive + suffix, "PUR_SURVIVE_SPELL_ICON", new PurSelfEffect(PurSelfEffect.Kind.Survive), "SFX_SPAWN_LIFE");
                        RegFullLife(sm, suffix);
                        Reg(sm, light, LuckUp + suffix, "PUR_LUCK_UP_SPELL_ICON", new PurSelfEffect(PurSelfEffect.Kind.LuckUp), "SFX_CAST_LIGHT_MAGIC_1");
                        Reg(sm, light, DarkSpells.CannonSpell + suffix, "PUR_CANNON_SPELL_ICON", new PurCannonEffect(), "SFX_CAST_LIGHT_MAGIC_1");
                        Reg(sm, light, Kaz + suffix, "PUR_KAZ_SPELL_ICON", new PurCannonEffect(Cannon.Machine.Kaz), "SFX_CAST_LIGHT_MAGIC_1");
                    }
                    if (dark != null && !sm.HasSpell(LuckDown + suffix))
                        sm.RegisterSpell(new Spell(LuckDown + suffix, "PUR_LUCK_DOWN_SPELL_ICON", dark.preCastEffects,
                            new AbstractEffect[] { new GetCurrentBrickEffect(), new PurSelfEffect(PurSelfEffect.Kind.LuckDown) }, dark.postCastEffects, false));
                    // «Укрепление» — гибрид лианы и окаменения на текущем блоке: при посадке лиана оплетает соседей,
                    // а окаменение блока с лианой делает всю связку неподвижной (так устроено в самой игре:
                    // PetrifyBrickModifier._Petrify ставит static телу, если на блоке лиана)
                    AbstractSpell ivy = sm.HasSpell("IVY" + suffix) ? sm.GetSpell("IVY" + suffix) : (sm.HasSpell("IVY") ? sm.GetSpell("IVY") : null);
                    if (ivy != null && !sm.HasSpell(Fortify + suffix))
                        sm.RegisterSpell(new Spell(Fortify + suffix, "PUR_FORTIFY_SPELL_ICON", ivy.preCastEffects,
                            new AbstractEffect[] {
                                new AudioEffect("SFX_CAST_LIGHT_MAGIC_2", 1f, 0f, 1f, false, false, false, true),
                                new IvyEffect(),
                                new ApplyModifierEffect(new PetrifyBrickModifier(false, true), false, false, null) },
                            ivy.postCastEffects, true));
                    if (dark != null && !sm.HasSpell(Emp + suffix))
                        sm.RegisterSpell(new Spell(Emp + suffix, "PUR_EMP_SPELL_ICON", dark.preCastEffects,
                            new AbstractEffect[] { new GetCurrentBrickEffect(), new PurEmpEffect() }, dark.postCastEffects, false));
                }
            }
            catch (Exception e) { _note = "register: " + e.Message; Plugin.Log.LogWarning("[purspells] " + _note); }
        }

        /// <summary>Полное лечение (0.20) — копия EXTRA_LIFE, где эффект шара заменён на наш PurFullLifeEffect.</summary>
        private static void RegFullLife(SpellManager sm, string suffix)
        {
            string name = SurviveFull + suffix;
            if (sm.HasSpell(name)) return;
            AbstractSpell life = sm.HasSpell("EXTRA_LIFE" + suffix) ? sm.GetSpell("EXTRA_LIFE" + suffix) : (sm.HasSpell("EXTRA_LIFE") ? sm.GetSpell("EXTRA_LIFE") : null);
            if (life == null || life.spellEffects == null) return;
            bool found = false;
            var pre = SwapLife(life.preCastEffects, ref found);
            var fx = SwapLife(life.spellEffects, ref found);
            var post = SwapLife(life.postCastEffects, ref found);
            if (!found) { _note = "EXTRA_LIFE без SpawnExtraLifeEffect"; Plugin.Log.LogWarning("[purspells] " + _note); return; }
            sm.RegisterSpell(new Spell(name, "PUR_SURVIVE_FULL_SPELL_ICON", pre, fx, post, true));
        }

        private static AbstractEffect[] SwapLife(AbstractEffect[] src, ref bool found)
        {
            if (src == null) return null;
            var r = new AbstractEffect[src.Length];
            for (int i = 0; i < src.Length; i++)
            {
                if (src[i] is SpawnExtraLifeEffect && !(src[i] is PurFullLifeEffect)) { r[i] = new PurFullLifeEffect(); found = true; }
                else r[i] = src[i];
            }
            return r;
        }

        /// <summary>Шар полного лечения пойман падающим блоком: игра уже дала +1, доводим до стартовых жизней.</summary>
        internal static void FullLifeCaught(AbstractGameController g)
        {
            if (g == null) return;
            var h = Health(g);
            if (h == null) return;
            int full;
            if (!StartHealth.TryGetValue(g, out full)) full = h.value;
            if (h.value < full) h.value = full;
            LastHealth[g] = h.value;
            RefreshHearts(g);
            Toast.Show("Пойман золотой шар: жизни восстановлены (" + g.id + ")", new Color(1f, 0.8f, 0.3f));
            Events.Add("pur_spell", g.id, "SurviveFull caught");
        }

        /// <summary>Шар полного лечения: в первый кадр — выше, мельче и золотой; дальше каждый физический кадр — добавочный толчок вбок.</summary>
        private static void OrbFixedPostfix(FloatingSpellOrb __instance)
        {
            try
            {
                if (!HardOrbs.ContainsKey(__instance) || !__instance.hasGameObject) return;
                var go = __instance.gameObject;
                if (go == null) return;
                var rb = go.GetComponent<Rigidbody2D>();
                if (!HardReady.Contains(__instance))
                {
                    HardReady.Add(__instance);
                    float k = Mathf.Clamp(FullOrbScale.Value, 0.3f, 1.5f);
                    go.transform.localScale = go.transform.localScale * k;
                    var up = new Vector3(0f, Mathf.Clamp(FullOrbLift.Value, 0f, 10f), 0f);
                    go.transform.position += up;
                    if (rb != null) rb.position += (Vector2)up;
                    foreach (var r in go.GetComponentsInChildren<SpriteRenderer>(true)) if (r != null) r.color = new Color(1f, 0.82f, 0.25f, r.color.a);
                }
                if (rb != null) rb.AddForce(new Vector2(Mathf.Clamp(FullOrbPush.Value, 0f, 5f), 0f));
            }
            catch { }
        }

        private static void Reg(SpellManager sm, AbstractSpell like, string name, string icon, AbstractEffect effect, string sfx)
        {
            if (sm.HasSpell(name)) return;
            sm.RegisterSpell(new Spell(name, icon, like.preCastEffects,
                new AbstractEffect[] { new AudioEffect(sfx, 1f, 0f, 1f, false, false, false, true), effect }, like.postCastEffects, true));
        }

        // ---------------- выпадение ----------------

        private static bool HasHealth()
        {
            foreach (var g in Plugin.SeenGames.Keys) if (Health(g) != null) return true;
            return false;
        }

        private static void AvailablePrefix(ref string[] newAvailableSpells)
        {
            try
            {
                if (Enabled == null || !Enabled.Value || !NetSync.Allowed || newAvailableSpells == null || newAvailableSpells.Length == 0) return;
                var sm = Singleton<SpellManager>.instance;
                if (sm == null || !sm.HasSpell(LuckUp)) { Register(); if (sm == null || !sm.HasSpell(LuckUp)) return; }
                var list = new List<string>(newAvailableSpells);
                if (list.Exists(x => x.StartsWith("PUR_"))) return;
                bool strong = list.Contains("AUTO_BUILD") || list.Contains("MINIBASE");
                bool health = HasHealth();
                var ours = new List<string> { LuckUp };
                if (sm.HasSpell(Fortify)) ours.Add(Fortify);
                if (Cannon.Active) { ours.Add(DarkSpells.CannonSpell); ours.Add(Kaz); } // машины — только в режиме «Машины»
                if (health) { ours.Add(Survive); if (strong && sm.HasSpell(SurviveFull)) ours.Add(SurviveFull); }
                float share = Mathf.Clamp(LightShare.Value, 0f, 0.8f);
                if (share <= 0f) return;
                int add = Mathf.Max(ours.Count, Mathf.RoundToInt(list.Count * share / (1f - share)));
                for (int i = 0; i < add; i++) list.Add(ours[i % ours.Count]);
                newAvailableSpells = list.ToArray();
            }
            catch (Exception e) { _note = "available: " + e.Message; }
        }

        /// <summary>У своих светлых нет «пары» тёмных в таблице игры — подставляем родное светлое, чтобы тёмное всё равно выпало.</summary>
        private static void DarkPrefix(InstantSpellPicker __instance, ref string lightSpell)
        {
            try
            {
                if (lightSpell == null || !lightSpell.StartsWith("PUR_")) return;
                var arr = FAvail.GetValue(__instance) as string[];
                if (arr == null) return;
                var vanilla = new List<string>();
                foreach (var s in arr) if (!s.StartsWith("PUR_")) vanilla.Add(s);
                if (vanilla.Count > 0) lightSpell = vanilla[UnityEngine.Random.Range(0, vanilla.Count)];
            }
            catch { }
        }

        private static void DarkPostfix(InstantSpellPicker __instance)
        {
            try
            {
                if (!Enabled.Value || !NetSync.Allowed) return;
                var f = AccessTools.Field(typeof(InstantSpellPicker), "_darkSpells");
                var arr = f.GetValue(__instance) as string[];
                if (arr == null || arr.Length == 0) return;
                var sm = Singleton<SpellManager>.instance;
                if (sm == null) return;
                var list = new List<string>(arr);
                int baseCount = 0;
                foreach (var x in arr) if (!x.StartsWith("PUR_")) baseCount++;
                baseCount = Mathf.Max(1, baseCount);
                bool changed = false;
                if (!list.Contains(LuckDown) && sm.HasSpell(LuckDown)) changed |= AddShare(list, LuckDown, LuckDownShare.Value, baseCount);
                if (!list.Contains(Emp) && sm.HasSpell(Emp) && Cannon.Active && Cannon.AnyMachines) changed |= AddShare(list, Emp, EmpShare.Value, baseCount);
                if (changed) f.SetValue(__instance, list.ToArray());
            }
            catch { }
        }

        private static bool AddShare(List<string> list, string spell, float share, int baseCount)
        {
            float s = Mathf.Clamp(share, 0f, 0.8f);
            if (s <= 0f) return false;
            int add = Mathf.Max(1, Mathf.RoundToInt(baseCount * s / (1f - s)));
            for (int i = 0; i < add; i++) list.Add(spell);
            return true;
        }

        // ---------------- выбор ----------------

        private static AbstractGameController GameOfPicker(object picker)
        {
            foreach (var g in Plugin.SeenGames.Keys)
            {
                var lgpc = StateReader.F(g, "_localGamePlayController");
                if (lgpc != null && ReferenceEquals(StateReader.F(lgpc, "_spellPicker"), picker)) return g;
            }
            return null;
        }

        private static bool IsPur(AbstractGameController g)
        {
            string pur = Plugin.I != null ? Plugin.I.PurSlot : null;
            return pur != null && Bot.PurBot.FindGame(new List<AbstractGameController> { g }, pur) != null;
        }

        private static void StopPostfix(InstantSpellPicker __instance)
        {
            try
            {
                if (Enabled == null || !Enabled.Value || !NetSync.Allowed) return;
                var model = FSpell.GetValue(__instance) as DataModelString;
                if (model == null) return;
                string spell = model.value;
                if (string.IsNullOrEmpty(spell) || spell == "USED_SPELL") return;
                var g = GameOfPicker(__instance);
                if (g == null) return;
                string slot = Plugin.GameSlotId(g);
                if (LuckDownPending.Remove(slot))
                {
                    model.value = null;
                    var pv = FPreview.GetValue(__instance) as DataModelString;
                    if (pv != null) pv.value = null;
                    Toast.Show("Удача отвернулась: заклинание сгорело (" + g.id + ")", new Color(0.7f, 0.6f, 1f));
                    Events.Add("luck_down_hit", g.id, spell);
                    return;
                }
                if (!ChoiceOn.Value || IsPur(g)) return;
                float luck = Luck.Get(slot);
                int n = luck >= 1.4f ? 4 : luck <= 0.7f ? 2 : 3;
                var pool = new List<string>();
                var uniq = FUnique.GetValue(__instance) as List<string>;
                if (uniq != null) pool.AddRange(uniq);
                else { var arr = FAvail.GetValue(__instance) as string[]; if (arr != null) foreach (var x in arr) if (!pool.Contains(x)) pool.Add(x); }
                pool.Remove(spell);
                var opts = new List<string> { spell };
                while (opts.Count < n && pool.Count > 0)
                {
                    int i = UnityEngine.Random.Range(0, pool.Count);
                    opts.Add(pool[i]);
                    pool.RemoveAt(i);
                }
                if (opts.Count < 2) return;
                Choices[__instance] = new Choice { Game = g, Model = model, Options = opts, Index = 0, Until = Time.time + Mathf.Max(0.5f, ChoiceTime.Value) };
            }
            catch (Exception e) { _note = "choice: " + e.Message; }
        }

        /// <summary>Нажатие «светлое заклинание»: пока идёт выбор — листаем варианты, а не применяем.</summary>
        private static bool ActivatePrefix(SpellControl __instance)
        {
            try
            {
                var picker = StateReader.F(__instance, "_spellPicker") as AbstractSpellPicker;
                if (picker == null) return true;
                Choice c;
                if (!Choices.TryGetValue(picker, out c) || Time.time > c.Until)
                {
                    if (picker.isPicking && ChoiceOn.Value)
                    {
                        // заклинание ещё «крутится»: остановить; если начался выбор — этим нажатием не применяем
                        picker.ForceEnd();
                        if (Choices.TryGetValue(picker, out c) && Time.time <= c.Until) return false;
                    }
                    return true;
                }
                c.Index = (c.Index + 1) % c.Options.Count;
                c.Model.value = c.Options[c.Index];
                c.Until = Time.time + Mathf.Max(0.6f, ChoiceTime.Value * 0.8f);
                try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_ICON", 0.6f, 0f, 1.2f, false, true); } catch { }
                return false;
            }
            catch { return true; }
        }

        // ---------------- жизни, вампиризм ----------------

        internal static DataModelInt Health(AbstractGameController g)
        {
            try
            {
                var gm = StateReader.F(g, "_gameModel") as GameModel;
                return gm != null ? gm.GetDataModel<DataModelInt>("HEALTH") : null;
            }
            catch { return null; }
        }

        internal static void LuckDownFor(string slot)
        {
            LuckDownPending.Add(slot);
            Toast.Show("Удача− прилетела: следующее заклинание сгорит", new Color(0.7f, 0.6f, 1f));
        }

        internal static int StartHealthOf(AbstractGameController g)
        {
            int v;
            return StartHealth.TryGetValue(g, out v) ? v : 0;
        }

        private static void RefreshHearts(AbstractGameController g)
        {
            try
            {
                var w = StateReader.F(g, "_wizard") as AbstractWizard;
                if (w != null && w.wizardHUD != null && w.wizardHUD.healthView != null) w.wizardHUD.healthView.UpdateView();
            }
            catch { }
        }

        internal static void ApplySelf(PurSelfEffect.Kind kind, AbstractGameController target, AbstractGameController caster)
        {
            _cast++;
            if (kind == PurSelfEffect.Kind.LuckDown)
            {
                var targets = new List<AbstractGameController>();
                if (target != null && target != caster) targets.Add(target);
                else foreach (var g in Plugin.SeenGames.Keys) if (g != caster && !g.finished) targets.Add(g);
                foreach (var g in targets)
                {
                    if (!(g is LocalGameController)) { NetSync.SpellTo(g, "luckdown"); continue; }
                    if (NetSync.Dedupe(Plugin.GameSlotId(g), "luckdown")) LuckDownPending.Add(Plugin.GameSlotId(g));
                }
                Toast.Show("Удача− → " + string.Join(", ", targets.ConvertAll(x => x.id).ToArray()) + ": следующее заклинание сгорит", new Color(0.7f, 0.6f, 1f));
                return;
            }
            var me = caster ?? target;
            if (me == null) return;
            string slot = Plugin.GameSlotId(me);
            switch (kind)
            {
                case PurSelfEffect.Kind.Survive:
                {
                    var h = Health(me);
                    if (h == null) { Toast.Show("Здесь нет жизней", Color.white); return; }
                    bool hidden;
                    if (!PurBridge.Health.Add(h, 1, out hidden)) { Toast.Show("Не вышло добавить жизнь", Color.white); return; }
                    LastHealth[me] = h.value;
                    RefreshHearts(me);
                    Toast.Show(hidden ? "+1 жизнь сверх ячеек (" + me.id + ")" : "+1 жизнь в запасную ячейку (" + me.id + ")", new Color(1f, 0.5f, 0.55f));
                    break;
                }
                case PurSelfEffect.Kind.SurviveFull:
                {
                    var h = Health(me);
                    if (h == null) { Toast.Show("Здесь нет жизней", Color.white); return; }
                    int full;
                    if (!StartHealth.TryGetValue(me, out full)) full = h.value;
                    h.value = Mathf.Max(h.value, full);
                    RefreshHearts(me);
                    Toast.Show("Жизни восстановлены (" + me.id + ")", new Color(1f, 0.8f, 0.3f));
                    break;
                }
                case PurSelfEffect.Kind.LuckUp:
                {
                    float l = Mathf.Min(4f, Luck.Get(slot) * 1.5f);
                    Luck.Set(slot, l);
                    Toast.Show("Удача+ (" + me.id + "): ×" + l.ToString("0.##"), new Color(0.5f, 1f, 0.4f));
                    break;
                }
            }
            Events.Add("pur_spell", me.id, kind.ToString());
        }

        public static void Update()
        {
            if (Enabled == null) return;
            if (Plugin.SeenGames.Count == 0)
            {
                if (LuckDownPending.Count + LastHealth.Count + Choices.Count + HardOrbs.Count > 0)
                { LuckDownPending.Clear(); LastHealth.Clear(); StartHealth.Clear(); Choices.Clear(); HardOrbs.Clear(); HardReady.Clear(); }
                return;
            }
            if (Time.frameCount % 120 == 0) Register();
            // жизни: запомнить стартовые, поймать потерю для вампиризма
            foreach (var g in Plugin.SeenGames.Keys)
            {
                var h = Health(g);
                if (h == null) continue;
                int v = h.value;
                if (!StartHealth.ContainsKey(g)) { int st = PurBridge.Health.StartOf(h); StartHealth[g] = st > 0 ? st : v; }
                LastHealth[g] = h.value;
            }
            // шары полного лечения, которых уже нет
            if (HardOrbs.Count > 0)
            {
                var old = new List<FloatingSpellOrb>();
                foreach (var kv in HardOrbs) if (Time.time - kv.Value > 40f) old.Add(kv.Key);
                foreach (var o in old) { HardOrbs.Remove(o); HardReady.Remove(o); }
            }
            // протухшие выборы
            var dead = new List<object>();
            foreach (var kv in Choices) if (Time.time > kv.Value.Until + 0.5f) dead.Add(kv.Key);
            foreach (var k in dead) Choices.Remove(k);
        }

        // ---------------- рисование выбора ----------------

        public static void OnGUI()
        {
            if (Choices.Count == 0) return;
            foreach (var c in Choices.Values)
            {
                if (Time.time > c.Until) continue;
                Vector2 at;
                if (!ScreenPos(c.Game, out at)) at = new Vector2(Screen.width / 2f, 140f);
                float sz = Mathf.Clamp(Screen.height * 0.06f, 40f, 90f), gap = sz * 0.2f;
                float w = c.Options.Count * sz + (c.Options.Count - 1) * gap;
                float x0 = at.x - w / 2f, y0 = at.y - sz * 2.2f;
                var bg = new Rect(x0 - gap, y0 - gap, w + 2 * gap, sz + 2 * gap + 10f);
                GUI.color = new Color(0f, 0f, 0f, 0.55f);
                GUI.DrawTexture(bg, Texture2D.whiteTexture);
                for (int i = 0; i < c.Options.Count; i++)
                {
                    var r = new Rect(x0 + i * (sz + gap), y0, sz, sz);
                    if (i == c.Index)
                    {
                        GUI.color = new Color(1f, 0.85f, 0.2f, 1f);
                        GUI.DrawTexture(new Rect(r.x - 4, r.y - 4, r.width + 8, r.height + 8), Texture2D.whiteTexture);
                    }
                    GUI.color = Color.white;
                    var sp = IconOf(c.Options[i]);
                    if (sp != null)
                    {
                        var t = sp.texture;
                        var tr = sp.textureRect;
                        GUI.DrawTextureWithTexCoords(r, t, new Rect(tr.x / t.width, tr.y / t.height, tr.width / t.width, tr.height / t.height));
                    }
                    else GUI.Label(r, c.Options[i]);
                }
                float k = Mathf.Clamp01((c.Until - Time.time) / Mathf.Max(0.5f, ChoiceTime.Value));
                GUI.color = new Color(1f, 0.85f, 0.2f, 0.9f);
                GUI.DrawTexture(new Rect(x0, y0 + sz + 4f, w * k, 5f), Texture2D.whiteTexture);
                GUI.color = Color.white;
            }
        }

        private static bool ScreenPos(AbstractGameController g, out Vector2 p)
        {
            p = Vector2.zero;
            try
            {
                var w = StateReader.F(g, "_wizard") as WorldObject;
                if (w == null || !w.hasGameObject) return false;
                var go = w.gameObject;
                foreach (var cam in Camera.allCameras)
                {
                    if (!cam.enabled || (cam.cullingMask & (1 << go.layer)) == 0) continue;
                    var s = cam.WorldToScreenPoint(go.transform.position + Vector3.up * 2.6f);
                    if (s.z < 0f) continue;
                    p = new Vector2(s.x, Screen.height - s.y);
                    return true;
                }
            }
            catch { }
            return false;
        }

        private static Sprite IconOf(string spell)
        {
            Sprite s;
            if (IconCache.TryGetValue(spell, out s) && s != null) return s;
            try
            {
                var sm = Singleton<SpellManager>.instance;
                if (sm == null || !sm.HasSpell(spell)) return null;
                string icon = sm.GetSpell(spell).iconResource;
                s = DarkSpells.IconFor(icon);
                if (s == null)
                {
                    var go = ResourceManager.instance.InstantiateByName("WIZARD_" + icon, new Vector3(0f, -9999f, 0f), null);
                    if (go != null)
                    {
                        var r = go.GetComponentInChildren<SpriteRenderer>();
                        if (r != null) s = r.sprite;
                        UnityEngine.Object.Destroy(go);
                    }
                }
            }
            catch { }
            IconCache[spell] = s;
            return s;
        }

        public static void Write(Json j)
        {
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("cast", _cast).P("choices", Choices.Count).P("note", _note).EndObj();
        }
    }

    /// <summary>Эффекты своих заклинаний; цель/заклинателя вставляет игра.</summary>
    public class PurSelfEffect : AbstractEffect, IGameControllerInjectable, ICastingGameControllerInjectable
    {
        public enum Kind { Survive, SurviveFull, LuckUp, LuckDown }
        private readonly Kind _kind;
        private AbstractGameController _target, _caster;
        public PurSelfEffect(Kind kind) : base(false, null) { _kind = kind; }
        public void SetGameController(AbstractGameController g) { _target = g; }
        public void SetCastingGameController(AbstractGameController g) { _caster = g; }
        public override AbstractEffect Clone() { return new PurSelfEffect(_kind); }
        protected override void _Start()
        {
            try { PurSpells.ApplySelf(_kind, _target, _caster); }
            catch (Exception e) { Plugin.Log.LogWarning("[purspells] effect: " + e.Message); }
            _CompleteAndFinish();
        }
    }

    /// <summary>
    /// Полное лечение (0.20): тот же шар, что у EXTRA_LIFE, но поймать его труднее — он выше, мельче и быстрее
    /// (PurSpells.OrbFixedPostfix). Пойман падающим блоком — игра даёт +1, мы доводим жизни до стартовых.
    /// </summary>
    public class PurFullLifeEffect : SpawnExtraLifeEffect
    {
        private static readonly System.Reflection.FieldInfo FOrb = AccessTools.Field(typeof(SpawnExtraLifeEffect), "_extraLife");
        private static readonly System.Reflection.FieldInfo FGame = AccessTools.Field(typeof(SpawnExtraLifeEffect), "_gameController");

        public override AbstractEffect Clone() { return new PurFullLifeEffect(); }

        protected override void _Start()
        {
            base._Start();
            try
            {
                var orb = FOrb != null ? FOrb.GetValue(this) as FloatingSpellOrb : null;
                var g = FGame != null ? FGame.GetValue(this) as AbstractGameController : null;
                if (orb == null) return;
                PurSpells.HardOrbs[orb] = Time.time;
                Action<AbstractFlyingObject> caught = null;
                caught = o => { try { o.trigger -= caught; } catch { } PurSpells.FullLifeCaught(g); };
                orb.trigger += caught;
            }
            catch (Exception e) { Plugin.Log.LogWarning("[purspells] full life: " + e.Message); }
        }
    }
}
