using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// «Обвал на соседа» (с 0.12): блок, который улетел с башни игрока, не пропадает, а падает на башню соседа.
    ///
    /// Как это устроено в игре: башня каждый кадр проверяет блоки (TowerPartRemoveChecker); блок, падающий
    /// за пределы камеры игрока, снимается через Tower._RemoveTowerPart(part, countBrickLost, cleanup):
    /// игрок теряет жизнь (bricksDropped, _OnLoseBrick), а cleanup уничтожает объект.
    /// Мод не мешает учёту потери — хозяин башни по-прежнему теряет жизнь, — но вместо уничтожения
    /// переносит блок в мир соседа: его контейнер блоков, его физический слой (у каждого игрока свой
    /// слой и своя камера), и добавляет в его башню. Сверху блок падает со стороны, откуда «пришёл».
    /// Если его потом уронит сосед, жизнь теряет уже сосед.
    ///
    /// С 0.12.1 — «портал» (Style = portal, по умолчанию): экраны соседей стыкуются краями. Блок, центр которого
    /// пересёк боковой край экрана своего игрока, в тот же кадр появляется у соседа за противоположным краем —
    /// на той же высоте над полом, с той же скоростью, поворотом и вращением. Физика честная: долетает только то,
    /// что долетает; ушедший ниже пола или ниже экрана соседа блок теряется как обычно.
    /// Style = drop — прежний вариант 0.12.0: потерянный блок падает на соседа сверху.
    ///
    /// Онлайн (с 0.12.2): к удалённому игроку блок уходит сообщением (ToppleNet.cs), его клиент создаёт блок у себя.
    /// Включается клавишей (по умолчанию F10), в панели и через /topple?on=1.
    /// </summary>
    internal static class Topple
    {
        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<string> Key;
        internal static ConfigEntry<string> Target;
        internal static ConfigEntry<int> MaxHops;
        internal static ConfigEntry<float> DropHeight;
        internal static ConfigEntry<float> PushForce;
        internal static ConfigEntry<bool> PortalCostsLife;
        internal static ConfigEntry<bool> ArrivedCostsLife;
        /// <summary>Блоки, прилетевшие порталом (локально или по сети): их потеря у получателя жизни не стоит (0.21).</summary>
        private static readonly HashSet<Brick> ArrivedSet = new HashSet<Brick>();
        internal static ConfigEntry<string> Style;

        private static KeyCode _key = KeyCode.F10;
        private static string _keyText;
        private static readonly Dictionary<int, int> Hops = new Dictionary<int, int>(); // GameObject id → сколько раз уже переносили
        private static int _matchCount, _totalCount;
        private static string _toast;
        private static float _toastUntil;
        private static string _lastNote;
        private static readonly System.Random Rng = new System.Random();
        private static bool _removing; // мы сами снимаем блок, ушедший по сети: перехват не должен отправить его ещё раз

        internal class Pending
        {
            public AbstractGameController From;
            public float FromCenterX;
            public bool Portal;
            public AbstractGameController To;
            public Vector3 At;
        }

        private static bool IsPortal { get { return Style == null || !string.Equals(Style.Value, "drop", StringComparison.OrdinalIgnoreCase); } }

        public static void Bind(ConfigFile cfg, Harmony h)
        {
            Enabled = cfg.Bind("Topple", "Enabled", false,
                "Обвал на соседа: блоки, улетевшие с башни, падают на башню другого игрока (только локальная игра). Переключается клавишей Key.");
            Key = cfg.Bind("Topple", "Key", "F10",
                "Клавиша вкл/выкл (имя KeyCode Unity: F10, F11, Pause, Insert, ScrollLock, …). Off — без клавиши.");
            Target = cfg.Bind("Topple", "Target", "side",
                "На кого падает: side — на соседа с той стороны, куда улетел блок (у крайнего игрока — на единственного соседа); tallest — на самую высокую чужую башню; random — на случайную.");
            MaxHops = cfg.Bind("Topple", "MaxHops", 1,
                "Сколько раз один блок может перелететь на чужую башню. 1 — без пинг-понга: второй раз блок просто пропадает. 0 — без ограничения.");
            DropHeight = cfg.Bind("Topple", "DropHeight", 3f, "На какой высоте над верхом чужой башни появляется блок.");
            Style = cfg.Bind("Topple", "Style", "portal",
                "portal — честно: блок, вылетевший за боковой край экрана, входит к соседу с края его экрана на той же высоте над полом и с той же скоростью; drop — потерянный блок падает на соседа сверху (как в 0.12.0).");
            ArrivedCostsLife = cfg.Bind("Topple", "ArrivedCostsLife", false,
                "Блок, прилетевший порталом от соседа, упал с башни получателя (в пропасть) — снимать ли за него жизнь (с 0.21 — нет).");
            PortalCostsLife = cfg.Bind("Topple", "PortalCostsLife", false,
                "Блок, ушедший через боковой край к соседу, снимает жизнь у хозяина (как падение). По умолчанию — нет.");
            PushForce = cfg.Bind("Topple", "PushForce", 9f, "Сила толчка для «обрушить башню» (/topple?push=…, кнопки в панели).");

            var target = AccessTools.Method(typeof(Tower), "_RemoveTowerPart");
            if (target == null) { Plugin.Log.LogWarning("[topple] Tower._RemoveTowerPart not found — mode disabled"); return; }
            try
            {
                h.Patch(target,
                    prefix: new HarmonyMethod(typeof(Topple), "RemovePrefix"),
                    postfix: new HarmonyMethod(typeof(Topple), "RemovePostfix"));
            }
            catch (Exception e) { Plugin.Log.LogWarning("[topple] hook failed: " + e.Message); }
        }

        public static void Update()
        {
            if (Enabled == null) return;
            if (Key.Value != _keyText)
            {
                _keyText = Key.Value;
                _key = KeyCode.None;
                if (!string.IsNullOrEmpty(_keyText) && !_keyText.Equals("Off", StringComparison.OrdinalIgnoreCase))
                {
                    try { _key = (KeyCode)Enum.Parse(typeof(KeyCode), _keyText.Trim(), true); }
                    catch { Plugin.Log.LogWarning("[topple] unknown key '" + _keyText + "', using F10"); _key = KeyCode.F10; }
                }
            }
            if (_key != KeyCode.None && Input.GetKeyDown(_key)) SetEnabled(!Enabled.Value);
            ToppleNet.Tick(Online());
            if (Plugin.SeenGames.Count == 0) { Hops.Clear(); _matchCount = 0; ArrivedSet.Clear(); }
            else if (Enabled.Value && IsPortal) PortalScan();
        }

        public static void SetEnabled(bool on, bool fromNet = false)
        {
            Enabled.Value = on;
            _toast = (on ? "Обвал на соседа: ВКЛ" : "Обвал на соседа: выкл") + (fromNet ? " (переключил другой игрок)" : "");
            if (!fromNet) ToppleNet.SendMode(on);
            if (on && Online() && !ToppleNet.Ready) _toast += " (по сети: " + ToppleNet.Status + ")";
            _toastUntil = Time.realtimeSinceStartup + 2.5f;
            Plugin.Log.LogInfo("[topple] " + (on ? "on" : "off"));
            Events.Add("topple_mode", null, on ? "on" : "off");
        }

        public static void OnGUI()
        {
            if (_toast == null || Time.realtimeSinceStartup > _toastUntil) return;
            var style = new GUIStyle(GUI.skin.box) { fontSize = 26, alignment = TextAnchor.MiddleCenter };
            style.normal.textColor = Enabled.Value ? new Color(1f, 0.8f, 0.3f) : Color.white;
            float w = 640, hgt = 56;
            GUI.Box(new Rect((Screen.width - w) / 2f, 40, w, hgt), _toast, style);
        }

        public static void Write(Json j)
        {
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("key", _keyText ?? "F10")
                .P("target", Target != null ? Target.Value : "side").P("style", IsPortal ? "portal" : "drop").P("online", Online()).P("net", ToppleNet.Ready).P("netStatus", ToppleNet.Status)
                .P("match", _matchCount).P("total", _totalCount).P("note", _lastNote).EndObj();
        }

        // ---------------- перехват потери ----------------

        private static void RemovePrefix(Tower __instance, TowerPart towerPart, ref bool countBrickLost, ref bool cleanup, out Pending __state)
        {
            __state = null;
            try
            {
                // прилетевший порталом блок упал у получателя — жизнь не снимается (0.21)
                var arrived = towerPart as Brick;
                if (countBrickLost && arrived != null && ArrivedSet.Contains(arrived) && ArrivedCostsLife != null && !ArrivedCostsLife.Value) countBrickLost = false;
                if (Enabled == null || !Enabled.Value || !cleanup || _removing) return;
                var brick = towerPart as Brick;
                if (brick == null || !brick.hasGameObject || brick.gameObject == null) return;
                if (brick.resourceId != null && brick.resourceId.StartsWith("ROOF")) return;
                if (__instance.towerParts == null || !__instance.towerParts.Contains(brick)) return;
                if (!brick.isFalling) return;                       // лазер, пузырь и т.п. — не обвал
                if (StateReader.F(brick, "_hasParentRigidBody") is bool && (bool)StateReader.F(brick, "_hasParentRigidBody")) return; // часть связки лианой
                if (brick.gameObject.GetComponent<Rigidbody2D>() == null) return;
                int id = brick.gameObject.GetInstanceID();
                int hops;
                Hops.TryGetValue(id, out hops);
                if (MaxHops.Value > 0 && hops >= MaxHops.Value) return;
                var from = GameOf(__instance);
                if (from == null || !(from is LocalGameController)) return;
                if (IsPortal)
                {
                    // игра уже снимает блок (он целиком за краем): если ушёл вбок к соседу — всё равно передаём
                    AbstractGameController to;
                    Vector3 at;
                    float rel, over;
                    if (!PortalCheck(brick, from, false, out to, out at, out rel, out over)) return;
                    if (!(to is LocalGameController))
                    {
                        // удалённый игрок: у нас блок исчезает (жизнь — по PortalCostsLife), его клиент создаст блок у себя
                        SendRemote(brick, from, to, false, rel, over);
                        if (!PortalCostsLife.Value) countBrickLost = false;
                        return;
                    }
                    cleanup = false;
                    if (!PortalCostsLife.Value) countBrickLost = false;
                    __state = new Pending { From = from, Portal = true, To = to, At = at };
                    return;
                }
                var target = Pick(from, brick);
                if (target == null) return;
                if (!(target is LocalGameController)) { SendRemote(brick, from, target, true, 0f, 0f); return; }
                cleanup = false; // потеря засчитывается, но объект не уничтожается
                __state = new Pending { From = from, FromCenterX = CenterX(from) };
            }
            catch (Exception e) { Note("prefix: " + e.Message); }
        }

        private static void RemovePostfix(TowerPart towerPart, Pending __state)
        {
            if (__state == null) return;
            var brick = towerPart as Brick;
            try
            {
                if (__state.Portal)
                {
                    if (!Place(brick, __state.From, __state.To, __state.At)) Destroy(brick);
                    return;
                }
                var to = Pick(__state.From, brick);
                if (to == null || !Transfer(brick, __state.From, to)) Destroy(brick);
            }
            catch (Exception e)
            {
                Note("transfer: " + e.Message);
                Destroy(brick);
            }
        }

        private static void Destroy(TowerPart p)
        {
            try { if (p != null) p.Remove(true); } catch { }
        }

        private static bool Transfer(Brick brick, AbstractGameController from, AbstractGameController to)
        {
            var toTower = StateReader.F(to, "_tower") as Tower;
            var toContainer = StateReader.F(to, "_brickContainer") as GameObject;
            var fromContainer = StateReader.F(from, "_brickContainer") as GameObject;
            if (toTower == null || toContainer == null) return false;
            var go = brick.gameObject;
            var rb = go.GetComponent<Rigidbody2D>();
            Vector2 v = rb != null ? rb.velocity : Vector2.zero;
            float zOff = fromContainer != null ? go.transform.position.z - fromContainer.transform.position.z : 0f;

            // откуда пришёл блок: с той стороны, где стоит башня-источник
            float fromX = CenterX(from), toX = CenterX(to);
            float side = fromX < toX ? -1f : 1f;
            float half;
            float floorX = FloorCenter(toTower, out half);
            if (float.IsNaN(floorX)) floorX = toX;
            float top = TopY(toTower, brick);
            float ext = 1f;
            foreach (var c in brick.colliders) if (c != null) ext = Mathf.Max(ext, c.bounds.extents.y);

            var pos = new Vector3(floorX + side * Mathf.Clamp(half * 0.6f, 1f, 3f), top + DropHeight.Value + ext,
                                  toContainer.transform.position.z + zOff);

            brick.SetParent(toContainer.transform, true);
            brick.gameWorldTransform = toContainer.transform;
            brick.layer = toContainer.layer; // слой игрока = его физика и его камера
            brick.globalPosition = pos;
            if (rb != null)
            {
                rb.position = pos;
                rb.velocity = new Vector2(-side * Mathf.Clamp(Mathf.Abs(v.x), 1.5f, 4f), -Mathf.Clamp(Mathf.Abs(v.y) * 0.5f, 2f, 6f));
                rb.angularVelocity = Mathf.Clamp(rb.angularVelocity, -360f, 360f);
                rb.WakeUp();
            }
            toTower.AddTowerPart(brick);

            int id = go.GetInstanceID();
            int hops;
            Hops.TryGetValue(id, out hops);
            Hops[id] = hops + 1;
            _matchCount++;
            _totalCount++;
            string detail = "→" + to.id + " " + brick.resourceId;
            Events.Add("topple", from.id, detail);
            Plugin.Log.LogInfo("[topple] " + from.id + " " + detail);
            return true;
        }

        // ---------------- портал: экраны соседей стыкуются краями ----------------

        /// <summary>Каждый кадр: блоки, центр которых пересёк боковой край экрана игрока в сторону соседа.</summary>
        private static void PortalScan()
        {
            foreach (var from in LocalGames())
            {
                var tower = StateReader.F(from, "_tower") as Tower;
                if (tower == null || tower.towerParts == null || from.zoomableCamera == null) continue;
                foreach (var part in tower.towerParts.ToArray())
                {
                    var brick = part as Brick;
                    if (brick == null || ReferenceEquals(part, tower.floor)) continue;
                    try
                    {
                        AbstractGameController to;
                        Vector3 at;
                        float rel, over;
                        if (!Movable(brick) || !PortalCheck(brick, from, true, out to, out at, out rel, out over)) continue;
                        if (!(to is LocalGameController))
                        {
                            // по сети: сообщение до уничтожения (нужны скорость и поворот), потом обычная потеря
                            SendRemote(brick, from, to, false, rel, over);
                            _removing = true;
                            try { tower.RemoveTowerPart(brick, PortalCostsLife.Value, true); } finally { _removing = false; }
                            continue;
                        }
                        tower.RemoveTowerPart(brick, PortalCostsLife.Value, false); // объект живёт дальше у соседа; жизнь — по настройке
                        if (!Place(brick, from, to, at)) Destroy(brick);
                    }
                    catch (Exception e) { Note("portal: " + e.Message); }
                }
            }
        }

        private static bool Movable(Brick brick)
        {
            if (!brick.hasGameObject || brick.gameObject == null) return false;
            if (brick.resourceId != null && brick.resourceId.StartsWith("ROOF")) return false;
            if (StateReader.F(brick, "_hasParentRigidBody") is bool && (bool)StateReader.F(brick, "_hasParentRigidBody")) return false;
            var rb = brick.gameObject.GetComponent<Rigidbody2D>();
            if (rb == null || rb.isKinematic) return false;
            int hops;
            Hops.TryGetValue(brick.gameObject.GetInstanceID(), out hops);
            return MaxHops.Value <= 0 || hops < MaxHops.Value;
        }

        /// <summary>
        /// Ушёл ли блок за боковой край экрана к соседу и где он окажется у соседа.
        /// Экраны стыкуются: правый край экрана A = левый край экрана B (B правее A). Высота — над полом.
        /// strict: центр только что пересёк край и блок летит наружу (обычный кадр); иначе — игра уже снимает блок.
        /// </summary>
        private static bool PortalCheck(Brick brick, AbstractGameController from, bool strict, out AbstractGameController to, out Vector3 at, out float rel, out float over)
        {
            to = null;
            at = Vector3.zero;
            rel = 0f;
            over = 0f;
            var camA = from.zoomableCamera;
            if (camA == null) return false;
            var go = brick.gameObject;
            var rb = go.GetComponent<Rigidbody2D>();
            Vector3 pos = go.transform.position;
            float dir;
            if (pos.x > camA.rightEdge) { dir = 1f; over = pos.x - camA.rightEdge; }
            else if (pos.x < camA.leftEdge) { dir = -1f; over = camA.leftEdge - pos.x; }
            else return false;
            if (strict && (rb == null || rb.velocity.x * dir <= 0f)) return false; // летит наружу, а не возвращается
            if (strict && over > 3f) return false;                               // давно за краем — не наш случай

            // сосед с этой стороны мира
            float cx = CenterX(from);
            float best = float.MaxValue;
            foreach (var g in Targets())
            {
                if (g == from || g.finished || g.zoomableCamera == null) continue;
                float d = (CenterX(g) - cx) * dir;
                if (d > 0f && d < best) { best = d; to = g; }
            }
            if (to == null) return false;
            var camB = to.zoomableCamera;
            var towerA = StateReader.F(from, "_tower") as Tower;
            var towerB = StateReader.F(to, "_tower") as Tower;
            if (towerA == null || towerB == null) return false;

            rel = pos.y - FloorTop(towerA);
            if (rel < -0.5f) return false;                                  // ниже пола — в пропасти между башнями
            float yB = FloorTop(towerB) + rel;
            if (yB + brick.maxDistanceFromCenter < camB.bottomEdge) return false; // у соседа это уже ниже экрана
            float xB = dir > 0f ? camB.leftEdge + over : camB.rightEdge - over;
            var contA = StateReader.F(from, "_brickContainer") as GameObject;
            var contB = StateReader.F(to, "_brickContainer") as GameObject;
            float z = contB != null ? contB.transform.position.z + (contA != null ? pos.z - contA.transform.position.z : 0f) : pos.z;
            at = new Vector3(xB, yB, z);
            return true;
        }

        /// <summary>Ставит блок в мир соседа в точку at, сохраняя скорость, поворот и вращение.</summary>
        private static bool Place(Brick brick, AbstractGameController from, AbstractGameController to, Vector3 at)
        {
            var toTower = StateReader.F(to, "_tower") as Tower;
            var toContainer = StateReader.F(to, "_brickContainer") as GameObject;
            if (toTower == null || toContainer == null || brick == null || brick.gameObject == null) return false;
            var go = brick.gameObject;
            var rb = go.GetComponent<Rigidbody2D>();
            Vector2 v = rb != null ? rb.velocity : Vector2.zero;
            float av = rb != null ? rb.angularVelocity : 0f;
            float rot = rb != null ? rb.rotation : go.transform.eulerAngles.z;

            brick.SetParent(toContainer.transform, true);
            brick.gameWorldTransform = toContainer.transform;
            brick.layer = toContainer.layer;
            brick.globalPosition = at;
            if (rb != null)
            {
                rb.position = at;
                rb.rotation = rot;
                if (rb.bodyType == RigidbodyType2D.Dynamic) { rb.velocity = v; rb.angularVelocity = av; }
                rb.WakeUp();
            }
            toTower.AddTowerPart(brick);
            NetSync.KeepVelocity(brick, v, av);
            ArrivedSet.Add(brick);

            int id = go.GetInstanceID();
            int hops;
            Hops.TryGetValue(id, out hops);
            Hops[id] = hops + 1;
            _matchCount++;
            _totalCount++;
            string detail = "→" + to.id + " " + brick.resourceId;
            Events.Add("topple", from.id, detail);
            Plugin.Log.LogInfo("[topple] " + from.id + " " + detail + " portal y+" + (at.y - FloorTop(toTower)).ToString("0.0") + " v " + v.x.ToString("0.0") + "," + v.y.ToString("0.0"));
            return true;
        }

        internal static float FloorTop(Tower t)
        {
            var f = t.floor;
            if (f == null || !f.hasGameObject || f.gameObject == null) return 0f;
            float top = float.MinValue;
            foreach (var c in f.gameObject.GetComponentsInChildren<Collider2D>())
                if (c != null && !c.isTrigger) top = Mathf.Max(top, c.bounds.max.y);
            return top == float.MinValue ? f.gameObject.transform.position.y : top;
        }

        // ---------------- «обрушить башню» (тест и команда) ----------------

        /// <summary>Толкает башню игрока вбок, к соседу: верх сильнее низа. Что упадёт — полетит к соседу (если режим включён).</summary>
        public static string Push(string slot)
        {
            var games = LocalGames();
            AbstractGameController g = null;
            foreach (var x in games) if (x.id == slot) g = x;
            if (g == null) return "нет игрока " + slot;
            var tower = StateReader.F(g, "_tower") as Tower;
            if (tower == null || tower.towerParts == null) return "нет башни";
            float half;
            float floorX = FloorCenter(tower, out half);
            float cx = CenterX(g);
            AbstractGameController nb = null;
            float best = float.MaxValue;
            foreach (var x in games)
            {
                if (x == g) continue;
                float d = Mathf.Abs(CenterX(x) - cx);
                if (d < best) { best = d; nb = x; }
            }
            float dir = nb != null ? Mathf.Sign(CenterX(nb) - cx) : (Rng.Next(2) == 0 ? -1f : 1f);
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
            if (bodies.Count == 0) return "башня пустая";
            float span = Mathf.Max(1f, topY - baseY);
            foreach (var kv in bodies)
            {
                float k = 0.25f + 0.75f * (kv.Value - baseY) / span;
                kv.Key.WakeUp();
                kv.Key.velocity += new Vector2(dir * PushForce.Value * k, 1.5f * k);
                kv.Key.angularVelocity += -dir * 60f * k;
            }
            Events.Add("topple_push", g.id, nb != null ? "→" + nb.id : null);
            Plugin.Log.LogInfo("[topple] push " + g.id + " (" + bodies.Count + " bricks)");
            return null;
        }

        // ---------------- кто, куда ----------------

        private static AbstractGameController Pick(AbstractGameController from, Brick brick)
        {
            var others = new List<AbstractGameController>();
            foreach (var g in Targets()) if (g != from && !g.finished && StateReader.F(g, "_tower") is Tower) others.Add(g);
            if (others.Count == 0) return null;
            string mode = (Target.Value ?? "side").ToLowerInvariant();
            if (mode == "random") return others[Rng.Next(others.Count)];
            if (mode == "tallest")
            {
                AbstractGameController best = null;
                float bh = float.MinValue;
                foreach (var g in others)
                {
                    var t = StateReader.F(g, "_tower") as Tower;
                    if (t != null && t.height > bh) { bh = t.height; best = g; }
                }
                return best;
            }
            // side: сосед с той стороны, куда улетел блок; если там никого — ближайший с другой
            float cx = CenterX(from);
            float bx = brick != null && brick.gameObject != null ? brick.gameObject.transform.position.x : cx;
            float dir = bx < cx ? -1f : 1f;
            AbstractGameController onSide = null, any = null;
            float dSide = float.MaxValue, dAny = float.MaxValue;
            foreach (var g in others)
            {
                float d = CenterX(g) - cx;
                if (Mathf.Abs(d) < dAny) { dAny = Mathf.Abs(d); any = g; }
                if (Mathf.Sign(d) == dir && Mathf.Abs(d) < dSide) { dSide = Mathf.Abs(d); onSide = g; }
            }
            return onSide ?? any;
        }

        private static List<AbstractGameController> LocalGames()
        {
            var res = new List<AbstractGameController>();
            foreach (var g in Plugin.SeenGames.Keys) if (g is LocalGameController) res.Add(g);
            return res;
        }

        /// <summary>Куда можно передать блок: свои игроки и, если канал готов, удалённые.</summary>
        private static List<AbstractGameController> Targets()
        {
            var res = new List<AbstractGameController>();
            foreach (var g in Plugin.SeenGames.Keys)
                if (g is LocalGameController || (ToppleNet.Ready && g is RemoteGameController)) res.Add(g);
            return res;
        }

        private static void SendRemote(Brick brick, AbstractGameController from, AbstractGameController to, bool drop, float rel, float over)
        {
            var rb = brick.gameObject.GetComponent<Rigidbody2D>();
            Vector2 v = rb != null ? rb.velocity : Vector2.zero;
            float rot = rb != null ? rb.rotation : brick.gameObject.transform.eulerAngles.z;
            float av = rb != null ? rb.angularVelocity : 0f;
            int hops;
            Hops.TryGetValue(brick.gameObject.GetInstanceID(), out hops);
            if (!ToppleNet.SendBrick(from, to, brick, drop, rel, over, v, rot, av, hops + 1)) return;
            _matchCount++;
            _totalCount++;
            string detail = "→" + to.id + " " + brick.resourceId + " (сеть)";
            Events.Add("topple", from.id, detail);
            Plugin.Log.LogInfo("[topple] " + from.id + " " + detail + " y+" + rel.ToString("0.0") + " v " + v.x.ToString("0.0") + "," + v.y.ToString("0.0"));
        }

        /// <summary>Блок, присланный по сети, появился у моего игрока.</summary>
        internal static void Arrived(Brick brick, AbstractGameController from, AbstractGameController to, int hops)
        {
            ArrivedSet.Add(brick);
            if (brick.gameObject != null) Hops[brick.gameObject.GetInstanceID()] = hops;
            _matchCount++;
            _totalCount++;
            string detail = "←" + (from != null ? from.id : "сеть") + " " + brick.resourceId;
            Events.Add("topple_in", to.id, detail);
            Plugin.Log.LogInfo("[topple] " + to.id + " " + detail);
        }

        internal static bool Online()
        {
            foreach (var g in Plugin.SeenGames.Keys) if (!(g is LocalGameController)) return true;
            return false;
        }

        private static AbstractGameController GameOf(Tower t)
        {
            foreach (var g in Plugin.SeenGames.Keys)
                if (ReferenceEquals(StateReader.F(g, "_tower"), t)) return g;
            return null;
        }

        internal static float CenterX(AbstractGameController g)
        {
            var t = StateReader.F(g, "_tower") as Tower;
            float half;
            if (t != null)
            {
                float x = FloorCenter(t, out half);
                if (!float.IsNaN(x)) return x;
            }
            var c = StateReader.F(g, "_gameWorldContainer") as GameObject;
            return c != null ? c.transform.position.x : 0f;
        }

        internal static float FloorCenter(Tower t, out float half)
        {
            half = 3f;
            var f = t.floor;
            if (f == null || !f.hasGameObject || f.gameObject == null) return float.NaN;
            var cols = f.gameObject.GetComponentsInChildren<Collider2D>();
            if (cols == null || cols.Length == 0) return f.gameObject.transform.position.x;
            var b = cols[0].bounds;
            foreach (var c in cols) if (!c.isTrigger) b.Encapsulate(c.bounds);
            half = b.extents.x;
            return b.center.x;
        }

        internal static float TopY(Tower t, Brick except)
        {
            float top = float.MinValue;
            if (t.towerParts != null)
                foreach (var p in t.towerParts)
                {
                    if (p == null || ReferenceEquals(p, except) || !p.hasGameObject || p.gameObject == null) continue;
                    if (!ReferenceEquals(p, t.floor) && p.isFalling) continue;
                    foreach (var c in p.gameObject.GetComponentsInChildren<Collider2D>())
                        if (c != null && !c.isTrigger) top = Mathf.Max(top, c.bounds.max.y);
                }
            if (top == float.MinValue)
            {
                var f = t.floor;
                top = f != null && f.hasGameObject && f.gameObject != null ? f.gameObject.transform.position.y : 0f;
            }
            return top;
        }

        private static void Note(string s)
        {
            _lastNote = s;
            Plugin.Log.LogWarning("[topple] " + s);
        }
    }
}
