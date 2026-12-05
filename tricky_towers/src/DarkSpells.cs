using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Два новых тёмных заклинания (с 0.15):
    ///  PUR_BARRELS      — следующие 5 блоков противника станут взрывоопасными бочками;
    ///  PUR_BARRELS_FAST — 10 бочек + ускоренное падение (модификатор заклинания FAST, на те же 10 блоков).
    ///
    /// Как встроено в игру: заклинание — набор эффектов (AbstractEffect), которые игра запускает у цели. Мы
    /// регистрируем свои заклинания в SpellManager по образцу FAST (его эффекты перед/после каста: полёт
    /// проклятия к цели и т.п.) и добавляем свой эффект PurBarrelEffect: игра сама вставляет в него цель
    /// (IGameControllerInjectable). Выпадают они из того же списка тёмных заклинаний, что и родные
    /// (InstantSpellPicker._darkSpells), с долей Share. Значок: игра грузит ресурс «префикс + имя значка»,
    /// мы подсовываем значок FAST и меняем картинку на свою.
    /// Только локальная игра: по сети у второго игрока бочек нет.
    /// </summary>
    internal static class DarkSpells
    {
        internal const string Normal = "PUR_BARRELS";
        internal const string Strong = "PUR_BARRELS_FAST";
        private const string IconNormal = "PUR_BARRELS_SPELL_ICON";
        private const string IconStrong = "PUR_BARRELS_FAST_SPELL_ICON";
        internal const string CannonSpell = "PUR_CANNON";
        private const string IconCannon = "PUR_CANNON_SPELL_ICON";

        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<float> Share;
        internal static ConfigEntry<float> StrongShare;
        internal static ConfigEntry<int> NormalCount;
        internal static ConfigEntry<int> StrongCount;

        private static string _note;
        private static int _cast;

        public static void Bind(ConfigFile cfg, Harmony h)
        {
            Enabled = cfg.Bind("DarkSpells", "Enabled", true, "Тёмные заклинания с бочками (только локальная игра).");
            Share = cfg.Bind("DarkSpells", "Share", 0.3f, "Какая доля выпадающих тёмных заклинаний — бочечные (0..0.9).");
            StrongShare = cfg.Bind("DarkSpells", "StrongShare", 0.35f, "Из бочечных — какая доля сильные (10 бочек + ускорение).");
            NormalCount = cfg.Bind("DarkSpells", "NormalCount", 5, "Сколько бочек у обычного.");
            StrongCount = cfg.Bind("DarkSpells", "StrongCount", 10, "Сколько бочек (и ускоренных блоков) у сильного.");

            RegisterIcon(IconNormal, "icon_barrels.png", "FAST_SPELL_ICON");
            RegisterIcon(IconStrong, "icon_barrels_fast.png", "FAST_SPELL_ICON");
            RegisterIcon(IconCannon, "icon_cannon.png", "UNDO_SPELL_ICON");
            Try(h, AccessTools.Method(typeof(InitSpellsCommand), "Execute"), null, "RegisterPostfix");
            Try(h, AccessTools.Method(typeof(InstantSpellPicker), "_UpdateDarkSpells"), null, "DarkPostfix");
            Try(h, AccessTools.Method(typeof(RubberBandingSpellPicker), "_UpdateDarkSpells"), null, "DarkPostfix");
            Try(h, AccessTools.Method(typeof(ResourceManager), "InstantiateByName", new[] { typeof(string), typeof(Vector3), typeof(GameObject) }), "InstPrefix", "InstPostfix");
            Try(h, AccessTools.Method(typeof(ResourceManager), "InstantiateByName", new[] { typeof(string), typeof(Vector3), typeof(GameObject), typeof(Quaternion) }), "InstPrefix", "InstPostfix");
            Try(h, AccessTools.Method(typeof(ResourceManager), "InstantiateByName", new[] { typeof(string) }), "InstPrefix", "InstPostfix");
            Try(h, AccessTools.Method(typeof(ResourceManager), "ResourceExists"), "ExistsPrefix", null);
        }

        private static void Try(Harmony h, System.Reflection.MethodInfo m, string pre, string post)
        {
            if (m == null) { Plugin.Log.LogWarning("[spells] method not found for " + (pre ?? post)); return; }
            try
            {
                h.Patch(m, pre != null ? new HarmonyMethod(typeof(DarkSpells), pre) : null, post != null ? new HarmonyMethod(typeof(DarkSpells), post) : null);
            }
            catch (Exception e) { Plugin.Log.LogWarning("[spells] patch " + m.Name + ": " + e.Message); }
        }

        // ---------------- регистрация ----------------

        private static void RegisterPostfix() { Register(); }

        /// <summary>Зарегистрировать (если ещё нет). Вызывается после инициализации заклинаний игры и на всякий случай из Update.</summary>
        public static void Register()
        {
            try
            {
                var sm = Singleton<SpellManager>.instance;
                if (sm == null) return;
                foreach (var suffix in new[] { "", "_SINGLE_PLAYER" })
                {
                    if (!sm.HasSpell("FAST" + suffix)) continue;
                    var fast = sm.GetSpell("FAST" + suffix);
                    if (!sm.HasSpell(Normal + suffix))
                        sm.RegisterSpell(new Spell(Normal + suffix, IconNormal, fast.preCastEffects,
                            new AbstractEffect[] { new GetCurrentBrickEffect(), new PurBarrelEffect(false) }, fast.postCastEffects, false));
                    if (!sm.HasSpell(Strong + suffix))
                        sm.RegisterSpell(new Spell(Strong + suffix, IconStrong, fast.preCastEffects,
                            new AbstractEffect[]
                            {
                                new GetCurrentBrickEffect(),
                                new AudioEffect("SFX_FAST_BRICKS", 1f, 0f, 1f, false, false, false, true),
                                new ApplyRepeatingModifierEffect(new FastBrickModifier(), Mathf.Max(1, StrongCount.Value), true, false, null),
                                new PurBarrelEffect(true)
                            }, fast.postCastEffects, false));
                }
            }
            catch (Exception e) { _note = "register: " + e.Message; Plugin.Log.LogWarning("[spells] " + _note); }
        }

        public static void Update()
        {
            if (Enabled == null) return;
            if (Plugin.SeenGames.Count > 0 && Time.frameCount % 120 == 0) Register();
        }

        // ---------------- выпадение ----------------

        private static void DarkPostfix(InstantSpellPicker __instance)
        {
            try
            {
                if (!Enabled.Value || !NetSync.Allowed) return;
                var f = AccessTools.Field(typeof(InstantSpellPicker), "_darkSpells");
                var arr = f.GetValue(__instance) as string[];
                if (arr == null || arr.Length == 0) return;
                var sm = Singleton<SpellManager>.instance;
                if (sm == null || !sm.HasSpell(Normal)) { Register(); if (sm == null || !sm.HasSpell(Normal)) return; }
                float share = Mathf.Clamp(Share.Value, 0f, 0.9f);
                if (share <= 0f) return;
                int add = Mathf.Max(1, Mathf.RoundToInt(arr.Length * share / (1f - share)));
                int strong = Mathf.RoundToInt(add * Mathf.Clamp01(StrongShare.Value));
                var list = new List<string>(arr);
                for (int i = 0; i < add; i++) list.Add(i < strong ? Strong : Normal);
                if (strong == 0 && StrongShare.Value > 0f && UnityEngine.Random.value < StrongShare.Value) list[list.Count - 1] = Strong;
                f.SetValue(__instance, list.ToArray());
            }
            catch (Exception e) { _note = "picker: " + e.Message; }
        }

        // ---------------- применение ----------------

        internal static void Apply(AbstractGameController target, AbstractGameController caster, bool strong)
        {
            int n = strong ? Mathf.Max(1, StrongCount.Value) : Mathf.Max(1, NormalCount.Value);
            var targets = new List<AbstractGameController>();
            if (target != null && target != caster) targets.Add(target);
            else
                foreach (var g in Plugin.SeenGames.Keys)
                    if (g != caster && !g.finished) targets.Add(g);
            foreach (var g in targets)
            {
                string what = (strong ? "barrels_fast:" : "barrels:") + n;
                if (!(g is LocalGameController)) { NetSync.SpellTo(g, what); continue; }
                if (!NetSync.Dedupe(Plugin.GameSlotId(g), what)) continue;
                Barrel.Force(Plugin.GameSlotId(g), n, false);
                Events.Add("dark_barrels", g.id, n + (strong ? " + ускорение" : "") + (caster != null ? " от " + caster.id : ""));
            }
            _cast++;
            Toast.Show((strong ? "Бочки ×" + n + " и ускорение" : "Бочки ×" + n) + " → " + string.Join(", ", targets.ConvertAll(g => g.id).ToArray()), new Color(1f, 0.45f, 0.3f));
            Plugin.Log.LogInfo("[spells] " + (strong ? Strong : Normal) + " → " + targets.Count + " target(s)");
        }

        // ---------------- значки (общие для всех наших заклинаний) ----------------

        private class IconDef { public string Res; public string Base; public Sprite Src; public readonly Dictionary<Sprite, Sprite> Sized = new Dictionary<Sprite, Sprite>(); }
        private static readonly Dictionary<string, IconDef> IconDefs = new Dictionary<string, IconDef>();
        private static readonly List<KeyValuePair<SpriteRenderer, IconDef>> Icons = new List<KeyValuePair<SpriteRenderer, IconDef>>();

        /// <summary>Свой значок: игра просит ресурс «префикс + iconName» — подставляем baseIcon (родной) и меняем картинку на res.</summary>
        internal static void RegisterIcon(string iconName, string res, string baseIcon)
        {
            if (!IconDefs.ContainsKey(iconName)) IconDefs[iconName] = new IconDef { Res = res, Base = baseIcon };
        }

        private static IconDef Match(string resourceName, out string fixedName)
        {
            fixedName = resourceName;
            if (resourceName == null || resourceName.IndexOf("PUR_", StringComparison.Ordinal) < 0) return null;
            IconDef best = null; string key = null;
            foreach (var kv in IconDefs)
                if (resourceName.IndexOf(kv.Key, StringComparison.Ordinal) >= 0 && (key == null || kv.Key.Length > key.Length)) { best = kv.Value; key = kv.Key; }
            if (best != null) fixedName = resourceName.Replace(key, best.Base);
            return best;
        }

        private static void InstPrefix(ref string resourceName, out object __state)
        {
            string f;
            var def = Match(resourceName, out f);
            __state = def;
            if (def != null) resourceName = f;
        }

        private static void InstPostfix(GameObject __result, object __state)
        {
            var def = __state as IconDef;
            if (def == null || __result == null) return;
            try
            {
                SpriteRenderer main = null;
                float best = -1f;
                foreach (var r in __result.GetComponentsInChildren<SpriteRenderer>(true))
                {
                    if (r.sprite == null) continue;
                    var sz = r.sprite.bounds.size;
                    if (sz.x * sz.y > best) { best = sz.x * sz.y; main = r; }
                }
                if (main == null) return;
                Icons.Add(new KeyValuePair<SpriteRenderer, IconDef>(main, def));
                SetIcon(main, def);
            }
            catch (Exception e) { _note = "icon: " + e.Message; }
        }

        private static void ExistsPrefix(ref string resourceName)
        {
            string f;
            if (Match(resourceName, out f) != null) resourceName = f;
        }

        public static void LateUpdate()
        {
            for (int i = Icons.Count - 1; i >= 0; i--)
            {
                var r = Icons[i].Key;
                if (r == null) { Icons.RemoveAt(i); continue; }
                SetIcon(r, Icons[i].Value);
            }
        }

        private static void SetIcon(SpriteRenderer r, IconDef def)
        {
            var cur = r.sprite;
            if (cur == null || def.Sized.ContainsValue(cur)) return;
            Sprite s;
            if (!def.Sized.TryGetValue(cur, out s))
            {
                var src = Load(def);
                if (src == null) return;
                float w = Mathf.Max(cur.bounds.size.x, cur.bounds.size.y);
                s = Sprite.Create(src.texture, new Rect(0, 0, src.texture.width, src.texture.height), new Vector2(0.5f, 0.5f), src.texture.width / Mathf.Max(0.01f, w));
                s.name = def.Res;
                def.Sized[cur] = s;
            }
            r.sprite = s;
        }

        /// <summary>Картинка значка для своего интерфейса (выбор заклинаний).</summary>
        internal static Sprite IconFor(string iconName)
        {
            IconDef d;
            return IconDefs.TryGetValue(iconName, out d) ? Load(d) : null;
        }

        private static Sprite Load(IconDef def)
        {
            if (def.Src != null) return def.Src;
            try
            {
                using (var st = typeof(DarkSpells).Assembly.GetManifestResourceStream(def.Res))
                {
                    if (st == null) return null;
                    var b = new byte[st.Length];
                    int n = 0;
                    while (n < b.Length) { int k = st.Read(b, n, b.Length - n); if (k <= 0) break; n += k; }
                    var tex = new Texture2D(2, 2, TextureFormat.ARGB32, true);
                    tex.LoadImage(b);
                    tex.filterMode = FilterMode.Trilinear;
                    def.Src = Sprite.Create(tex, new Rect(0, 0, tex.width, tex.height), new Vector2(0.5f, 0.5f), tex.width);
                    return def.Src;
                }
            }
            catch { return null; }
        }

        public static void Write(Json j)
        {
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("share", Share != null ? Share.Value : 0f).P("cast", _cast).P("note", _note).EndObj();
        }
    }

    /// <summary>Эффект заклинания: бочки цели. Цель и заклинатель вставляет игра.</summary>
    public class PurBarrelEffect : AbstractEffect, IGameControllerInjectable, ICastingGameControllerInjectable
    {
        private readonly bool _strong;
        private AbstractGameController _target, _caster;

        public PurBarrelEffect(bool strong) : base(false, null) { _strong = strong; }

        public void SetGameController(AbstractGameController g) { _target = g; }
        public void SetCastingGameController(AbstractGameController g) { _caster = g; }

        public override AbstractEffect Clone() { return new PurBarrelEffect(_strong); }

        protected override void _Start()
        {
            try { DarkSpells.Apply(_target, _caster, _strong); }
            catch (Exception e) { Plugin.Log.LogWarning("[spells] effect: " + e.Message); }
            _CompleteAndFinish();
        }
    }
}

namespace PurBridge
{
    /// <summary>Светлые «Пушка» и «КАЗ»: твой следующий блок — машина.</summary>
    public class PurCannonEffect : AbstractEffect, IGameControllerInjectable, ICastingGameControllerInjectable
    {
        private AbstractGameController _target, _caster;
        private readonly Cannon.Machine _m;
        public PurCannonEffect() : this(Cannon.Machine.Cannon) { }
        internal PurCannonEffect(Cannon.Machine m) : base(false, null) { _m = m; }
        public void SetGameController(AbstractGameController g) { _target = g; }
        public void SetCastingGameController(AbstractGameController g) { _caster = g; }
        public override AbstractEffect Clone() { return new PurCannonEffect(_m); }

        protected override void _Start()
        {
            try
            {
                var me = _caster ?? _target;
                if (me != null)
                {
                    Cannon.Give(Plugin.GameSlotId(me), 1, _m);
                    Events.Add("cannon_spell", me.id, _m.ToString());
                    Toast.Show("Следующий блок — " + Cannon.Title(_m, false) + " (" + me.id + ")", new UnityEngine.Color(1f, 0.8f, 0.3f));
                }
            }
            catch (System.Exception e) { Plugin.Log.LogWarning("[spells] cannon: " + e.Message); }
            _CompleteAndFinish();
        }
    }
}

namespace PurBridge
{
    /// <summary>Тёмное «Помехи»: у цели (или у всех соперников) пушки и КАЗ не работают EmpSeconds секунд.</summary>
    public class PurEmpEffect : AbstractEffect, IGameControllerInjectable, ICastingGameControllerInjectable
    {
        private AbstractGameController _target, _caster;
        public PurEmpEffect() : base(false, null) { }
        public void SetGameController(AbstractGameController g) { _target = g; }
        public void SetCastingGameController(AbstractGameController g) { _caster = g; }
        public override AbstractEffect Clone() { return new PurEmpEffect(); }

        protected override void _Start()
        {
            try
            {
                var targets = new System.Collections.Generic.List<AbstractGameController>();
                if (_target != null && _target != _caster) targets.Add(_target);
                else foreach (var g in Plugin.SeenGames.Keys) if (g != _caster && !g.finished) targets.Add(g);
                int sec = UnityEngine.Mathf.RoundToInt(Cannon.EmpSeconds.Value);
                foreach (var g in targets)
                {
                    if (!(g is LocalGameController)) { NetSync.SpellTo(g, "emp:" + sec); continue; }
                    string slot = Plugin.GameSlotId(g);
                    if (NetSync.Dedupe(slot, "emp")) Cannon.Jam(slot, sec);
                    Events.Add("emp", g.id, sec + "s");
                }
                Toast.Show("Помехи → " + string.Join(", ", targets.ConvertAll(x => x.id).ToArray()) + ": пушки и КАЗ молчат " + sec + " с", new UnityEngine.Color(0.6f, 0.75f, 1f));
            }
            catch (System.Exception e) { Plugin.Log.LogWarning("[spells] emp: " + e.Message); }
            _CompleteAndFinish();
        }
    }
}
