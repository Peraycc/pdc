using System;
using System.Collections.Generic;
using System.IO;
using BepInEx.Configuration;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Взрывоопасная бочка (с 0.13): иногда вместо очередного блока выпадает красная бочка 1×2.
    /// Взрывается от удара: когда она сама врезается во что-то на скорости (быстрое падение, падение с башни)
    /// или когда в неё врезается другой блок. Взрыв — графика и звук взрыва из конца игры, тряска камеры,
    /// толчок всем блокам рядом; бочки в радиусе детонируют цепочкой. Сама бочка исчезает, жизнь за неё не снимается.
    ///
    /// Устройство: бочка — обычный блок BRICK_O, у которого коллайдер сужен до 1×2 (левая половина квадрата,
    /// так края остаются на сетке при любом повороте), картинка O спрятана и поверх нарисован наш спрайт
    /// (barrel.png, вшит в DLL). Очередь «следующий блок» не сбивается: бочка вставляется перед ним.
    /// Только в локальной игре (по сети у второго игрока бочки бы не было).
    /// </summary>
    internal static class Barrel
    {
        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<float> Chance;
        internal static ConfigEntry<float> ImpactSpeed;
        internal static ConfigEntry<float> Radius;
        internal static ConfigEntry<float> Power;
        internal static ConfigEntry<string> Key;
        internal static ConfigEntry<float> WaterMult;

        internal class Info
        {
            public Brick Brick;
            public bool Converted;
            public GameObject Art;
            public float ArmedAt;      // до этого момента не взрывается (только появилась)
            public float BoomAt = -1f; // запланированный взрыв
            public string Why;
            public object Lgpc;
            public bool Inert;
            public Vector2 PrevVel;    // скорость физики в прошлом кадре (до удара о неподвижное)
            public float Mult = 1f;    // множитель взрыва (в воду — ×10)
            public bool Remote;        // бочка друга по сети: только картинка, взрывает её хозяин         // окаменела: больше не взрывается, выглядит как каменный блок 1×2
            public bool Iced;
            public bool NetInert, NetIced;  // бочка друга: окаменела/во льду у хозяина (NetSync kind 10) — у нас модификаторов нет
            public readonly HashSet<int> Original = new HashSet<int>();   // рендеры блока O на момент превращения — прятать
            public GameObject Go;                                          // объект блока, который превращали
            public readonly HashSet<int> Boxes = new HashSet<int>();      // уже суженные коллайдеры
            public readonly HashSet<int> Squeezed = new HashSet<int>();   // добавленные потом детали, уже сжатые до 1 клетки
        }

        /// <summary>Падающий блок каждого игрока: его ведёт игра, поэтому скорость удара берём у игры (BrickControl).</summary>
        private class Mon
        {
            public Brick Cur;
            public bool Landed;
            public readonly List<KeyValuePair<float, float>> Samples = new List<KeyValuePair<float, float>>();
        }
        private static readonly Dictionary<object, Mon> Mons = new Dictionary<object, Mon>();

        private static readonly List<Info> All = new List<Info>();
        private static readonly Dictionary<string, int> Forced = new Dictionary<string, int>(); // id игрока → сколько следующих блоков будут бочками
        private static int _forceAny;
        private static readonly System.Random Rng = new System.Random();
        private static Sprite _sprite;
        private static Material _mat;
        private static PropertyInfo_ _nextBrick;
        private static KeyCode _key = KeyCode.None;
        private static string _keyText;
        private static int _spawned, _booms;
        private static float _lastImpact;
        private static string _lastNote;

        private class PropertyInfo_ { public System.Reflection.PropertyInfo P; }

        public static void Bind(ConfigFile cfg, Harmony h)
        {
            Enabled = cfg.Bind("Barrel", "Enabled", true, "Взрывоопасные бочки 1×2 среди блоков (только локальная игра).");
            Chance = cfg.Bind("Barrel", "Chance", 0.06f, "Вероятность, что очередной блок окажется бочкой (0.06 = примерно каждый 16-й).");
            ImpactSpeed = cfg.Bind("Barrel", "ImpactSpeed", 6f,
                "С какой скорости удара бочка взрывается. Обычное падение ≈2.3 — не взрывается; быстрое падение (вниз) — да.");
            Radius = cfg.Bind("Barrel", "Radius", 4f, "Радиус взрыва (клеток).");
            Power = cfg.Bind("Barrel", "Power", 24f, "Сила взрыва: прибавка скорости блоку у самой бочки, к краю радиуса спадает до нуля.");
            if (Mathf.Approximately(Radius.Value, 3.2f)) Radius.Value = 4f;   // 0.13.0–0.13.1: слабо
            if (Mathf.Approximately(Power.Value, 11f)) Power.Value = 24f;
            Key = cfg.Bind("Barrel", "Key", "F11", "Клавиша: следующим блоком у всех будет бочка. Off — без клавиши. (F9 занята дампом состояния.)");
            if (Key.Value == "F9") Key.Value = "F11";
            WaterMult = cfg.Bind("Barrel", "WaterMult", 10f, "Бочка, сброшенная в воду, взрывается во столько раз сильнее (и дальше достаёт)."); // 0.13.0 ставила F9, а она занята дампом

            var t = AccessTools.Method(typeof(LocalGamePlayController), "_SpawnBrick");
            if (t == null) { Plugin.Log.LogWarning("[barrel] _SpawnBrick not found — barrels off"); return; }
            var p = AccessTools.Property(typeof(LocalGamePlayController), "_nextBrick");
            if (p != null) _nextBrick = new PropertyInfo_ { P = p };
            try
            {
                h.Patch(t, prefix: new HarmonyMethod(typeof(Barrel), "SpawnPrefix"), postfix: new HarmonyMethod(typeof(Barrel), "SpawnPostfix"));
            }
            catch (Exception e) { Plugin.Log.LogWarning("[barrel] hook failed: " + e.Message); }
            var nh = AccessTools.Method(typeof(BrickControl), "NudgeHorizontal");
            if (nh != null)
                try { h.Patch(nh, postfix: new HarmonyMethod(typeof(Barrel), "NudgePostfix")); }
                catch (Exception e) { Plugin.Log.LogWarning("[barrel] nudge hook failed: " + e.Message); }
            // в конце игры блоки «взрываются» (BrickDisappearEffect → HideGraphic): бочку тоже спрятать
            var hg = AccessTools.Method(typeof(Brick), "HideGraphic");
            if (hg != null)
                try { h.Patch(hg, postfix: new HarmonyMethod(typeof(Barrel), "HidePostfix")); }
                catch (Exception e) { Plugin.Log.LogWarning("[barrel] HideGraphic hook failed: " + e.Message); }
        }

        // ---------------- сдвиг (U/I): удар сбоку ----------------

        private class Nudge { public Brick Brick; public float At; public HashSet<int> Before; }
        private static readonly List<Nudge> Nudges = new List<Nudge>();

        private static void NudgePostfix(BrickControl __instance)
        {
            try
            {
                if (All.Count == 0) return;
                var b = StateReader.F(__instance, "_brick") as Brick;
                if (b == null || !b.hasGameObject || b.gameObject == null) return;
                Nudges.RemoveAll(n => ReferenceEquals(n.Brick, b));
                // что касалось ещё до сдвига — не удар (сдвиг мог быть и в другую сторону)
                Nudges.Add(new Nudge { Brick = b, At = Time.time, Before = TouchIds(b.gameObject) });
            }
            catch (Exception e) { Note("nudge: " + e.Message); }
        }

        private static HashSet<int> TouchIds(GameObject go)
        {
            var res = new HashSet<int>();
            Bounds bb;
            if (!BoundsOf(go, out bb)) return res;
            var hits = Physics2D.OverlapBoxAll(bb.center, (Vector2)bb.size + new Vector2(0.3f, 0.1f), 0f, 1 << go.layer);
            foreach (var h in hits)
            {
                if (h == null || h.isTrigger || h.transform.IsChildOf(go.transform)) continue;
                var rb = h.attachedRigidbody;
                res.Add(rb != null ? rb.gameObject.GetInstanceID() : h.gameObject.GetInstanceID());
            }
            return res;
        }

        private static void WatchNudges(float now)
        {
            for (int i = Nudges.Count - 1; i >= 0; i--)
            {
                var n = Nudges[i];
                if (now - n.At > 0.35f || n.Brick == null || !n.Brick.hasGameObject || n.Brick.gameObject == null) { Nudges.RemoveAt(i); continue; }
                var go = n.Brick.gameObject;
                var self = Find(n.Brick);
                foreach (var id in TouchIds(go))
                {
                    if (n.Before.Contains(id)) continue;
                    n.Before.Add(id);
                    if (self != null && !self.Inert) { Arm(self, "сдвинули в блок"); continue; }
                    foreach (var it in All)
                        if (it.Converted && !it.Inert && it.Brick.hasGameObject && it.Brick.gameObject != null && it.Brick.gameObject.GetInstanceID() == id)
                            Arm(it, "удар сбоку (сдвиг)");
                }
            }
        }

        private static void HidePostfix(Brick __instance)
        {
            Cannon.OnHide(__instance);
            for (int i = All.Count - 1; i >= 0; i--)
                if (ReferenceEquals(All[i].Brick, __instance))
                {
                    try { if (All[i].Art != null) UnityEngine.Object.Destroy(All[i].Art); } catch { }
                    All.RemoveAt(i);
                }
        }

        public static bool Is(Brick b)
        {
            if (b == null) return false;
            for (int i = 0; i < All.Count; i++) if (ReferenceEquals(All[i].Brick, b)) return true;
            return false;
        }

        public static int Count { get { return All.Count; } }

        /// <summary>Бочка друга (по сети): перерисовать и сузить, но не взрывать — это делает её хозяин.</summary>
        /// <summary>Бочка прилетела к моему игроку по сети (портал): теперь это моя бочка.</summary>
        public static void RegisterArrived(Brick b, object lgpc, bool inert)
        {
            if (b == null || Is(b)) return;
            var info = new Info { Brick = b, ArmedAt = Time.time + 0.6f, Lgpc = lgpc };
            All.Add(info);
            try { if (b.hasGameObject && b.gameObject != null) Convert(info); } catch (Exception e) { Note("arrived: " + e.Message); }
            if (inert) { info.NetInert = true; }
            b.collisionEnter += OnCollision;
            NetSync.MarkBrick(b, "barrel");
        }

        internal static string SpecialOf(Brick br, out bool inert)
        {
            inert = false;
            foreach (var it in All) if (ReferenceEquals(it.Brick, br) && it.Converted) { inert = it.Inert; return "barrel"; }
            return null;
        }

        /// <summary>Состояние моих бочек для друга (kind 10): S — окаменела, I — лёд.</summary>
        internal static void CollectStatus(List<KeyValuePair<Brick, string>> res)
        {
            foreach (var it in All)
            {
                if (it.Remote || !it.Converted) continue;
                string f = (it.Inert ? "S" : "") + (it.Iced ? "I" : "");
                res.Add(new KeyValuePair<Brick, string>(it.Brick, f));
            }
        }

        /// <summary>Состояние бочки друга (kind 10).</summary>
        internal static bool ApplyStatus(Brick b, string flags)
        {
            foreach (var it in All)
            {
                if (!ReferenceEquals(it.Brick, b) || !it.Remote) continue;
                it.NetInert = flags.IndexOf('S') >= 0;
                it.NetIced = flags.IndexOf('I') >= 0;
                return true;
            }
            return false;
        }

        public static void RegisterRemote(Brick b)
        {
            if (b == null || Is(b)) return;
            var it = new Info { Brick = b, ArmedAt = float.MaxValue, Remote = true };
            All.Add(it);
            try { if (b.hasGameObject && b.gameObject != null) Convert(it); } catch (Exception e) { Note("remote: " + e.Message); }
        }

        /// <summary>Сколько бочек сейчас могут взорваться.</summary>
        public static int Live { get { int n = 0; foreach (var x in All) if (x.Converted && !x.Inert && !x.Remote) n++; return n; } }

        /// <summary>Следующий блок игрока slot (или всех, slot = null) — бочка.</summary>
        public static void Force(string slot, int count = 1, bool toast = true)
        {
            if (slot == null)
            {
                // всем: каждому локальному игроку по count
                bool any = false;
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    if (g is LocalGameController) { Add(Plugin.GameSlotId(g), count); any = true; }
                    else if (!g.finished) NetSync.SpellTo(g, "barrels:" + count); // друг по сети — у себя
                }
                if (!any) _forceAny += count;
            }
            else Add(slot, count);
            if (toast) Toast.Show((count == 1 ? "Следующий блок — бочка" : "Следующие " + count + " блоков — бочки") + (slot != null ? " (" + slot + ")" : ""), new Color(1f, 0.45f, 0.3f));
        }

        private static void Add(string slot, int n)
        {
            int c;
            Forced.TryGetValue(slot, out c);
            Forced[slot] = c + n;
        }

        public static int Queued(string slot)
        {
            int c;
            return slot != null && Forced.TryGetValue(slot, out c) ? c : 0;
        }

        // ---------------- появление ----------------

        // Бочка/пушка видна заранее, в окне «следующий блок»: «следующий» сразу заменяется на BRICK_O
        // (и на картинке рисуется бочка/пушка), а вытесненный настоящий блок ждёт в очереди Held —
        // порядок блоков не сбивается (в головоломке это важно).
        internal enum Kind { None, Barrel, Cannon, HeCannon, Kaz }

        internal static Kind KindOf(Cannon.Machine m) { return m == Cannon.Machine.He ? Kind.HeCannon : m == Cannon.Machine.Kaz ? Kind.Kaz : Kind.Cannon; }
        internal static Cannon.Machine MachineOf(Kind k) { return k == Kind.HeCannon ? Cannon.Machine.He : k == Kind.Kaz ? Cannon.Machine.Kaz : Cannon.Machine.Cannon; }

        private class Slot
        {
            public object Lgpc;
            public GameData Data;           // gameData игрока; окно предпросмотра смотрит на модель NEXT_BRICK, её синхронизирует NextBrickController
            public Kind Pending;            // показанный «следующий» — наш BRICK_O
            public readonly Queue<string> Held = new Queue<string>();
        }
        private static readonly Dictionary<string, Slot> Slots = new Dictionary<string, Slot>();

        private class SpawnState { public string Id; public Kind Kind; public object Before; }

        private static Slot SlotFor(LocalGamePlayController lgpc, string id)
        {
            Slot s;
            if (!Slots.TryGetValue(id, out s) || !ReferenceEquals(s.Lgpc, lgpc))
            {
                s = new Slot { Lgpc = lgpc };
                Slots[id] = s;
            }
            if (s.Data == null) try { s.Data = StateReader.F(lgpc, "_gameData") as GameData; } catch { }
            return s;
        }

        /// <summary>Что показано следующим у модели «следующий блок» (для окна предпросмотра).</summary>
        internal static Kind PendingFor(object model)
        {
            if (model == null) return Kind.None;
            foreach (var s in Slots.Values) if (s.Data != null && ReferenceEquals(s.Data.nextBrick, model)) return s.Pending;
            return Kind.None;
        }

        /// <summary>Что показано следующим у игрока с этими gameData.</summary>
        internal static Kind PendingForData(object gameData)
        {
            if (gameData == null) return Kind.None;
            foreach (var s in Slots.Values) if (ReferenceEquals(s.Data, gameData)) return s.Pending;
            return Kind.None;
        }

        /// <summary>Что показано следующим у игрока (для бота).</summary>
        internal static Kind PendingForSlot(string id)
        {
            Slot s;
            return id != null && Slots.TryGetValue(id, out s) ? s.Pending : Kind.None;
        }

        private static bool SpawningAllowed(LocalGamePlayController lgpc)
        {
            object v = StateReader.F(lgpc, "_brickSpawningAllowed");
            return v is bool && (bool)v;
        }

        /// <summary>Решить, будет ли показанный «следующий» бочкой/пушкой; если да — подменить его на BRICK_O.</summary>
        private static void Decide(LocalGamePlayController lgpc, string id, bool roll)
        {
            if (_nextBrick == null || id == null || !NetSync.Allowed) return;
            var s = SlotFor(lgpc, id);
            if (s.Pending != Kind.None) return;
            string next = _nextBrick.P.GetValue(lgpc, null) as string;
            if (string.IsNullOrEmpty(next)) return;
            bool puzzle = Bot.PurBot.KindOf(Plugin.CurrentMode) == Bot.GameKind.Puzzle;
            Kind k = Kind.None;
            Cannon.Machine mach;
            if (Cannon.Take(id, out mach)) k = KindOf(mach);
            else if (Queued(id) > 0) { Forced[id] = Forced[id] - 1; if (Forced[id] <= 0) Forced.Remove(id); k = Kind.Barrel; }
            else if (_forceAny > 0) { _forceAny--; k = Kind.Barrel; }
            else if (roll && !puzzle && Enabled.Value && Rng.NextDouble() < Chance.Value) k = Kind.Barrel;
            if (k == Kind.None) return;
            s.Held.Enqueue(next);
            s.Pending = k;
            _nextBrick.P.SetValue(lgpc, "BRICK_O", null);
        }

        private static void SpawnPrefix(LocalGamePlayController __instance, string brickName, out SpawnState __state)
        {
            __state = null;
            try
            {
                if (Enabled == null || !string.IsNullOrEmpty(brickName)) return;
                if (!SpawningAllowed(__instance)) return;
                string id = StateReader.F(__instance, "_gameControllerId") as string;
                if (id == null) return;
                var s = SlotFor(__instance, id);
                Kind k = s.Pending;
                s.Pending = Kind.None;
                if (k != Kind.None && _nextBrick != null && (_nextBrick.P.GetValue(__instance, null) as string) != "BRICK_O")
                    k = Kind.None; // «следующий» кто-то поменял (заклинание игры) — бочки нет
                __state = new SpawnState { Id = id, Kind = k, Before = StateReader.F(__instance, "_currentBrick") };
            }
            catch (Exception e) { Note("spawn: " + e.Message); }
        }

        private static void SpawnPostfix(LocalGamePlayController __instance, SpawnState __state)
        {
            if (__state == null) return;
            try
            {
                var s = SlotFor(__instance, __state.Id);
                // вытесненный настоящий блок возвращается в «следующий», только что выбранный игрой — ждёт за ним
                if (_nextBrick != null && s.Held.Count > 0)
                {
                    string picked = _nextBrick.P.GetValue(__instance, null) as string;
                    if (!string.IsNullOrEmpty(picked)) { s.Held.Enqueue(picked); _nextBrick.P.SetValue(__instance, s.Held.Dequeue(), null); }
                }
                Cannon.MaybeGiveAll();          // только в режиме «Машины»
                Cannon.OnSpawn(__state.Id);     // режим «Машины»: каждый N-й блок — машина
                if (__state.Kind != Kind.None) RegisterSpawned(__instance, __state);
                Decide(__instance, __state.Id, true);
            }
            catch (Exception e) { Note("spawn post: " + e.Message); }
        }

        private static void RegisterSpawned(LocalGamePlayController lgpc, SpawnState st)
        {
            // блок обычно инициализируется сразу, и игра уже переложила его из _requestedBrick в _currentBrick
            var b = StateReader.F(lgpc, "_requestedBrick") as Brick;
            if (b == null)
            {
                var cur = StateReader.F(lgpc, "_currentBrick") as Brick;
                if (cur != null && !ReferenceEquals(cur, st.Before)) b = cur;
            }
            if (b == null) { Note("бочка: не нашёл созданный блок"); return; }
            if (st.Kind != Kind.Barrel) { var m = MachineOf(st.Kind); Cannon.Register(b, lgpc, m); NetSync.MarkBrick(b, Cannon.NetName(m)); return; }
            var info = new Info { Brick = b, ArmedAt = Time.time + 0.4f, Lgpc = lgpc };
            All.Add(info);
            // блок уже создан: превратить сразу, чтобы прицел (BrickGuide) взял узкую форму
            try { if (b.hasGameObject && b.gameObject != null) Convert(info); } catch (Exception e) { Note("convert: " + e.Message); }
            _spawned++;
            b.collisionEnter += OnCollision;
            NetSync.MarkBrick(b, "barrel");
            Events.Add("barrel", st.Id, "spawn");
        }

        /// <summary>Каждый кадр: выданные бочки/пушки сразу видны в окне «следующий блок».</summary>
        private static void DecideQueued()
        {
            foreach (var kv in Slots)
            {
                var s = kv.Value;
                if (s.Pending != Kind.None) continue;
                var lgpc = s.Lgpc as LocalGamePlayController;
                if (lgpc == null) continue;
                if (Cannon.Queued(kv.Key) <= 0 && Queued(kv.Key) <= 0 && _forceAny <= 0) continue;
                if (!SpawningAllowed(lgpc)) continue;
                Decide(lgpc, kv.Key, false);
                break; // _forceAny — одному за кадр
            }
        }

        // ---------------- каждый кадр ----------------

        public static void Update()
        {
            if (Enabled == null) return;
            if (Key.Value != _keyText)
            {
                _keyText = Key.Value;
                _key = KeyCode.None;
                if (!string.IsNullOrEmpty(_keyText) && !_keyText.Equals("Off", StringComparison.OrdinalIgnoreCase))
                    try { _key = (KeyCode)Enum.Parse(typeof(KeyCode), _keyText.Trim(), true); } catch { _key = KeyCode.None; }
            }
            if (_key != KeyCode.None && Input.GetKeyDown(_key)) Force(null);
            if (Plugin.SeenGames.Count == 0) { if (Forced.Count > 0) Forced.Clear(); _forceAny = 0; Slots.Clear(); if (All.Count > 0) { All.Clear(); return; } }
            try { DecideQueued(); } catch (Exception e) { Note("queue: " + e.Message); }

            float now = Time.time;
            try { WatchLandings(now); } catch (Exception e) { Note("landing: " + e.Message); }
            try { WatchNudges(now); } catch (Exception e) { Note("nudge watch: " + e.Message); }
            for (int i = All.Count - 1; i >= 0; i--)
            {
                var it = All[i];
                var b = it.Brick;
                bool alive = false;
                try { alive = b != null && !b.dead && b.hasGameObject && b.gameObject != null; } catch { }
                if (!alive)
                {
                    // ещё не создан — ждём; умер (упал, конец игры) — забываем
                    bool pending = false;
                    try { pending = b != null && !b.dead && !b.hasGameObject; } catch { }
                    if (!pending || now - it.ArmedAt > 10f) All.RemoveAt(i);
                    continue;
                }
                // онлайн: игра после появления подменяет объект блока (NetworkBrick) или сносит его детей —
                // тогда превратить заново (0.19.4; так же, как у машин в Cannon.Ensure)
                if (it.Converted && (b.gameObject != it.Go || (it.Art == null && !it.Inert)))
                {
                    if (b.gameObject != it.Go) { it.Boxes.Clear(); it.Squeezed.Clear(); }
                    try { if (it.Art != null) UnityEngine.Object.Destroy(it.Art); } catch { }
                    it.Art = null;
                    it.Original.Clear();
                    it.Converted = false;
                    Plugin.Log.LogInfo("[barrel] картинка/объект пропали — превращаю заново");
                }
                if (!it.Converted) Convert(it);
                CheckModifiers(it);
                try
                {
                    var rb0 = b.gameObject.GetComponent<Rigidbody2D>();
                    if (rb0 != null && !rb0.isKinematic) it.PrevVel = rb0.velocity;
                }
                catch { }
                if (it.BoomAt < 0f && !it.Inert && it.Converted && !it.Remote) CheckWater(it, now);
                if (it.BoomAt >= 0f && now >= it.BoomAt) { All.RemoveAt(i); Explode(it); }
            }
        }

        public static void LateUpdate()
        {
            for (int i = 0; i < All.Count; i++)
            {
                var it = All[i];
                if (!it.Converted) continue;
                try { if (it.Brick.hasGameObject) HideOriginal(it); } catch { }
            }
        }

        /// <summary>
        /// Удар падающего блока. Пока блок «текущий» (его ведёт игра), запоминаем скорость падения из BrickControl;
        /// в момент приземления (блок стал физическим) это и есть скорость удара. Взрывается бочка, если она сама
        /// приземлилась так быстро, или если так быстро приземлился блок, коснувшийся бочки.
        /// Собственные оценки по смещению не годятся: игра подталкивает блоки (отскок вбок, подъём), это давало ложные взрывы.
        /// </summary>
        private static void WatchLandings(float now)
        {
            if (All.Count == 0) { Mons.Clear(); return; }
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (!(g is LocalGameController)) continue;
                var lgpc = StateReader.F(g, "_localGamePlayController");
                if (lgpc == null) continue;
                var control = StateReader.F(lgpc, "_brickControl") as BrickControl;
                var cur = StateReader.F(lgpc, "_currentBrick") as Brick;
                Mon m;
                if (!Mons.TryGetValue(lgpc, out m)) { m = new Mon(); Mons[lgpc] = m; }
                if (!ReferenceEquals(m.Cur, cur))
                {
                    // сменился, а приземление не заметили — проверить прежний
                    if (m.Cur != null && !m.Landed && SafePhysical(m.Cur)) Landed(m.Cur, Peak(m));
                    m.Cur = cur;
                    m.Landed = false;
                    m.Samples.Clear();
                }
                if (cur == null || m.Landed) continue;
                if (!SafePhysical(cur))
                {
                    float sp = 0f;
                    try { if (control != null) sp = control.currentBrickDropSpeed; } catch { }
                    m.Samples.Add(new KeyValuePair<float, float>(now, sp));
                    while (m.Samples.Count > 0 && now - m.Samples[0].Key > 0.25f) m.Samples.RemoveAt(0);
                }
                else
                {
                    m.Landed = true;
                    Landed(cur, Peak(m));
                }
            }
        }

        private static bool SafePhysical(Brick b)
        {
            try { return b != null && !b.dead && b.hasGameObject && b.physical; } catch { return false; }
        }

        private static float Peak(Mon m)
        {
            if (m.Samples.Count == 0) return 0f;
            float last = m.Samples[m.Samples.Count - 1].Key, p = 0f;
            foreach (var kv in m.Samples) if (last - kv.Key <= 0.12f) p = Mathf.Max(p, kv.Value);
            return p;
        }

        private static void Landed(Brick b, float speed)
        {
            var self = Find(b);
            if (self != null)
            {
                if (self.Inert || self.BoomAt >= 0f) return;
                _lastImpact = speed;
                if (speed >= ImpactSpeed.Value) Arm(self, "приземлилась на " + speed.ToString("0.0"));
                return;
            }
            // обычный блок: задел ли бочку
            if (!b.hasGameObject || b.gameObject == null) return;
            Bounds bb;
            if (!BoundsOf(b.gameObject, out bb)) return;
            bb.Expand(0.3f);
            foreach (var it in All)
            {
                if (!it.Converted || it.Inert || it.BoomAt >= 0f || !it.Brick.hasGameObject || it.Brick.gameObject == null) continue;
                if (it.Brick.gameObject.layer != b.gameObject.layer) continue;
                Bounds ib;
                if (!BoundsOf(it.Brick.gameObject, out ib) || !ib.Intersects(bb)) continue;
                _lastImpact = speed;
                if (speed >= ImpactSpeed.Value) Arm(it, "по ней ударил блок на " + speed.ToString("0.0"));
            }
        }

        private static bool BoundsOf(GameObject go, out Bounds b)
        {
            b = new Bounds();
            bool any = false;
            foreach (var c in go.GetComponentsInChildren<Collider2D>())
            {
                if (c == null || c.isTrigger || !c.enabled) continue;
                if (!any) { b = c.bounds; any = true; } else b.Encapsulate(c.bounds);
            }
            return any;
        }

        private static Info Find(Brick b)
        {
            foreach (var x in All) if (ReferenceEquals(x.Brick, b)) return x;
            return null;
        }

        private static void Arm(Info it, string why)
        {
            if (it.BoomAt >= 0f) return;
            it.BoomAt = Time.time + 0.03f;
            it.Why = why;
        }

        // ---------------- заклинания ----------------

        /// <summary>Окаменение — бочка становится каменным блоком 1×2 и больше не взрывается; лёд — бочка голубеет.</summary>
        private static void CheckModifiers(Info it)
        {
            if (!it.Converted) return;
            var b = it.Brick;
            bool petrified = false, iced = false;
            try { petrified = b.HasModifier<PetrifyBrickModifier>(); iced = b.HasModifier<IceBrickModifier>(); } catch { }
            petrified |= it.NetInert;
            iced |= it.NetIced;
            if (petrified && !it.Inert)
            {
                it.Inert = true;
                it.BoomAt = -1f;
                if (it.Art != null) UnityEngine.Object.Destroy(it.Art);
                it.Art = null;
                Events.Add("barrel", OwnerId(b), "окаменела");
            }
            if (iced != it.Iced)
            {
                it.Iced = iced;
                var sr = it.Art != null ? it.Art.GetComponent<SpriteRenderer>() : null;
                if (sr != null) sr.color = iced ? new Color(0.62f, 0.86f, 1f, 1f) : Color.white;
            }
        }

        /// <summary>Бочка ушла в воду (низ экрана хозяина) — большой взрыв, жизнь за неё не снимается.</summary>
        private static void CheckWater(Info it, float now)
        {
            var go = it.Brick.gameObject;
            if (go == null) return;
            if (!Physical(it.Brick)) return; // падающий (ещё управляемый) блок — его потерю считает игра; убрать его = игра ждёт посадки вечно
            float y = go.transform.position.y;
            var g = OwnerGame(it.Brick);
            if (g != null)
            {
                var cam = g.zoomableCamera;
                if (cam == null) return;
                if (y < cam.bottomEdge + 0.4f)
                {
                    it.Mult = Mathf.Max(1f, WaterMult.Value);
                    it.BoomAt = now;
                    it.Why = "сброшена в воду";
                }
                return;
            }
        }

        private static int LayerOf(AbstractGameController g)
        {
            try
            {
                var c = StateReader.F(g, "_gameWorldContainer") as GameObject;
                return c != null ? c.layer : -1;
            }
            catch { return -1; }
        }

        // ---------------- превращение O → бочка ----------------

        private static void Convert(Info it)
        {
            var go = it.Brick.gameObject;
            it.Go = go;
            // коллайдер 2×2 → 1×2 по центру (шаг движения — полклетки, так что по сетке встаёт); каждый — один раз
            foreach (var box in go.GetComponentsInChildren<BoxCollider2D>(true))
            {
                if (box.isTrigger || !it.Boxes.Add(box.GetInstanceID())) continue;
                box.size = box.size - new Vector2(1f, 0f);
            }
            SpriteRenderer src = null;
            foreach (var r in go.GetComponentsInChildren<SpriteRenderer>(true)) { src = r; if (r.gameObject.name == "Graphic") break; }
            var art = new GameObject("PurBarrel");
            art.transform.SetParent(go.transform, false);
            art.transform.localPosition = new Vector3(0f, 0f, -0.01f);
            art.transform.localRotation = Quaternion.identity;
            art.transform.localScale = Vector3.one;
            art.layer = src != null ? src.gameObject.layer : go.layer;
            var sr = art.AddComponent<SpriteRenderer>();
            sr.sprite = GetSprite();
            if (Mat() != null) sr.sharedMaterial = Mat();
            if (src != null) { sr.sortingLayerID = src.sortingLayerID; sr.sortingOrder = src.sortingOrder + 1; }
            foreach (var r in go.GetComponentsInChildren<Renderer>(true)) it.Original.Add(r.GetInstanceID());
            it.Art = art;
            it.Converted = true;
            HideOriginal(it);
            // прицел текущего блока пересчитать под новую форму
            try
            {
                if (it.Lgpc != null && ReferenceEquals(StateReader.F(it.Lgpc, "_currentBrick"), it.Brick))
                {
                    var guide = StateReader.F(it.Lgpc, "_brickGuide") as BrickGuide;
                    if (guide != null) guide.SetBrick(it.Brick);
                }
            }
            catch (Exception e) { Note("guide: " + e.Message); }
        }

        /// <summary>
        /// Прятать картинку квадрата O (и её замену через UpdateGraphic), а детали, которые навесили потом заклинания
        /// (лиана, мох и т.п.), оставлять видимыми, сжав по ширине вдвое: они сделаны под квадрат 2×2.
        /// Окаменевшая бочка показывает каменную картинку игры, тоже сжатую до 1×2.
        /// </summary>
        private static void HideOriginal(Info it)
        {
            var b = it.Brick;
            var go = b.gameObject;
            if (go == null) return;
            GameObject graphic = null;
            try { graphic = b.graphic; } catch { }
            // детали показываем только от лианы (и камень окаменевшей); всё прочее новое (эффекты скина и т.п.) — прячем
            bool ivy = false;
            try { ivy = b.HasModifier<IvyBrickModifier>() || b.HasModifier<IvyChildBrickModifier>(); } catch { }
            foreach (var r in go.GetComponentsInChildren<Renderer>(true))
            {
                if (r is ParticleSystemRenderer) continue;
                if (it.Art != null && r.gameObject == it.Art) continue;
                bool isGraphic = graphic != null && r.gameObject == graphic; // сама картинка; новые дети картинки (лиана) — детали
                if (it.Original.Contains(r.GetInstanceID()))
                {
                    if (r.enabled) r.enabled = false;
                    continue;
                }
                if (isGraphic ? !it.Inert : !(ivy || it.Inert))
                {
                    if (r.enabled) r.enabled = false; // новая картинка O или чужая деталь — не показываем
                    continue;
                }
                if (isGraphic && !r.enabled) r.enabled = true;  // камень окаменевшей (могли спрятать до окаменения)
                // деталь заклинания или каменная картинка: сжать её верхний узел под брусок 1×2
                var top = r.transform;
                while (top.parent != null && top.parent != go.transform) top = top.parent;
                // лиана и т.п. рисуются поверх картинки O; наша бочка — на порядок выше её, так что поднять деталь над бочкой
                var art = it.Art != null ? it.Art.GetComponent<SpriteRenderer>() : null;
                if (art != null && r.sortingLayerID == art.sortingLayerID && r.sortingOrder <= art.sortingOrder) r.sortingOrder = art.sortingOrder + 1;
                if (top.parent == go.transform && it.Squeezed.Add(top.GetInstanceID()) && Squeezable(top.name))
                {
                    var sc = top.localScale;
                    top.localScale = new Vector3(sc.x * 0.5f, sc.y, sc.z);
                    var lp = top.localPosition;
                    top.localPosition = new Vector3(lp.x * 0.5f, lp.y, lp.z);
                    Plugin.Log.LogInfo("[barrel] squeezed '" + top.name + "' (renderer '" + r.gameObject.name + "', order " + r.sortingOrder + ")");
                }
            }
            if (it.Art != null && it.Art.layer != go.layer && go.layer != 0) SetLayer(it.Art, go.layer);
        }

        private static bool Squeezable(string name)
        {
            string n = name ?? "";
            foreach (var bad in new[] { "alloon", "ubble", "Trail", "host", "article", "PurBarrel" })
                if (n.IndexOf(bad, StringComparison.OrdinalIgnoreCase) >= 0) return false;
            return true;
        }

        private static void SetLayer(GameObject g, int layer)
        {
            g.layer = layer;
        }

        internal static Sprite GetSprite()
        {
            if (_sprite != null) return _sprite;
            var tex = new Texture2D(2, 2, TextureFormat.ARGB32, true); // с мипмапами: бочка на экране ~40 px, без них знак рябит
            byte[] png = null;
            try
            {
                using (var s = typeof(Barrel).Assembly.GetManifestResourceStream("barrel.png"))
                {
                    if (s != null) { png = new byte[s.Length]; int n = 0; while (n < png.Length) { int k = s.Read(png, n, png.Length - n); if (k <= 0) break; n += k; } }
                }
            }
            catch { }
            if (png == null || !tex.LoadImage(png))
            {
                tex = new Texture2D(8, 16);
                var px = new Color[8 * 16];
                for (int i = 0; i < px.Length; i++) px[i] = new Color(0.8f, 0.1f, 0.1f);
                tex.SetPixels(px);
                tex.Apply();
            }
            tex.filterMode = FilterMode.Trilinear;
            tex.anisoLevel = 4;
            tex.wrapMode = TextureWrapMode.Clamp;
            _sprite = Sprite.Create(tex, new Rect(0, 0, tex.width, tex.height), new Vector2(0.5f, 0.5f), tex.width);
            _sprite.name = "PurBarrel";
            return _sprite;
        }

        private static Material Mat()
        {
            if (_mat != null) return _mat;
            var sh = Shader.Find("Sprites/Default");
            if (sh != null) _mat = new Material(sh);
            return _mat;
        }

        // ---------------- детонация ----------------

        /// <summary>
        /// Бочка уже стоит (физическая): удар — по относительной скорости столкновения (её считает физика, так что
        /// наклон всей башни ульты, где всё движется вместе, ударом не считается). Падающие «текущие» блоки
        /// разбирает WatchLandings — игра ведёт их сама, физика скорости не знает.
        /// </summary>
        private static void OnCollision(Brick b, Collision2D c)
        {
            try
            {
                if (b == null || c == null) return;
                var it = Find(b);
                if (it == null || it.Inert || it.BoomAt >= 0f || Time.time < it.ArmedAt) return;
                if (!SafePhysical(b)) return;
                var otherRb = c.collider != null ? c.collider.attachedRigidbody : null;
                if (otherRb != null)
                    foreach (var m in Mons.Values)
                    {
                        if (m.Cur == null || m.Landed) continue;
                        GameObject cg = null;
                        try { if (m.Cur.hasGameObject) cg = m.Cur.gameObject; } catch { }
                        if (cg != null && cg == otherRb.gameObject) return;
                    }
                float speed = c.relativeVelocity.magnitude;
                // о неподвижное (окаменевший блок, пол, кинематика) физика при расталкивании даёт ложный всплеск
                // относительной скорости — берём скорость самой бочки до удара
                if (otherRb == null || otherRb.isKinematic || otherRb.bodyType == RigidbodyType2D.Static) speed = it.PrevVel.magnitude;
                _lastImpact = speed;
                if (speed >= ImpactSpeed.Value) Arm(it, "удар " + speed.ToString("0.0"));
            }
            catch (Exception e) { Note("collision: " + e.Message); }
        }

        /// <summary>Взорвать бочку прямо сейчас (API/панель).</summary>
        public static int DetonateAll()
        {
            int n = 0;
            foreach (var it in All) if (it.Converted && !it.Inert && !it.Remote && it.BoomAt < 0f) { it.BoomAt = Time.time; it.Why = "вручную"; n++; }
            return n;
        }


        /// <summary>Взрыв в точке c мира layer: графика, звук, тряска, толчок блокам рядом, цепочка бочек и машин.
        /// mult — сила толчка, radiusMult — радиус относительно Radius; ignore — сам взорвавшийся блок.</summary>
        internal static void Blast(Vector3 c, int layer, float mult, float radiusMult, GameObject ignore, string who, string why)
        {
            _booms++;
            Plugin.Log.LogInfo("[barrel] boom " + (who ?? "?") + " (" + why + ")");
            Events.Add("barrel_boom", who, why);
            // графика и звук — как у блоков в конце игры
            try
            {
                var fx = ResourceManager.instance.InstantiateByName("EXPLOSION_PARTICLE", c, null);
                if (fx != null)
                {
                    WBTools.SetLayerRecursively(fx, layer, (WBTools.LayerType)0);
                    UnityEngine.Object.Destroy(fx, 6f);
                }
            }
            catch (Exception e) { Note("fx: " + e.Message); }
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", 1f, 0f, UnityEngine.Random.Range(0.95f, 1.05f), false, true); }
            catch (Exception e) { Note("sfx: " + e.Message); }
            Shake.Start(layer, 0.35f, 0.4f);
            NetSync.Boom(c, mult);

            // толчок всем рядом; бочки рядом — цепочкой
            float R = Mathf.Max(0.5f, Radius.Value) * radiusMult;
            var seen = new HashSet<Rigidbody2D>();
            foreach (var col in Physics2D.OverlapCircleAll(c, R, 1 << layer))
            {
                if (col == null || col.isTrigger) continue;
                var rb = col.attachedRigidbody;
                if (rb == null || !seen.Add(rb) || (ignore != null && rb.gameObject == ignore)) continue;
                Vector2 d = (Vector2)rb.worldCenterOfMass - (Vector2)c;
                float dist = d.magnitude;
                float k = Mathf.Clamp01(1f - dist / R);
                if (k <= 0f) continue;
                Vector2 dir = dist > 0.05f ? d / dist : Vector2.up;
                dir = (dir + Vector2.up * 0.35f).normalized;
                foreach (var other in All)
                    if (other.BoomAt < 0f && other.Converted && !other.Inert && !other.Remote && Physical(other.Brick) && other.Brick.hasGameObject && other.Brick.gameObject == rb.gameObject)
                    { other.BoomAt = Time.time + 0.12f + 0.1f * (1f - k); other.Why = "цепочка"; }
                Cannon.OnBlast(rb.gameObject, 0.15f + 0.15f * (1f - k));
                if (rb.isKinematic) continue; // падающий блок ведёт игра
                rb.WakeUp();
                rb.velocity += dir * Power.Value * k * mult;
                rb.angularVelocity += (UnityEngine.Random.value - 0.5f) * 240f * k;
            }
        }

        /// <summary>Взорвать любой блок как бочку (пушка, задетая взрывом).</summary>
        /// <summary>Блок уже стоит (физический), а не падает под управлением игрока.</summary>
        internal static bool Physical(Brick b)
        {
            try { return b != null && b.physical; } catch { return false; }
        }

        /// <summary>Размер блока (заклинание LARGE: 2, +0.5 за каждое повторное).</summary>
        internal static float ScaleOf(Brick b)
        {
            try { float s = b != null ? b.scale : 1f; return s > 0.01f ? s : 1f; } catch { return 1f; }
        }

        internal static void ExplodeBrick(Brick b, object lgpc, string why, float mult)
        {
            if (b == null) return;
            try { if (!b.hasGameObject || b.gameObject == null) return; } catch { return; }
            if (!Physical(b)) return; // текущий падающий блок не трогаем — иначе игроку больше не дадут блоков
            Explode(new Info { Brick = b, Lgpc = lgpc, Why = why, Mult = mult, Converted = true });
        }

        private static void Explode(Info it)
        {
            var b = it.Brick;
            GameObject go;
            try { go = b.gameObject; } catch { return; }
            if (go == null) return;
            Vector3 c = go.transform.position;
            int layer = go.layer;
            string who = OwnerId(b);

            // убрать саму бочку (без потери жизни)
            try { if (it.Art != null) UnityEngine.Object.Destroy(it.Art); } catch { }
            try
            {
                var tower = TowerOf(b);
                if (tower != null && tower.towerParts != null && tower.towerParts.Contains(b)) tower.RemoveTowerPart(b, false, true);
                else b.Remove(false);
            }
            catch (Exception e) { Note("remove: " + e.Message); try { go.SetActive(false); } catch { } }

            // увеличенная бочка (LARGE) — сильнее: сила × размер², радиус × размер
            float sc = ScaleOf(b);
            Blast(c, layer, it.Mult * sc * sc, (it.Mult > 1f ? 2.5f : 1f) * sc, go, who, sc > 1.05f ? it.Why + ", большая ×" + sc.ToString("0.#") : it.Why);
        }

        private static Tower TowerOf(Brick b)
        {
            foreach (var g in Plugin.SeenGames.Keys)
            {
                var t = StateReader.F(g, "_tower") as Tower;
                if (t != null && t.towerParts != null && t.towerParts.Contains(b)) return t;
            }
            return null;
        }

        private static AbstractGameController OwnerGame(Brick b)
        {
            try
            {
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    var t = StateReader.F(g, "_tower") as Tower;
                    if (t != null && t.towerParts != null && t.towerParts.Contains(b)) return g;
                    var bc = StateReader.F(g, "_brickContainer") as GameObject;
                    if (bc != null && b.gameObject != null && b.gameObject.transform.IsChildOf(bc.transform)) return g;
                }
            }
            catch { }
            return null;
        }

        private static string OwnerId(Brick b)
        {
            try
            {
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    var t = StateReader.F(g, "_tower") as Tower;
                    if (t != null && t.towerParts != null && t.towerParts.Contains(b)) return g.id;
                    var bc = StateReader.F(g, "_brickContainer") as GameObject;
                    if (bc != null && b.gameObject != null && b.gameObject.transform.IsChildOf(bc.transform)) return g.id;
                }
            }
            catch { }
            return null;
        }

        public static void Write(Json j)
        {
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("chance", Chance != null ? Chance.Value : 0f)
                .P("impactSpeed", ImpactSpeed != null ? ImpactSpeed.Value : 0f).P("active", All.Count)
                .P("spawned", _spawned).P("packs", Packs()).P("booms", _booms).P("lastImpact", _lastImpact).P("note", _lastNote).EndObj();
        }

        private static string Packs()
        {
            var sb = new System.Text.StringBuilder();
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (sb.Length > 0) sb.Append(", ");
                sb.Append(g.id).Append('=').Append(g.brickPack ?? "—");
            }
            return sb.ToString();
        }

        private static void Note(string s)
        {
            _lastNote = s;
            Plugin.Log.LogWarning("[barrel] " + s);
        }
    }

    /// <summary>Тряска камер, которые видят слой: сдвиг только на время отрисовки (onPreCull/onPostRender).</summary>
    internal static class Shake
    {
        private class S { public int Layer; public float Until; public float Dur; public float Amp; }
        private static readonly List<S> Active = new List<S>();
        private static bool _hooked;
        private static readonly Dictionary<Camera, Vector3> Shifted = new Dictionary<Camera, Vector3>();

        public static void Start(int layer, float dur, float amp)
        {
            if (!_hooked)
            {
                _hooked = true;
                Camera.onPreCull += Pre;
                Camera.onPostRender += Post;
            }
            Active.Add(new S { Layer = layer, Until = Time.time + dur, Dur = dur, Amp = amp });
        }

        private static void Pre(Camera cam)
        {
            if (Active.Count == 0 || cam == null) return;
            float now = Time.time;
            Vector3 off = Vector3.zero;
            for (int i = Active.Count - 1; i >= 0; i--)
            {
                var s = Active[i];
                if (now >= s.Until) { Active.RemoveAt(i); continue; }
                if ((cam.cullingMask & (1 << s.Layer)) == 0) continue;
                float k = (s.Until - now) / s.Dur;
                off += new Vector3(UnityEngine.Random.Range(-1f, 1f), UnityEngine.Random.Range(-1f, 1f), 0f) * s.Amp * k;
            }
            if (off == Vector3.zero) return;
            cam.transform.position += off;
            Shifted[cam] = off;
        }

        private static void Post(Camera cam)
        {
            Vector3 off;
            if (cam == null || !Shifted.TryGetValue(cam, out off)) return;
            cam.transform.position -= off;
            Shifted.Remove(cam);
        }
    }

    /// <summary>Короткая надпись по центру сверху (общая для бочки и ульты).</summary>
    internal static class Toast
    {
        private static string _text;
        private static float _until;
        private static Color _color = Color.white;

        public static void Show(string text, Color color, float seconds = 2.2f)
        {
            _text = text;
            _color = color;
            _until = Time.realtimeSinceStartup + seconds;
        }

        public static void OnGUI()
        {
            if (_text == null || Time.realtimeSinceStartup > _until) return;
            var style = new GUIStyle(GUI.skin.box) { fontSize = 24, alignment = TextAnchor.MiddleCenter };
            style.normal.textColor = _color;
            float w = 640, hgt = 50;
            GUI.Box(new Rect((Screen.width - w) / 2f, 104, w, hgt), _text, style);
        }
    }
}
