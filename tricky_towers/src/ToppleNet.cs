using System;
using System.Reflection;
using HarmonyLib;
using UnityEngine;
using UnityEngine.Networking;

namespace PurBridge
{
    /// <summary>
    /// Сообщение «Обвала на соседа» между клиентами с модом.
    /// Kind 0 — блок перелетел к игроку To; Kind 1 — режим включили/выключили;
    /// Kind 2 — приветствие: Res = версия мода, Hops = номер клиента, On = «я тебя уже слышал».
    /// </summary>
    public class ToppleMessage : MessageBase
    {
        public byte Kind;
        public uint From, To;          // netId NetPlayer'ов (одинаковые на всех клиентах)
        public string Res = "";        // BRICK_L …
        public bool Drop;              // Style = drop: появиться над башней, а не с края
        public float Rel, Over, Vx, Vy, Rot, Av;
        public int Hops;
        public bool On;
        public string Extra = "";      // 0.21: что это за блок (barrel/cannon/cannon_he/kaz, |S — окаменел) и прочие данные
        public float Scale = 1f;       // 0.21: размер блока (LARGE)

        public override void Serialize(NetworkWriter w)
        {
            w.Write(Kind); w.Write(From); w.Write(To); w.Write(Res ?? ""); w.Write(Drop);
            w.Write(Rel); w.Write(Over); w.Write(Vx); w.Write(Vy); w.Write(Rot); w.Write(Av);
            w.Write(Hops); w.Write(On);
            w.Write(Extra ?? ""); w.Write(Scale);
        }

        public override void Deserialize(NetworkReader r)
        {
            Kind = r.ReadByte(); From = r.ReadUInt32(); To = r.ReadUInt32(); Res = r.ReadString(); Drop = r.ReadBoolean();
            Rel = r.ReadSingle(); Over = r.ReadSingle(); Vx = r.ReadSingle(); Vy = r.ReadSingle(); Rot = r.ReadSingle(); Av = r.ReadSingle();
            Hops = r.ReadInt32(); On = r.ReadBoolean();
            // 0.21: поля в конце; у друга со старой версией их нет — не читать за концом (иначе ломается весь пакет)
            Extra = ""; Scale = 1f;
            try { if (r.Position < r.Length) { Extra = r.ReadString(); Scale = r.ReadSingle(); } } catch { Extra = ""; Scale = 1f; }
        }
    }

    /// <summary>
    /// Сетевой портал. В онлайне каждый клиент сам симулирует свои башни, а блоки — сетевые объекты владельца.
    /// Поэтому блок, улетевший к удалённому игроку, не переносится: у себя он теряется как обычно
    /// (жизнь, уничтожение объекта по сети), а клиенту соседа уходит сообщение. Тот создаёт блок у себя тем же
    /// путём, каким игра спавнит обычные блоки (_OnWorldObjectRequest → спавн по сети), и он виден всем как
    /// часть его башни. Канал — игровой NetworkMessageHelper (через хост, тип 1777), создаётся на каждый сетевой матч.
    ///
    /// ВАЖНО: UNET, встретив в пакете сообщение незнакомого типа, выбрасывает весь остаток пакета
    /// (NetworkConnection.HandleReader: «Unknown message ID» → break). Если у хоста нет мода или другая версия,
    /// вместе с нашим сообщением пропадали команды игры — например, Cmd_Remove блока, и тот «застывал» у всех
    /// на границе (7 ноября: хост на 0.12.1, друг на 0.12.2). Поэтому сначала рукопожатие: блоки и F10 уходят
    /// по сети только после приветствия от другого клиента с той же версией. Само приветствие уходит редко
    /// и отдельно (через 2 с после начала матча, повтор раз в 6 с, пока нет ответа, не больше 3 раз).
    /// </summary>
    internal static class ToppleNet
    {
        private const short MsgType = 1777;
        private static NetworkMessageHelper<ToppleMessage> _helper;
        private static MethodInfo _request;

        private static readonly int Nonce = new System.Random().Next(1, int.MaxValue);
        internal static uint SessionId { get { return (uint)Nonce; } }
        private static bool _peer;          // другой клиент с той же версией мода ответил
        private static string _peerNote;
        private static float _nextHello;
        private static int _hellos;

        private static NetworkClient _client; // клиент, на котором зарегистрирован обработчик
        private static bool _match;           // идёт сетевой матч (есть удалённые игроки)

        /// <summary>Можно отправлять по сети: идёт матч, канал открыт и у другого клиента та же версия мода.</summary>
        public static bool Ready { get { return _helper != null && _peer && _match; } }
        public static string Status { get { return _helper == null ? "нет канала" : !_match ? "вне матча" : _peer ? "друг с модом на связи" : (_peerNote ?? "жду ответа от друга"); } }

        /// <summary>
        /// 0.20: обработчик типа 1777 регистрируется один раз на соединение и НЕ снимается между раундами.
        /// Раньше канал закрывался в конце раунда и открывался в начале следующего. Пока у одного игрока он был закрыт
        /// (или ещё не открыт), любое наше сообщение от другого было для UNET «Unknown message ID», и UNET выбрасывал
        /// остаток пакета — вместе с игровыми сообщениями о готовности. Хост ждал готовности 10 с, писал
        /// «Player status check timed out» и рвал связь: чёрный экран после раунда / в начале матча.
        /// Теперь вне матча обработчик просто молча игнорирует сообщения, а отправка идёт только внутри матча.
        /// </summary>
        public static void Tick(bool online)
        {
            try
            {
                NetManager nm = MonoBehaviourSingleton<NetManager>.exists ? MonoBehaviourSingleton<NetManager>.instance : null;
                NetworkClient cl = nm != null ? nm.networkClient : null;
                // 0.20.1: регистрируемся только когда сетевой матч уже идёт (как до 0.20) — в меню и лобби канал не трогаем,
                // иначе пересоздание во время подключения друга ломало вход в лобби. Созданный канал живёт,
                // пока жив этот NetworkClient (между раундами не снимается).
                if (online && cl != null && _helper == null)
                {
                    _helper = new NetworkMessageHelper<ToppleMessage>(MsgType, true);
                    _helper.receiveMessage += OnMessage;
                    _peer = false; _peerNote = null;
                    _client = cl;
                    Plugin.Log.LogInfo("[topple] online channel registered (" + (NetworkServer.active ? "host" : "client") + ")");
                }
                else if (_helper != null && cl != null && !ReferenceEquals(cl, _client))
                {
                    _client = cl; // хелпер игры сам перерегистрировался на новом клиенте (networkClientChange)
                }
                else if (_helper != null && cl == null)
                {
                    // соединение кончилось или сменилось — канал снимаем, при следующем матче создадим заново
                    try { _helper.receiveMessage -= OnMessage; _helper.Cleanup(); } catch { }
                    _helper = null; _client = null; _peer = false; _peerNote = null;
                    Plugin.Log.LogInfo("[topple] online channel closed (connection ended)");
                }
            }
            catch (Exception e)
            {
                Plugin.Log.LogWarning("[topple] online channel: " + e.Message);
            }

            bool match = online && _helper != null && _client != null;
            if (match && !_match)
            {
                _hellos = 0;
                _nextHello = Time.realtimeSinceStartup + 4f;
                Plugin.Log.LogInfo("[topple] online match " + (_peer ? "(peer known)" : "(waiting for peer)"));
            }
            else if (!match && _match) Plugin.Log.LogInfo("[topple] online match over");
            _match = match;

            if (_match && !_peer && _hellos < 3 && Time.realtimeSinceStartup >= _nextHello)
            {
                _hellos++;
                _nextHello = Time.realtimeSinceStartup + 6f;
                SendHello(false);
            }
        }

        private static void SendHello(bool heardYou)
        {
            if (_helper == null) return;
            try { _helper.Send(new ToppleMessage { Kind = 2, Res = Plugin.Version, Hops = Nonce, On = heardYou }); }
            catch (Exception e) { Plugin.Log.LogWarning("[topple] hello: " + e.Message); }
        }

        public static uint NetIdOf(AbstractGameController g)
        {
            try
            {
                NetPlayer np = g is LocalGameController ? NetPlayer.GetLocalPlayerById(g.id) : StateReader.F(g, "_player") as NetPlayer;
                return np != null ? np.netId.Value : 0u;
            }
            catch { return 0u; }
        }

        /// <summary>Сообщение для NetSync (бочки, пушки, заклинания); только после рукопожатия.</summary>
        public static void SendRaw(ToppleMessage m)
        {
            if (!Ready) return;
            try { _helper.Send(m); } catch (Exception e) { Plugin.Log.LogWarning("[net] send " + m.Kind + ": " + e.Message); }
        }

        public static void SendMode(bool on)
        {
            if (!Ready) return;
            try { _helper.Send(new ToppleMessage { Kind = 1, On = on }); } catch (Exception e) { Plugin.Log.LogWarning("[topple] send mode: " + e.Message); }
        }

        public static bool SendBrick(AbstractGameController from, AbstractGameController to, Brick brick, bool drop, float rel, float over, Vector2 v, float rot, float av, int hops)
        {
            if (!Ready) return false;
            uint f = NetIdOf(from), t = NetIdOf(to);
            if (f == 0 || t == 0) return false;
            try
            {
                _helper.Send(new ToppleMessage
                {
                    Kind = 0, From = f, To = t, Res = brick.resourceId, Drop = drop,
                    Rel = rel, Over = over, Vx = v.x, Vy = v.y, Rot = rot, Av = av, Hops = hops,
                    Extra = SpecialTag(brick), Scale = Barrel.ScaleOf(brick)
                });
                return true;
            }
            catch (Exception e) { Plugin.Log.LogWarning("[topple] send brick: " + e.Message); return false; }
        }

        /// <summary>Бочка/машина (и окаменела ли) — чтобы у соседа она осталась собой, а не стала квадратом.</summary>
        private static string SpecialTag(Brick brick)
        {
            try
            {
                bool inert;
                string sp = Cannon.SpecialOf(brick, out inert);
                return sp == null ? "" : sp + (inert ? "|S" : "");
            }
            catch { return ""; }
        }

        private static void OnMessage(MessageBase mb)
        {
            var m = mb as ToppleMessage;
            if (m == null) return;
            try
            {
                if (m.Kind == 2)
                {
                    if (m.Hops == Nonce) return; // своё же приветствие (хост рассылает всем)
                    if (m.Res != Plugin.Version)
                    {
                        _peerNote = "у друга другая версия мода (" + m.Res + ", у тебя " + Plugin.Version + ") — по сети выключено";
                        Plugin.Log.LogWarning("[topple] " + _peerNote);
                        return;
                    }
                    if (!_peer)
                    {
                        _peer = true;
                        Plugin.Log.LogInfo("[topple] peer with PurBridge " + m.Res + " found — online topple on");
                        Events.Add("topple_net", null, "peer " + m.Res);
                        // режим у обоих одинаковый: при встрече решает хост
                        if (NetworkServer.active && Topple.Enabled != null) SendMode(Topple.Enabled.Value);
                    }
                    if (!m.On) SendHello(true); // он нас ещё не слышал
                    return;
                }
                if (!_peer || !_match) return; // вне матча — молча игнорируем
                if (m.Kind == 1)
                {
                    if (Topple.Enabled != null && Topple.Enabled.Value != m.On) Topple.SetEnabled(m.On, true);
                    return;
                }
                if (m.Kind == 0) Receive(m);
                else if (m.Kind >= 3) NetSync.OnMessage(m);
            }
            catch (Exception e) { Plugin.Log.LogWarning("[topple] receive: " + e); }
        }

        /// <summary>Блок прилетел к одному из моих игроков: создаём его у себя на краю экрана (или над башней).</summary>
        private static void Receive(ToppleMessage m)
        {
            AbstractGameController to = null, from = null;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                uint id = NetIdOf(g);
                if (id == m.To && g is LocalGameController) to = g;
                else if (id == m.From) from = g;
            }
            if (to == null) return; // не мне (сообщения идут всем)
            if (to.finished || to.zoomableCamera == null) return;
            var tower = StateReader.F(to, "_tower") as Tower;
            var gpc = StateReader.F(to, "_localGamePlayController");
            var container = StateReader.F(to, "_brickContainer") as GameObject;
            if (tower == null || gpc == null || container == null || string.IsNullOrEmpty(m.Res)) return;

            // с какой стороны моего экрана стоит башня отправителя
            float side = from != null ? Mathf.Sign(Topple.CenterX(from) - Topple.CenterX(to)) : -1f;
            if (side == 0f) side = -1f;
            var cam = to.zoomableCamera;
            Vector3 pos;
            Vector2 v;
            float av = m.Av;
            if (!m.Drop)
            {
                float x = side < 0f ? cam.leftEdge + m.Over : cam.rightEdge - m.Over;
                float y = Topple.FloorTop(tower) + m.Rel;
                if (y + 1f < cam.bottomEdge) return; // у меня это уже ниже экрана
                pos = new Vector3(x, y, container.transform.position.z);
                float vx = Mathf.Abs(m.Vx) * -side; // внутрь, от отправителя
                if (Mathf.Sign(vx) != Mathf.Sign(m.Vx)) av = -av;
                v = new Vector2(vx, m.Vy);
            }
            else
            {
                float half;
                float fx = Topple.FloorCenter(tower, out half);
                if (float.IsNaN(fx)) fx = Topple.CenterX(to);
                pos = new Vector3(fx + side * Mathf.Clamp(half * 0.6f, 1f, 3f), Topple.TopY(tower, null) + Topple.DropHeight.Value + 1f, container.transform.position.z);
                v = new Vector2(-side * Mathf.Clamp(Mathf.Abs(m.Vx), 1.5f, 4f), -Mathf.Clamp(Mathf.Abs(m.Vy) * 0.5f, 2f, 6f));
            }

            string pack = StateReader.F(gpc, "_brickPack") as string;
            var brick = new Brick(m.Res, pack, container);
            float rot = m.Rot;
            float asked = Time.time;
            Action<WorldObject> onInit = null;
            onInit = wo =>
            {
                brick.init -= onInit;
                try
                {
                    // по сети спавн идёт через хост: досчитываем полёт за это время, чтобы блок не «висел» на краю
                    float dt = Mathf.Clamp(Time.time - asked, 0f, 0.5f);
                    var gr = Physics2D.gravity;
                    var p2 = pos + new Vector3(v.x * dt + 0.5f * gr.x * dt * dt, v.y * dt + 0.5f * gr.y * dt * dt, 0f);
                    Arrived(brick, to, from, tower, container, p2, v + gr * dt, rot + av * dt, av, m.Hops);
                    ArrivedExtras(brick, to, gpc, m.Extra, m.Scale);
                }
                catch (Exception e) { Plugin.Log.LogWarning("[topple] arrive: " + e.Message); }
            };
            brick.init += onInit;
            if (_request == null)
                _request = AccessTools.Method(typeof(AbstractGamePlayController), "_OnWorldObjectRequest",
                    new[] { typeof(WorldObject), typeof(string), typeof(Vector3), typeof(int), typeof(int) });
            _request.Invoke(gpc, new object[] { brick, m.Res, pos, container.layer, -1 });
        }

        /// <summary>0.21: размер (LARGE) и особый блок (бочка, машина) переходят вместе с блоком.</summary>
        private static void ArrivedExtras(Brick brick, AbstractGameController to, object gpc, string extra, float scale)
        {
            try
            {
                if (scale > 1.01f) brick.scale = scale; // NetworkScaleSyncer разошлёт размер остальным
                if (string.IsNullOrEmpty(extra)) return;
                var parts = extra.Split('|');
                bool inert = parts.Length > 1 && parts[1] == "S";
                if (parts[0] == "barrel") Barrel.RegisterArrived(brick, gpc, inert);
                else
                {
                    Cannon.Machine mm;
                    if (Cannon.FromNetName(parts[0], out mm)) Cannon.RegisterArrived(brick, gpc, mm, inert);
                }
            }
            catch (Exception e) { Plugin.Log.LogWarning("[topple] arrive extras: " + e.Message); }
        }

        private static void Arrived(Brick brick, AbstractGameController to, AbstractGameController from, Tower tower, GameObject container,
                                    Vector3 pos, Vector2 v, float rot, float av, int hops)
        {
            if (brick.gameObject == null) return;
            brick.gameWorldTransform = container.transform;
            brick.SetTag("undefined");
            brick.MakePhysical();
            brick.globalPosition = pos;
            var rb = brick.gameObject.GetComponent<Rigidbody2D>();
            if (rb != null)
            {
                rb.position = pos;
                rb.rotation = rot;
                rb.velocity = v;
                rb.angularVelocity = av;
                rb.WakeUp();
            }
            else brick.gameObject.transform.rotation = Quaternion.Euler(0f, 0f, rot);
            tower.AddTowerPart(brick);
            NetSync.KeepVelocity(brick, v, av); // онлайн: объект блока подменяется после появления — скорость вернуть
            Topple.Arrived(brick, from, to, hops);
        }
    }
}
