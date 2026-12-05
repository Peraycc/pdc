using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using HarmonyLib;
using InControl;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Ульта (с 0.13): «наклонить башню» — толчок своей башне в выбранную сторону, верх сильнее низа.
    /// Перезаряжается (Recharge секунд); заряд виден по облаку волшебника: чем темнее, тем ближе к готовности,
    /// полностью чёрное и мерцает — готово (грозовая туча). После применения облако снова белое.
    ///
    /// Кнопки: клавиатура — L (с зажатой ←/→ — в ту сторону), геймпад — Y (сторона — стиком/крестовиной).
    /// Без направления — к ближайшему соседу (с «обвалом на соседа» всё упавшее полетит к нему),
    /// а в одиночной игре — в ту сторону, куда башня и так кренится.
    /// API: /ult?slot=…|pur|other&amp;dir=left|right|auto. Пур может жать Y своим виртуальным геймпадом.
    /// </summary>
    internal static class Ult
    {
        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<string> Key;
        internal static ConfigEntry<bool> PadY;
        internal static ConfigEntry<float> Recharge;
        internal static ConfigEntry<float> Force;
        internal static ConfigEntry<bool> CloudIndicator;
        internal static ConfigEntry<bool> ChargedIsBlack;
        internal static ConfigEntry<bool> HoldCharge;
        internal static ConfigEntry<float> ChargeTime;
        internal static ConfigEntry<float> MinPower;
        internal static ConfigEntry<float> MaxPower;
        internal static ConfigEntry<float> AnthemVolume;
        internal static ConfigEntry<string> AnthemFile;
        internal static ConfigEntry<float> BanzaiVolume;
        internal static ConfigEntry<float> FadeAfter;
        internal static ConfigEntry<float> SlowFall;
        internal static ConfigEntry<float> BanzaiAltChance;

        private class St
        {
            public float Since;          // с какого момента копится заряд
            public List<SpriteRenderer> Cloud;
            public List<Color> CloudBase;
            public float NextCloudLookup;
            public float FlashUntil;
            public bool WasReady;
            public float ReadyAt;
            public bool Holding;         // зажал кнопку ульты — копится сила (с 0.21)
            public float HoldStart;
            public int HoldPad = -2;     // -1 клавиатура, >=0 номер геймпада
            public BrickControl SlowBc;  // замедлили падение фигуры на время зарядки (0.21.2)
            public float SlowSet, SlowOrig;
            public bool Pending;         // крик «Банзай!» идёт — толчок после него (0.21.3)
            public float PendAt, PendPower;
            public int PendDir;
        }

        private static readonly Dictionary<AbstractGameController, St> States = new Dictionary<AbstractGameController, St>();
        private static KeyCode _key = KeyCode.L;
        private static string _keyText;
        private static int _uses;
        private static string _lastNote;

        public static void Bind(ConfigFile cfg)
        {
            Enabled = cfg.Bind("Ult", "Enabled", true, "Ульта «наклонить башню»: толчок своей башне в выбранную сторону, с перезарядкой.");
            Key = cfg.Bind("Ult", "Key", "L", "Клавиша ульты для игрока на клавиатуре (с зажатой ←/→ — в эту сторону). Off — без клавиши.");
            PadY = cfg.Bind("Ult", "GamepadY", true, "Ульта на кнопку Y (Action4) геймпада; сторона — стиком или крестовиной.");
            Recharge = cfg.Bind("Ult", "Recharge", 40f, "Перезарядка, секунд (с начала матча заряд тоже копится с нуля).");
            Force = cfg.Bind("Ult", "Force", 14f, "Сила толчка (у «обрушить башню» из обвала — 9).");
            if (Mathf.Approximately(Force.Value, 5f) || Mathf.Approximately(Force.Value, 11f)) Force.Value = 14f; // прежние умолчания: слабо
            CloudIndicator = cfg.Bind("Ult", "CloudIndicator", true, "Показывать заряд цветом облака волшебника.");
            ChargedIsBlack = cfg.Bind("Ult", "ChargedIsBlack", true,
                "true — облако темнеет по мере зарядки и готовое — чёрное; false — наоборот: после применения чёрное и светлеет.");
            HoldCharge = cfg.Bind("Ult", "HoldCharge", true, "С 0.21: ульту держат — чем дольше держишь кнопку, тем сильнее толчок (до ChargeTime); отпустил — толчок. Под зарядку играет гимн. false — сразу по нажатию.");
            ChargeTime = cfg.Bind("Ult", "ChargeTime", 14.4f, "Сколько секунд держать для полной силы (по умолчанию — весь отрывок гимна).");
            if (Mathf.Approximately(ChargeTime.Value, 2.5f)) ChargeTime.Value = 14.4f; // 0.21.0–0.21.1
            SlowFall = cfg.Bind("Ult", "SlowFall", 0.75f, "Пока заряжаешь ульту, твоя падающая фигура медленнее на эту долю (0.75 — на 75%).");
            MinPower = cfg.Bind("Ult", "MinPower", 0.5f, "Сила при коротком нажатии (доля от Force).");
            MaxPower = cfg.Bind("Ult", "MaxPower", 1.6f, "Сила при полной зарядке (доля от Force).");
            AnthemVolume = cfg.Bind("Ult", "AnthemVolume", 0.525f, "Громкость гимна при зарядке ульты (0 — без музыки).");
            if (Mathf.Approximately(AnthemVolume.Value, 0.7f)) AnthemVolume.Value = 0.525f; // −25% (0.21.2)
            BanzaiVolume = cfg.Bind("Ult", "BanzaiVolume", 1f, "Громкость крика «Банзай!» после выстрела ульты (0 — без крика).");
            BanzaiAltChance = cfg.Bind("Ult", "BanzaiAltChance", 0.15f, "Шанс, что вместо основного крика прозвучит случайный другой.");
            FadeAfter = cfg.Bind("Ult", "AnthemFadeAfter", 2f, "За сколько секунд затихает гимн после толчка ульты.");
            AnthemFile = cfg.Bind("Ult", "AnthemFile", "", "Свой файл музыки (.ogg/.wav), путь от папки плагина или полный. Пусто — sounds/ult_anthem.ogg|wav, если есть, иначе встроенная запись гимна (15 с).");
        }

        private static List<AbstractGameController> Locals()
        {
            var res = new List<AbstractGameController>();
            foreach (var g in Plugin.SeenGames.Keys) if (g is LocalGameController && !g.finished) res.Add(g);
            return res;
        }

        private static St Get(AbstractGameController g)
        {
            St s;
            if (!States.TryGetValue(g, out s)) { s = new St { Since = Time.time }; States[g] = s; }
            return s;
        }

        public static float Charge(AbstractGameController g)
        {
            if (Recharge == null) return 0f;
            return Mathf.Clamp01((Time.time - Get(g).Since) / Mathf.Max(1f, Recharge.Value));
        }

        public static void Update()
        {
            if (Enabled == null) return;
            // забыть закончившиеся матчи
            if (States.Count > 0)
            {
                var dead = new List<AbstractGameController>();
                foreach (var g in States.Keys) if (!Plugin.SeenGames.ContainsKey(g)) dead.Add(g);
                foreach (var g in dead) States.Remove(g);
            }
            if (!Enabled.Value) return;
            if (Key.Value != _keyText)
            {
                _keyText = Key.Value;
                _key = KeyCode.None;
                if (!string.IsNullOrEmpty(_keyText) && !_keyText.Equals("Off", StringComparison.OrdinalIgnoreCase))
                    try { _key = (KeyCode)Enum.Parse(typeof(KeyCode), _keyText.Trim(), true); } catch { _key = KeyCode.L; }
            }
            // соперники по сети: их заряд считаем сами (с начала матча и с их последнего выстрела — NetSync kind 11)
            foreach (var g in Plugin.SeenGames.Keys) if (!(g is LocalGameController) && !g.finished) Get(g);
            foreach (var kv in States) if (kv.Value.Pending && kv.Key.finished) { kv.Value.Pending = false; Anthem.FadeOut(1f); }
            var games = Locals();
            if (games.Count == 0) return;
            foreach (var g in games) Get(g);
            float now = Time.time;
            foreach (var g in games) SlowTick(g, Get(g));
            foreach (var g in games) { var st = Get(g); if (st.Pending && now >= st.PendAt) { st.Pending = false; Apply(g, st); } }

            ControllerManager cm = null;
            InputDevice[] devices = null;
            try { cm = MonoBehaviourSingleton<ControllerManager>.instance; devices = cm != null ? cm.inputDevices : null; } catch { }

            if (_key != KeyCode.None && Input.GetKeyDown(_key))
            {
                var g = KeyboardGame(games, devices);
                if (g != null) Press(g, -1, now);
            }
            if (_key != KeyCode.None && Input.GetKeyUp(_key))
            {
                int dir = Input.GetKey(KeyCode.LeftArrow) ? -1 : Input.GetKey(KeyCode.RightArrow) ? 1 : 0;
                foreach (var g in games) { var st = Get(g); if (st.Holding && st.HoldPad == -1) Release(g, dir, now); }
            }
            if (PadY.Value && devices != null)
            {
                for (int i = 0; i < devices.Length; i++)
                {
                    var d = devices[i];
                    if (d == null || IsKeyboard(d)) continue;
                    bool pressed = false, released = false;
                    try { pressed = d.Action4.WasPressed; released = d.Action4.WasReleased; } catch { }
                    if (!pressed && !released) continue;
                    string slot = i < ControllerManager.controllerNames.Length ? ControllerManager.controllerNames[i] : null;
                    var g = slot != null ? Bot.PurBot.FindGame(games, slot) : null;
                    if (g == null) continue;
                    if (pressed) { Press(g, i, now); continue; }
                    float x = 0f;
                    try { x = d.LeftStickX.Value + d.DPadX.Value; } catch { }
                    if (Get(g).Holding && Get(g).HoldPad == i) Release(g, x < -0.4f ? -1 : x > 0.4f ? 1 : 0, now);
                }
            }
        }

        /// <summary>Нажал ульту: готова — начинается зарядка (гимн), иначе облако мигает «рано».</summary>
        private static void Press(AbstractGameController g, int pad, float now)
        {
            if (HoldCharge == null || !HoldCharge.Value) { Report(Fire(g, pad == -1 ? (Input.GetKey(KeyCode.LeftArrow) ? -1 : Input.GetKey(KeyCode.RightArrow) ? 1 : 0) : 0), g); return; }
            float ch = Charge(g);
            if (ch < 1f) { Report("заряд " + Mathf.RoundToInt(ch * 100f) + "%", g); return; }
            var st = Get(g);
            if (st.Holding || st.Pending) return;
            st.Holding = true;
            st.HoldStart = now;
            st.HoldPad = pad;
            Anthem.Play(1f);
            NetExtra.SendUlt(g, "hold", 0f);
        }

        /// <summary>Пока зарядка — потолок скорости падения своей фигуры (BrickControl.maxBrickDropSpeed, как у шарика SLOW).</summary>
        private static void SlowTick(AbstractGameController g, St st)
        {
            try
            {
                if (!(st.Holding || st.Pending) || SlowFall == null || SlowFall.Value <= 0f) { Unslow(st); return; }
                var gpc = StateReader.F(g, "_localGamePlayController");
                var bc = gpc != null ? StateReader.F(gpc, "_brickControl") as BrickControl : null;
                if (bc == null) return;
                if (st.SlowBc != bc) { Unslow(st); st.SlowBc = bc; st.SlowOrig = bc.maxBrickDropSpeed; }
                var model = StateReader.F(bc, "_dropSpeedModel") as DataModelFloat;
                float normal = model != null ? model.value : 2.3f;
                float cap = Mathf.Max(0.15f, normal * (1f - Mathf.Clamp01(SlowFall.Value)));
                // если игра (шарик SLOW) сама поставила потолок ниже — не трогаем
                if (st.SlowOrig > 0f && st.SlowOrig < cap) cap = st.SlowOrig;
                bc.maxBrickDropSpeed = cap;
                st.SlowSet = cap;
            }
            catch { }
        }

        private static void Unslow(St st)
        {
            if (st.SlowBc == null) return;
            try { if (Mathf.Approximately(st.SlowBc.maxBrickDropSpeed, st.SlowSet)) st.SlowBc.maxBrickDropSpeed = st.SlowOrig; } catch { }
            st.SlowBc = null;
        }

        private static float HoldFrac(St st, float now)
        {
            return Mathf.Clamp01((now - st.HoldStart) / Mathf.Max(0.2f, ChargeTime != null ? ChargeTime.Value : 2.5f));
        }

        /// <summary>Отпустил: толчок с силой по времени зарядки.</summary>
        private static void Release(AbstractGameController g, int dir, float now)
        {
            var st = Get(g);
            if (!st.Holding) return;
            float k = HoldFrac(st, now);
            st.Holding = false;
            float power = Mathf.Lerp(MinPower.Value, MaxPower.Value, k * k * (3f - 2f * k));
            var err = Fire(g, dir, power);
            Report(err, g);
            if (err != null) { Anthem.FadeOut(0.8f); NetExtra.SendUlt(g, "stop", 0f); }
        }

        /// <summary>Ульта соперника по сети (NetSync kind 11): зарядка — гимн и пульсирующая туча, выстрел — заряд с нуля.</summary>
        internal static void RemoteEvent(AbstractGameController g, string what, float value)
        {
            var st = Get(g);
            float now = Time.time;
            if (what == "hold") { st.Holding = true; st.HoldStart = now; Anthem.Play(0.6f); }
            else if (what == "fire") { st.Holding = false; st.Since = now; st.WasReady = false; Anthem.Banzai(0.8f); }
            else if (what == "boom") Anthem.FadeOut(FadeAfter != null ? FadeAfter.Value : 2f);
            else if (what == "stop") { st.Holding = false; Anthem.FadeOut(0.8f); }
        }

        private static void Report(string err, AbstractGameController g)
        {
            if (err == null) return;
            _lastNote = err;
            if (err.StartsWith("заряд")) Get(g).FlashUntil = Time.time + 0.35f; // мигнуть облаком: ещё рано
        }

        private static bool IsKeyboard(InputDevice d)
        {
            try
            {
                if (d.DeviceClass == InputDeviceClass.Keyboard) return true;
                var n = d.Name ?? "";
                return n.IndexOf("Keyboard", StringComparison.OrdinalIgnoreCase) >= 0;
            }
            catch { return false; }
        }

        private static AbstractGameController KeyboardGame(List<AbstractGameController> games, InputDevice[] devices)
        {
            bool sawKeyboard = false;
            if (devices != null)
                for (int i = 0; i < devices.Length; i++)
                    if (devices[i] != null && IsKeyboard(devices[i]) && i < ControllerManager.controllerNames.Length)
                    {
                        sawKeyboard = true;
                        var g = Bot.PurBot.FindGame(games, ControllerManager.controllerNames[i]);
                        if (g != null) return g;
                    }
            // клавиатура есть, но её игрок уже закончил (головоломка: окаменил башню) — ульта не переходит к другому
            if (sawKeyboard) return null;
            // не нашли клавиатуру среди устройств: первый игрок, который не Пур
            string pur = Plugin.I != null ? Plugin.I.PurSlot : null;
            foreach (var g in games) if (Bot.PurBot.FindGame(new List<AbstractGameController> { g }, pur ?? "\u0001") == null) return g;
            return games.Count > 0 ? games[0] : null;
        }

        /// <summary>Применить ульту игрока. dir: -1 влево, 1 вправо, 0 — само. Возвращает текст ошибки или null.</summary>
        public static string Fire(AbstractGameController g, int dir) { return Fire(g, dir, 1f); }

        public static string Fire(AbstractGameController g, int dir, float power)
        {
            if (g == null) return "нет игрока";
            if (Enabled == null || !Enabled.Value) return "ульта выключена";
            float ch = Charge(g);
            if (ch < 1f) return "заряд " + Mathf.RoundToInt(ch * 100f) + "%";
            var tower = StateReader.F(g, "_tower") as Tower;
            if (tower == null || tower.towerParts == null) return "нет башни";
            bool any = false;
            foreach (var p in tower.towerParts)
            {
                if (p == null || ReferenceEquals(p, tower.floor) || !p.hasGameObject || p.gameObject == null) continue;
                var rb0 = p.gameObject.GetComponent<Rigidbody2D>();
                if (rb0 != null && !rb0.isKinematic) { any = true; break; }
            }
            if (!any) return "башня пустая";
            var st = Get(g);
            if (st.Pending) return "уже";
            // с 0.21.3: сначала крик «Банзай!», толчок — когда он отзвучит; гимн затихает после толчка
            st.Since = Time.time;
            st.WasReady = false;
            st.Holding = false;
            st.Pending = true;
            st.PendDir = dir;
            st.PendPower = power;
            float len = Anthem.Banzai(1f);
            st.PendAt = Time.time + Mathf.Clamp(len, 0.25f, 3f);
            NetExtra.SendUlt(g, "fire", power);
            _lastNote = null;
            return null;
        }

        /// <summary>Сам толчок — после крика.</summary>
        private static void Apply(AbstractGameController g, St st)
        {
            try { ApplyInner(g, st); }
            finally
            {
                Unslow(st);
                Anthem.FadeOut(FadeAfter != null ? FadeAfter.Value : 2f);
                try { NetExtra.SendUlt(g, "boom", st.PendPower); } catch { }
            }
        }

        private static void ApplyInner(AbstractGameController g, St st)
        {
            if (g == null || g.finished) return;
            var tower = StateReader.F(g, "_tower") as Tower;
            if (tower == null || tower.towerParts == null) return;
            int dir = st.PendDir;
            float power = st.PendPower;
            if (dir == 0) dir = AutoDir(g, tower);

            float baseY = float.MaxValue, topY = float.MinValue;
            var bodies = new List<KeyValuePair<Rigidbody2D, float>>();
            foreach (var p in tower.towerParts)
            {
                if (p == null || ReferenceEquals(p, tower.floor) || !p.hasGameObject || p.gameObject == null) continue;
                var rb = p.gameObject.GetComponent<Rigidbody2D>();
                if (rb == null || rb.isKinematic) continue;
                float y = p.gameObject.transform.position.y;
                baseY = Mathf.Min(baseY, y);
                topY = Mathf.Max(topY, y);
                bodies.Add(new KeyValuePair<Rigidbody2D, float>(rb, y));
            }
            if (bodies.Count == 0) return;
            float span = Mathf.Max(1f, topY - baseY);
            foreach (var kv in bodies)
            {
                float k = 0.2f + 0.8f * (kv.Value - baseY) / span; // низ почти на месте, верх кренится
                kv.Key.WakeUp();
                kv.Key.velocity += new Vector2(dir * Force.Value * power * k, 1.2f * k * Mathf.Sqrt(power));
                kv.Key.angularVelocity += -dir * 70f * k * power;
            }
            _uses++;
            int layer = 0;
            try { layer = bodies[0].Key.gameObject.layer; } catch { }
            Shake.Start(layer, 0.35f * Mathf.Max(1f, power), 0.3f);
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_CAST_DARK_MAGIC_INTENSE", 1f, 0f, 1f, false, true); } catch { }
            Events.Add("ult", g.id, (dir < 0 ? "left" : "right") + (Mathf.Abs(power - 1f) > 0.01f ? " ×" + power.ToString("0.0") : ""));
            Plugin.Log.LogInfo("[ult] " + g.id + " " + (dir < 0 ? "←" : "→") + " ×" + power.ToString("0.00") + " (" + bodies.Count + " bricks)");
        }

        private static int AutoDir(AbstractGameController g, Tower tower)
        {
            float cx = Topple.CenterX(g);
            AbstractGameController nb = null;
            float best = float.MaxValue;
            foreach (var x in Plugin.SeenGames.Keys)
            {
                if (x == g) continue;
                float d = Mathf.Abs(Topple.CenterX(x) - cx);
                if (d < best) { best = d; nb = x; }
            }
            if (nb != null) return Topple.CenterX(nb) < cx ? -1 : 1;
            // один: туда, куда башня уже кренится (центр масс относительно середины пола)
            float half;
            float floor = Topple.FloorCenter(tower, out half);
            float sum = 0f, n = 0f;
            foreach (var p in tower.towerParts)
            {
                if (p == null || ReferenceEquals(p, tower.floor) || !p.hasGameObject || p.gameObject == null) continue;
                sum += p.gameObject.transform.position.x;
                n += 1f;
            }
            if (n > 0f && !float.IsNaN(floor)) return sum / n < floor ? -1 : 1;
            return UnityEngine.Random.value < 0.5f ? -1 : 1;
        }

        // ---------------- облако ----------------

        public static void LateUpdate()
        {
            if (Enabled == null || !Enabled.Value || !CloudIndicator.Value) { Restore(); return; }
            float now = Time.time;
            foreach (var kv in States)
            {
                var g = kv.Key;
                var st = kv.Value;
                if (g.finished) continue;
                if (st.Cloud == null || (st.Cloud.Count == 0 && now >= st.NextCloudLookup) || st.Cloud.Exists(r => r == null))
                {
                    st.NextCloudLookup = now + 1f;
                    FindCloud(g, st);
                }
                if (st.Cloud == null || st.Cloud.Count == 0) continue;
                float ch = Charge(g);
                bool ready = ch >= 1f;
                if (ready && !st.WasReady)
                {
                    st.WasReady = true;
                    st.ReadyAt = now;
                    try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_CAST_DARK_MAGIC", 0.7f, 0f, 1.3f, false, true); } catch { }
                }
                float dark = ChargedIsBlack.Value ? ch : 1f - ch;
                float tint = Mathf.Lerp(1f, 0.25f, dark * dark * (3f - 2f * dark));
                Color tc = new Color(tint, tint, tint);
                if (ready)
                {
                    // готово: чёрная туча, медленно «дышит»; молния — только в момент зарядки (три вспышки)
                    float t = now - st.ReadyAt;
                    float v = 0.05f + 0.07f * (0.5f + 0.5f * Mathf.Sin(now * 3f));
                    tc = new Color(v, v, v * 1.4f);
                    if (t < 0.9f && Mathf.Repeat(t, 0.3f) < 0.12f) tc = new Color(1f, 0.95f, 0.55f);
                }
                if (st.Holding)
                {
                    // зарядка: туча наливается красно-золотым, пульс чаще с силой; полная — белые вспышки
                    float k = HoldFrac(st, now);
                    float pulse = 0.5f + 0.5f * Mathf.Sin(now * (6f + 18f * k));
                    tc = Color.Lerp(new Color(0.3f, 0.05f, 0.05f), new Color(1f, 0.75f, 0.2f), k * (0.6f + 0.4f * pulse));
                    if (k >= 1f && Mathf.Repeat(now, 0.25f) < 0.08f) tc = Color.white;
                    // держит слишком долго — сам отпускает через 2 с после полной
                    if (g is LocalGameController && now - st.HoldStart > ChargeTime.Value + 0.3f) Release(g, 0, now); // гимн кончился — выстрел
                }
                if (now < st.FlashUntil) tc = new Color(Mathf.Min(1f, tc.r + 0.6f), Mathf.Min(1f, tc.g + 0.6f), Mathf.Min(1f, tc.b + 0.6f));
                for (int i = 0; i < st.Cloud.Count; i++)
                {
                    var b = st.CloudBase[i];
                    st.Cloud[i].color = new Color(b.r * tc.r, b.g * tc.g, Mathf.Min(1f, b.b * tc.b), b.a);
                }
            }
        }

        private static void FindCloud(AbstractGameController g, St st)
        {
            st.Cloud = new List<SpriteRenderer>();
            st.CloudBase = new List<Color>();
            try
            {
                var w = StateReader.F(g, "_wizard") as WorldObject;
                if (w == null || !w.hasGameObject || w.gameObject == null) return;
                foreach (var r in w.gameObject.GetComponentsInChildren<SpriteRenderer>(true))
                {
                    if (r == null || !r.gameObject.name.StartsWith("Cloud")) continue;
                    st.Cloud.Add(r);
                    st.CloudBase.Add(r.color);
                }
            }
            catch (Exception e) { _lastNote = "облако: " + e.Message; }
        }

        private static void Restore()
        {
            foreach (var st in States.Values)
            {
                if (st.Cloud == null) continue;
                for (int i = 0; i < st.Cloud.Count; i++) if (st.Cloud[i] != null) st.Cloud[i].color = st.CloudBase[i];
                st.Cloud = null;
            }
        }

        public static void Write(Json j)
        {
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("key", _keyText ?? "L").P("recharge", Recharge != null ? Recharge.Value : 0f)
                .P("uses", _uses).P("note", _lastNote);
            j.Key("charge").Obj();
            foreach (var g in Locals()) j.P(g.id, Mathf.Round(Charge(g) * 100f) / 100f);
            j.EndObj();
            j.EndObj();
        }
    }
}
