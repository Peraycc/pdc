using System;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.Networking;

namespace PurBridge
{
    /// <summary>
    /// Сетевой патч для новых механик (с 0.17). Работает только когда у друга тот же мод той же версии
    /// (рукопожатие ToppleNet). Без него бочки/пушки/новые заклинания в онлайне выключены, как раньше.
    ///
    /// Идея: каждый клиент сам симулирует свою башню, блоки — сетевые объекты владельца, их позиции видят все.
    /// Поэтому физику не синхронизируем — только то, чего игра не передаёт сама:
    ///  Kind 3 — «этот сетевой блок — бочка/пушка» (From = netId блока, Res = barrel|cannon): у друга он
    ///           перерисовывается и получает форму 1×2 / 2×4;
    ///  Kind 4 — взрыв в точке (Rel, Over), Vx = множитель: у друга вспышка, звук, тряска;
    ///  Kind 5 — выстрел пушки: ядро-«призрак» у друга (позиция Rel/Over, скорость Vx/Vy, Rot = размер);
    ///  Kind 6 — заклинание по чужому игроку (To = netId игрока, Res = barrels:N | barrels_fast:N | luckdown | emp:сек | machine:cannon|cannon_he|kaz;
    ///  Kind 7 — снаряд пушки перелетел к соседу по сети; Kind 8 — режим «Машины» вкл/выкл):
    ///           применяет клиент цели. Повтор в течение 3 с отбрасывается (если игра сама запустила эффект у цели).
    /// </summary>
    internal static class NetSync
    {
        /// <summary>Новые механики можно включать: игра локальная или друг с тем же модом на связи.</summary>
        public static bool Allowed { get { return !Topple.Online() || ToppleNet.Ready; } }

        private class PendingMark { public uint NetId; public string What; public float Until; }
        private static readonly List<PendingMark> Marks = new List<PendingMark>();
        private static readonly Dictionary<string, float> Recent = new Dictionary<string, float>();

        // ---------------- отправка ----------------

        private class OutMark { public Brick B; public string What; public float Until; }
        private static readonly List<OutMark> OutMarks = new List<OutMark>();

        /// <summary>Сказать другу, что этот мой блок — бочка/пушка. netId у сетевого блока появляется не сразу — ждём.</summary>
        public static void MarkBrick(Brick b, string what)
        {
            if (!Topple.Online() || !ToppleNet.Ready || b == null) return;
            if (!TrySendMark(b, what)) OutMarks.Add(new OutMark { B = b, What = what, Until = Time.realtimeSinceStartup + 4f });
        }

        private static bool TrySendMark(Brick b, string what)
        {
            try
            {
                var ni = b.hasGameObject && b.gameObject != null ? b.gameObject.GetComponent<NetworkIdentity>() : null;
                if (ni == null || ni.netId.Value == 0) return false;
                ToppleNet.SendRaw(new ToppleMessage { Kind = 3, From = ni.netId.Value, Res = what });
                return true;
            }
            catch (Exception e) { Plugin.Log.LogWarning("[net] mark: " + e.Message); return true; }
        }

        /// <summary>Взрыв (Kind 4): в координатах относительно пола мира, где он случился (раскладка миров у клиентов разная).</summary>
        public static void Boom(Vector3 at, float mult)
        {
            if (!Topple.Online() || !ToppleNet.Ready) return;
            AbstractGameController w = WorldAt(at, true);
            float fx, fy;
            if (w == null || !Origin(w, out fx, out fy)) return;
            uint id = ToppleNet.NetIdOf(w);
            if (id == 0) return;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 4, To = id, Rel = at.x - fx, Over = at.y - fy, Vx = mult });
        }

        /// <summary>Снаряд (ядро, фугас, ракета КАЗ) в моём мире w — его состояние для экрана друга (Kind 5).
        /// end — снаряд исчез; puff — с хлопком (перехват).</summary>
        public static void ProjState(AbstractGameController w, int id, string type, Vector3 at, Vector2 v, float size, bool end, bool puff)
        {
            if (!Topple.Online() || !ToppleNet.Ready || w == null) return;
            float fx, fy;
            if (!Origin(w, out fx, out fy)) return;
            uint wid = ToppleNet.NetIdOf(w);
            if (wid == 0) return;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 5, From = ToppleNet.SessionId, To = wid, Hops = id, Res = type ?? "ball",
                Rel = at.x - fx, Over = at.y - fy, Vx = v.x, Vy = v.y, Rot = size, Drop = end, On = puff });
        }

        /// <summary>Начало координат мира игрока: середина пола по x и верх пола по y.</summary>
        internal static bool Origin(AbstractGameController g, out float fx, out float fy)
        {
            fx = 0f; fy = 0f;
            if (g == null) return false;
            var t = StateReader.F(g, "_tower") as Tower;
            if (t == null) return false;
            float half;
            fx = Topple.FloorCenter(t, out half);
            if (float.IsNaN(fx)) fx = Topple.CenterX(g);
            fy = Topple.FloorTop(t);
            return true;
        }

        /// <summary>Игрок, чей мир на этом экране содержит точку (по x камеры).</summary>
        internal static AbstractGameController WorldAt(Vector3 at, bool localOnly)
        {
            AbstractGameController best = null; float bd = float.MaxValue;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (localOnly && !(g is LocalGameController)) continue;
                var cam = g.zoomableCamera;
                if (cam == null) continue;
                float mid = (cam.leftEdge + cam.rightEdge) * 0.5f, d = Mathf.Abs(at.x - mid);
                if (at.x >= cam.leftEdge - 2f && at.x <= cam.rightEdge + 2f && d < bd) { bd = d; best = g; }
            }
            return best;
        }

        internal static AbstractGameController GameByNetId(uint id)
        {
            if (id == 0) return null;
            foreach (var g in Plugin.SeenGames.Keys) if (ToppleNet.NetIdOf(g) == id) return g;
            return null;
        }

        /// <summary>Снаряд улетел за край к соседу по сети (Kind 7): высота над полом, насколько за краем, скорость, фугас ли.</summary>
        public static bool Projectile(AbstractGameController from, AbstractGameController to, float rel, float over, Vector2 v, bool he, float scale = 1f)
        {
            if (!ToppleNet.Ready || to == null || to is LocalGameController) return false;
            uint id = ToppleNet.NetIdOf(to), fid = ToppleNet.NetIdOf(from);
            if (id == 0) return false;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 7, From = fid, To = id, Res = he ? "he" : "ball", Rel = rel, Over = over, Vx = v.x, Vy = v.y, Scale = scale });
            return true;
        }

        private static void ReceiveProjectile(ToppleMessage m)
        {
            AbstractGameController to = null, from = null;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                uint id = ToppleNet.NetIdOf(g);
                if (id == m.To && g is LocalGameController) to = g;
                else if (id == m.From) from = g;
            }
            if (to == null) return;
            Cannon.Incoming(to, from, m.Rel, m.Over, new Vector2(m.Vx, m.Vy), m.Res == "he", m.Scale > 0.1f ? m.Scale : 1f);
        }

        /// <summary>Режим «Машины» (Kind 8): сообщить другу, вкл/выкл.</summary>
        public static void SendMode()
        {
            if (!ToppleNet.Ready) return;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 8, On = Cannon.MachineMode != null && Cannon.MachineMode.Value });
            _modeSent = true;
        }
        private static bool _modeSent;

        // ---------------- инерция блоков, пришедших по сети ----------------

        private class Keep { public Brick B; public GameObject Go; public Vector2 V; public float Av; public float T0, Until; }
        private static readonly List<Keep> Keeps = new List<Keep>();

        /// <summary>Блок соседа прилетел по сети (ToppleNet.Arrived): скорость задана, но в онлайне игра сразу после
        /// появления подменяет объект блока (сетевой спавн) — и скорость пропадает. Полсекунды следим и возвращаем её
        /// (с поправкой на гравитацию за прошедшее время).</summary>
        public static void KeepVelocity(Brick b, Vector2 v, float av)
        {
            if (b == null) return;
            GameObject go = null;
            try { go = b.hasGameObject ? b.gameObject : null; } catch { }
            Keeps.Add(new Keep { B = b, Go = go, V = v, Av = av, T0 = Time.time, Until = Time.time + 0.6f });
        }

        private static void UpdateKeeps()
        {
            float now = Time.time;
            for (int i = Keeps.Count - 1; i >= 0; i--)
            {
                var k = Keeps[i];
                if (now > k.Until || k.B == null) { Keeps.RemoveAt(i); continue; }
                GameObject go = null;
                try { go = k.B.hasGameObject ? k.B.gameObject : null; } catch { }
                if (go == null) continue;
                var rb = go.GetComponent<Rigidbody2D>();
                if (rb == null || rb.isKinematic || rb.bodyType != RigidbodyType2D.Dynamic) continue; // окаменевший/статичный блок не трогаем
                float dt = now - k.T0;
                Vector2 want = k.V + Physics2D.gravity * rb.gravityScale * dt;
                bool swapped = go != k.Go;
                // подменили объект, или скорость обнулилась (не долетев) — вернуть
                if (swapped || (k.V.magnitude > 2f && rb.velocity.magnitude < k.V.magnitude * 0.25f))
                {
                    rb.velocity = want;
                    rb.angularVelocity = k.Av;
                    rb.WakeUp();
                    k.Go = go;
                    _kept++;
                }
            }
        }
        private static int _kept;
        internal static int KeptCount { get { return _kept; } }

        /// <summary>Цель — чужой (сетевой) игрок: передать заклинание его клиенту. true — отправлено.</summary>
        public static bool SpellTo(AbstractGameController target, string what)
        {
            if (target == null || target is LocalGameController || !ToppleNet.Ready) return false;
            uint id = ToppleNet.NetIdOf(target);
            if (id == 0) return false;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 6, To = id, Res = what });
            return true;
        }

        /// <summary>Эффект у цели сработал сам: запомнить, чтобы не применить второй раз по сообщению.</summary>
        public static bool Dedupe(string slot, string what)
        {
            string k = slot + "|" + what;
            float t;
            float now = Time.realtimeSinceStartup;
            if (Recent.TryGetValue(k, out t) && now - t < 3f) return false;
            Recent[k] = now;
            return true;
        }

        // ---------------- приём ----------------

        public static void OnMessage(ToppleMessage m)
        {
            switch (m.Kind)
            {
                case 3: Marks.Add(new PendingMark { NetId = m.From, What = m.Res, Until = Time.realtimeSinceStartup + 5f }); break;
                case 4:
                    {
                        var w = GameByNetId(m.To);
                        float fx, fy;
                        if (w != null && !(w is LocalGameController) && Origin(w, out fx, out fy)) ShowBoom(new Vector3(fx + m.Rel, fy + m.Over, 0f), m.Vx, w);
                        break;
                    }
                case 5: Cannon.GhostMsg(m); break;
                case 6: ApplySpell(m.To, m.Res); break;
                case 7: ReceiveProjectile(m); break;
                case 8: Cannon.SetMode(m.On, true); break;
                case 9: NetExtra.ReceiveConfig(m); break;
                case 10: NetExtra.ReceiveStatus(m); break;
                case 11: NetExtra.ReceiveUlt(m); break;
            }
        }

        private static void ApplySpell(uint to, string what)
        {
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (!(g is LocalGameController) || ToppleNet.NetIdOf(g) != to) continue;
                string slot = Plugin.GameSlotId(g);
                if (!Dedupe(slot, what)) return;
                var parts = (what ?? "").Split(':');
                int n = 1;
                if (parts.Length > 1) int.TryParse(parts[1], out n);
                if (parts[0] == "barrels" || parts[0] == "barrels_fast")
                {
                    Barrel.Force(slot, Mathf.Max(1, n), false);
                    Toast.Show("Тебе прилетели бочки ×" + n, new Color(1f, 0.45f, 0.3f));
                }
                else if (parts[0] == "luckdown") PurSpells.LuckDownFor(slot);
                else if (parts[0] == "machine")
                {
                    Cannon.Machine mm;
                    if (parts.Length > 1 && Cannon.FromNetName(parts[1], out mm))
                    {
                        Cannon.Give(slot, 1, mm);
                        Toast.Show("Друг выдал: следующий блок — " + Cannon.Title(mm, false), new Color(1f, 0.8f, 0.3f));
                    }
                }
                else if (parts[0] == "emp") { Cannon.Jam(slot, n > 1 ? n : Cannon.EmpSeconds.Value); Toast.Show("Помехи: твои пушки и КАЗ не работают " + (n > 1 ? n : (int)Cannon.EmpSeconds.Value) + " с", new Color(0.6f, 0.75f, 1f)); }
                Events.Add("net_spell", g.id, what);
                return;
            }
        }

        public static void Update()
        {
            try { UpdateKeeps(); } catch { }
            if (!ToppleNet.Ready) _modeSent = false;
            else if (!_modeSent) { if (Cannon.MachineMode != null && Cannon.MachineMode.Value) SendMode(); else _modeSent = true; }
            if (Plugin.SeenGames.Count == 0 && !ToppleNet.Ready) Cannon.RemoteMode = false;
            float now = Time.realtimeSinceStartup;
            for (int i = Marks.Count - 1; i >= 0; i--)
            {
                var m = Marks[i];
                if (now > m.Until) { Marks.RemoveAt(i); continue; }
                GameObject go = null;
                try
                {
                    var id = new NetworkInstanceId(m.NetId);
                    go = NetworkServer.active ? NetworkServer.FindLocalObject(id) : ClientScene.FindLocalObject(id);
                }
                catch { }
                if (go == null) continue;
                var b = FindBrick(go);
                if (b == null) continue;
                if (m.What == "barrel") Barrel.RegisterRemote(b);
                else { Cannon.Machine mm; if (Cannon.FromNetName(m.What, out mm)) Cannon.RegisterRemote(b, mm); }
                Marks.RemoveAt(i);
            }
            for (int i = OutMarks.Count - 1; i >= 0; i--)
                if (now > OutMarks[i].Until || TrySendMark(OutMarks[i].B, OutMarks[i].What)) OutMarks.RemoveAt(i);
        }

        internal static Brick FindBrick(GameObject go)
        {
            foreach (var g in Plugin.SeenGames.Keys)
            {
                var t = StateReader.F(g, "_tower") as Tower;
                if (t != null && t.towerParts != null)
                    foreach (var p in t.towerParts) { var b = p as Brick; if (b != null && b.hasGameObject && b.gameObject == go) return b; }
                var gpc = StateReader.F(g, "_remoteGamePlayController") ?? StateReader.F(g, "_localGamePlayController");
                var cur = gpc != null ? StateReader.F(gpc, "_currentBrick") as Brick : null;
                if (cur != null && cur.hasGameObject && cur.gameObject == go) return cur;
            }
            return null;
        }

        private static int LayerAt(Vector3 at)
        {
            // мир игрока, в чьей камере точка
            foreach (var g in Plugin.SeenGames.Keys)
            {
                var cam = g.zoomableCamera;
                var c = StateReader.F(g, "_gameWorldContainer") as GameObject;
                if (cam == null || c == null) continue;
                if (at.x >= cam.leftEdge - 2f && at.x <= cam.rightEdge + 2f) return c.layer;
            }
            return 0;
        }

        private static void ShowBoom(Vector3 at, float mult, AbstractGameController w)
        {
            var wc = w != null ? StateReader.F(w, "_gameWorldContainer") as GameObject : null;
            int layer = wc != null ? wc.layer : LayerAt(at);
            try
            {
                var fx = ResourceManager.instance.InstantiateByName("EXPLOSION_PARTICLE", at, null);
                if (fx != null)
                {
                    if (mult > 1f) fx.transform.localScale = Vector3.one * 2f;
                    WBTools.SetLayerRecursively(fx, layer, (WBTools.LayerType)0);
                    UnityEngine.Object.Destroy(fx, 6f);
                }
            }
            catch { }
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", 1f, 0f, 1f, false, true); } catch { }
            Shake.Start(layer, 0.3f, mult > 1f ? 0.8f : 0.35f);
        }
    }
}
