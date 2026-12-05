using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// «Машины» на месте блоков (пушка с 0.16, 2×4 — с 0.18, фугасная пушка, КАЗ и помехи — с 0.19).
    ///
    /// Пушка 2×4: раз в Interval секунд стреляет ядром (⌀1) в сторону дула (локальный «верх» блока), отдача
    /// раскачивает башню. Светлое заклинание PUR_CANNON, клавиша Insert, очень редко сама — сразу у всех.
    ///
    /// Фугасная пушка 2×4 (оливковая, с полосой «опасно»): стреляет фугасами — снаряд взрывается при первом
    /// касании, как бочка (поменьше). Появляется только с удачей: выданная пушка становится фугасной с шансом
    /// HeLuck × (удача − 1); без удачи — невероятно редко сама (HeRandomChance, у всех).
    ///
    /// КАЗ 3×2 (комплекс активной защиты): с 0.19.1 стреляет ракетами-перехватчиками по вражеским снарядам
    /// (ядра и фугасы, прилетевшие от соседа), вошедшим в сектор KazAngle (55°) радиусом KazRadius в сторону тарелки
    /// (локальный «верх» блока); между пусками KazCooldown. Сектор виден. От взрыва (фугас, бочка) КАЗ не взрывается,
    /// а выходит из строя (темнеет, сектор гаснет). Светлое заклинание PUR_KAZ, клавиша Home.
    ///
    /// Помехи (тёмное PUR_EMP): у цели на EmpSeconds пушки не стреляют и КАЗ не перехватывает.
    ///
    /// Устройство как у бочки: блок BRICK_O, коллайдер меняется по центру опоры, своя картинка поверх; видна
    /// заранее в окне «следующий блок» (Barrel.Decide, NextPreview). Окаменение — каменный блок, не работает;
    /// лёд — голубеет; лиана видна. Взрыв бочки или фугаса рядом подрывает машину (не окаменевшую).
    /// Ядро/фугас вылетает за край экрана — перелетает к соседу. Только локальная игра.
    /// </summary>
    internal static class Cannon
    {
        internal enum Machine { Cannon, He, Kaz }

        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<float> Interval;
        internal static ConfigEntry<float> BallSpeed;
        internal static ConfigEntry<float> BallSize;
        internal static ConfigEntry<bool> BallPortal;
        internal static ConfigEntry<bool> Explosive;
        internal static ConfigEntry<float> Recoil;
        internal static ConfigEntry<float> RandomChance;
        internal static ConfigEntry<string> Key;
        internal static ConfigEntry<float> HeLuck;
        internal static ConfigEntry<float> HeRandomChance;
        internal static ConfigEntry<float> HePower;
        internal static ConfigEntry<string> HeKey;
        internal static ConfigEntry<float> KazRadius;
        internal static ConfigEntry<float> KazCooldown;
        internal static ConfigEntry<float> KazAngle;
        internal static ConfigEntry<float> KazMissileSpeed;
        internal static ConfigEntry<string> KazKey;
        internal static ConfigEntry<float> EmpSeconds;
        internal static ConfigEntry<bool> MachineMode;
        internal static ConfigEntry<int> MachineEvery;
        internal static ConfigEntry<string> ModeKey;
        internal static bool RemoteMode;   // режим машин включён у друга (по сети) — тогда и у нас

        private class Info
        {
            public Brick Brick;
            public object Lgpc;
            public Machine Type;
            public GameObject Art;
            public GameObject Go;          // объект блока, который превращали
            public readonly HashSet<int> Boxes = new HashSet<int>();
            public SpriteRenderer ArtR;
            public GameObject Zone;          // КАЗ: круг зоны
            public SpriteRenderer ZoneR;
            public float ZoneFlash;
            public bool Converted;
            public float BoomAt = -1f;     // задета взрывом — взорвётся
            public float NextShot = -1f;   // считается с момента, когда пушка встала (стала физической)
            public float NextReady;        // КАЗ: готов к перехвату
            public readonly HashSet<int> Original = new HashSet<int>();
            public readonly HashSet<int> Squeezed = new HashSet<int>();
            public bool Inert, Iced, Remote;
            public bool Broken;            // КАЗ: выведен из строя взрывом
            public bool NetJam, NetBroken, NetInert, NetIced; // машина друга: состояние у хозяина (NetSync kind 10)
        }

        private class Ball
        {
            public GameObject Go;
            public float Until;
            public AbstractGameController Owner;    // в чьём мире сейчас
            public AbstractGameController Shooter;  // чья пушка выстрелила
            public bool He;
            public float ArmedAt;
            public ShellHit Hit;
            public bool Targeted;                   // по нему уже летит перехватчик
            public int NetId;                       // номер для экрана друга (0.20)
            public float NextSync;
            public float Size;
            public float Power = 1f;                // фугас: множитель взрыва (большая пушка — сильнее)
        }

        private class Missile { public GameObject Go; public Ball Target; public float Until; public Vector2 Dir; public AbstractGameController Owner; public int NetId; public float NextSync; }

        /// <summary>Снаряд друга на моём экране (0.20): его мир симулирует друг, мы только рисуем по его сообщениям (Kind 5).</summary>
        private class Ghost { public GameObject Go; public string Type; public Vector3 Target; public Vector2 V; public float Last; public AbstractGameController World; }
        private static readonly Dictionary<long, Ghost> Ghosts = new Dictionary<long, Ghost>();
        private static readonly HashSet<int> SentLive = new HashSet<int>();
        private static readonly HashSet<int> PuffIds = new HashSet<int>();
        private static readonly Dictionary<int, AbstractGameController> SentWorld = new Dictionary<int, AbstractGameController>();
        private static readonly Dictionary<int, Vector3> SentPos = new Dictionary<int, Vector3>();
        private static int _netSeq;

        private static readonly List<Info> All = new List<Info>();
        private static readonly List<Ball> Balls = new List<Ball>();
        private static readonly List<Missile> Missiles = new List<Missile>();
        private static readonly Dictionary<string, List<Machine>> Queue = new Dictionary<string, List<Machine>>();
        private static readonly Dictionary<string, float> Jammed = new Dictionary<string, float>(); // slot → до какого времени помехи
        private static readonly System.Random Rng = new System.Random();
        private static readonly Dictionary<string, Sprite> Sprites = new Dictionary<string, Sprite>();
        private static Material _mat;
        private static readonly Dictionary<string, KeyCode> Keys = new Dictionary<string, KeyCode>();
        private static readonly Dictionary<string, string> KeyTexts = new Dictionary<string, string>();
        private static int _spawned, _shots, _ported, _booms, _intercepts, _jams, _launches, _broken, _healed;
        private static string _note;

        public static void Bind(ConfigFile cfg)
        {
            Enabled = cfg.Bind("Cannon", "Enabled", true, "Пушки 2×4, фугасные пушки и КАЗ (только локальная игра).");
            Interval = cfg.Bind("Cannon", "Interval", 30f, "Раз во сколько секунд стреляет (первый выстрел — через столько же после установки).");
            BallSpeed = cfg.Bind("Cannon", "BallSpeed", 15f, "Скорость ядра.");
            BallSize = cfg.Bind("Cannon", "BallSize", 1f, "Диаметр ядра (клеток).");
            if (Mathf.Abs(BallSize.Value - 0.5f) < 0.001f) BallSize.Value = 1f; // старое значение по умолчанию
            Recoil = cfg.Bind("Cannon", "Recoil", 2.5f, "Отдача: на сколько меняется скорость пушки при выстреле.");
            BallPortal = cfg.Bind("Cannon", "BallPortal", true, "Ядро, вылетевшее за край экрана, перелетает к соседу (как блоки в «портале»).");
            Explosive = cfg.Bind("Cannon", "Explosive", true, "Пушка и КАЗ взрываются, если рядом взорвалась бочка или фугас (окаменевшие — нет).");
            RandomChance = cfg.Bind("Cannon", "RandomChance", 0.003f, "Шанс на каждый новый блок, что пушка появится сама — сразу у всех (0.003 ≈ раз в 330 блоков).");
            Key = cfg.Bind("Cannon", "Key", "Insert", "Клавиша: следующим блоком у всех будет пушка. Off — без клавиши. (F1–F9 заняты.)");
            HeLuck = cfg.Bind("Cannon", "HeLuck", 0.5f, "Шанс, что выданная пушка окажется фугасной: HeLuck × (удача − 1), не больше 0.75. При удаче 1 — ноль.");
            HeRandomChance = cfg.Bind("Cannon", "HeRandomChance", 0.0004f, "Невероятно редкий шанс на новый блок: фугасная пушка сама, сразу у всех (без удачи).");
            HePower = cfg.Bind("Cannon", "HePower", 0.8f, "Сила и радиус взрыва фугаса относительно бочки.");
            HeKey = cfg.Bind("Cannon", "HeKey", "PageUp", "Клавиша: следующим блоком у всех — фугасная пушка. Off — без клавиши.");
            KazRadius = cfg.Bind("Cannon", "KazRadius", 10f, "КАЗ: дальность сектора перехвата (клеток).");
            if (Mathf.Abs(KazRadius.Value - 5f) < 0.001f || Mathf.Abs(KazRadius.Value - 6f) < 0.001f) KazRadius.Value = 10f; // 0.20: 6 → 10
            KazCooldown = cfg.Bind("Cannon", "KazCooldown", 1.2f, "КАЗ: секунд между пусками перехватчиков.");
            KazAngle = cfg.Bind("Cannon", "KazAngle", 55f, "КАЗ: ширина сектора (градусов) в сторону тарелки.");
            KazMissileSpeed = cfg.Bind("Cannon", "KazMissileSpeed", 26f, "КАЗ: скорость ракеты-перехватчика.");
            KazKey = cfg.Bind("Cannon", "KazKey", "Home", "Клавиша: следующим блоком у всех — КАЗ. Off — без клавиши.");
            EmpSeconds = cfg.Bind("Cannon", "EmpSeconds", 25f, "Тёмное «Помехи»: сколько секунд у цели не работают пушки и КАЗ.");
            MachineMode = cfg.Bind("Machines", "Mode", false, "Режим «Машины» (с 0.19.4): выживание с машинами — пушки, фугасные, КАЗ, «Помехи». В остальных режимах (и в выживании, когда выключено) машины не выпадают; клавиши Insert/PageUp/Home работают всегда (для проверки).");
            MachineEvery = cfg.Bind("Machines", "Every", 7, "В режиме «Машины»: каждый какой блок игрока — случайная машина (пушка или КАЗ; пушка с удачей — фугасная). 0 — только заклинания и случайно.");
            ModeKey = cfg.Bind("Machines", "Key", "End", "Клавиша: включить/выключить режим «Машины». Off — без клавиши. Ещё есть кнопка в меню (вверху справа).");
        }

        // ---------------- очередь ----------------

        public static bool Is(Brick b) { return Find(b) != null; }

        /// <summary>Тип машины для блока (null — не машина).</summary>
        public static Machine? TypeOf(Brick b) { var it = Find(b); return it != null ? (Machine?)it.Type : null; }

        private static Info Find(Brick b)
        {
            if (b == null) return null;
            foreach (var x in All) if (ReferenceEquals(x.Brick, b)) return x;
            return null;
        }

        public static void Give(string slot, int n = 1, Machine m = Machine.Cannon)
        {
            if (slot == null) return;
            List<Machine> q;
            if (!Queue.TryGetValue(slot, out q)) Queue[slot] = q = new List<Machine>();
            for (int i = 0; i < n; i++) q.Add(m);
        }

        public static void GiveAll(string why, Machine m = Machine.Cannon, bool remoteToo = false)
        {
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (g.finished) continue;
                if (g is LocalGameController) Give(Plugin.GameSlotId(g), 1, m);
                else if (remoteToo) NetSync.SpellTo(g, "machine:" + NetName(m)); // друг по сети ставит у себя
            }
            Toast.Show(Title(m, true) + " всем! " + why, new Color(1f, 0.8f, 0.3f));
            Events.Add("cannon", null, Title(m, false) + " всем: " + why);
        }

        internal static string Title(Machine m, bool plural)
        {
            switch (m)
            {
                case Machine.He: return plural ? "Фугасные пушки" : "фугасная пушка";
                case Machine.Kaz: return plural ? "КАЗ" : "КАЗ";
                default: return plural ? "Пушки" : "пушка";
            }
        }

        /// <summary>Режим «Машины» идёт сейчас: включён (у нас или у друга) и это выживание.</summary>
        internal static bool Active
        {
            get
            {
                if (Enabled == null || !Enabled.Value) return false;
                if (!(MachineMode.Value || RemoteMode)) return false;
                return Bot.PurBot.KindOf(Plugin.CurrentMode) == Bot.GameKind.Survival;
            }
        }

        internal static void SetMode(bool on, bool fromNet)
        {
            if (fromNet) { if (RemoteMode != on) { RemoteMode = on; Toast.Show("Друг " + (on ? "включил" : "выключил") + " режим «Машины»", new Color(1f, 0.8f, 0.3f)); } return; }
            MachineMode.Value = on;
            Toast.Show("Режим «Машины»: " + (on ? "ВКЛ — выживание с машинами" : "ВЫКЛ"), new Color(1f, 0.8f, 0.3f));
            NetSync.SendMode();
        }

        private static readonly Dictionary<string, int> SpawnCount = new Dictionary<string, int>();

        /// <summary>Новый блок игрока (Barrel.SpawnPostfix): в режиме «Машины» — каждый MachineEvery-й выдаёт машину.</summary>
        internal static void OnSpawn(string slot)
        {
            if (slot == null || !Active || !NetSync.Allowed || MachineEvery.Value <= 0) return;
            int n;
            SpawnCount.TryGetValue(slot, out n);
            SpawnCount[slot] = ++n;
            if (n % MachineEvery.Value != 0 || Queued(slot) > 0) return;
            Give(slot, 1, Rng.NextDouble() < 0.55 ? Machine.Cannon : Machine.Kaz);
        }

        /// <summary>Редкие шансы на каждый новый блок: пушка у всех; ещё реже — фугасная у всех. Только в режиме «Машины».</summary>
        public static void MaybeGiveAll()
        {
            if (!Active || !NetSync.Allowed) return;
            if (Rng.NextDouble() < HeRandomChance.Value) { GiveAll("(невероятно редко)", Machine.He); return; }
            if (Rng.NextDouble() < RandomChance.Value) GiveAll("(случайно)");
        }

        public static int Queued(string slot)
        {
            List<Machine> q;
            return slot != null && Queue.TryGetValue(slot, out q) ? q.Count : 0;
        }

        /// <summary>Следующая машина из очереди игрока. Обычная пушка с удачей может стать фугасной.</summary>
        public static bool Take(string slot, out Machine m)
        {
            m = Machine.Cannon;
            List<Machine> q;
            if (Enabled == null || !Enabled.Value || slot == null || !Queue.TryGetValue(slot, out q) || q.Count == 0) return false;
            m = q[0];
            q.RemoveAt(0);
            if (q.Count == 0) Queue.Remove(slot);
            if (m == Machine.Cannon)
            {
                float luck = 1f;
                try { luck = Luck.Get(slot); } catch { }
                float p = Mathf.Clamp(HeLuck.Value * (luck - 1f), 0f, 0.75f);
                if (p > 0f && Rng.NextDouble() < p)
                {
                    m = Machine.He;
                    Toast.Show("Удача: пушка будет фугасной!", new Color(1f, 0.85f, 0.3f));
                }
            }
            return true;
        }

        public static void Register(Brick b, object lgpc, Machine m)
        {
            var it = new Info { Brick = b, Lgpc = lgpc, Type = m };
            All.Add(it);
            _spawned++;
            try { if (b.hasGameObject && b.gameObject != null) Convert(it); } catch (Exception e) { _note = "convert: " + e.Message; }
            Events.Add("cannon", StateReader.F(lgpc, "_gameControllerId") as string, "spawn " + m);
        }

        /// <summary>Машина друга (по сети): только картинка и форма; работает у её хозяина.</summary>
        public static void RegisterRemote(Brick b, Machine m)
        {
            if (b == null || Is(b)) return;
            var it = new Info { Brick = b, Remote = true, Type = m };
            All.Add(it);
            try { if (b.hasGameObject && b.gameObject != null) Convert(it); } catch (Exception e) { _note = "remote: " + e.Message; }
        }

        /// <summary>Машина прилетела к моему игроку по сети (портал): теперь это моя машина.</summary>
        public static void RegisterArrived(Brick b, object lgpc, Machine m, bool inert)
        {
            if (b == null || Is(b)) return;
            Register(b, lgpc, m);
            var it = Find(b);
            if (it != null && inert) it.NetInert = true;
            NetSync.MarkBrick(b, NetName(m));
        }

        /// <summary>Состояние моих машин для друга (kind 10): J — помехи, B — сломан, S — окаменела, I — лёд.</summary>
        internal static void CollectStatus(List<KeyValuePair<Brick, string>> res)
        {
            float now = Time.time;
            foreach (var it in All)
            {
                if (it.Remote || !it.Converted) continue;
                var owner = OwnerGame(it.Brick);
                string f = (IsJammed(owner, now) ? "J" : "") + (it.Broken ? "B" : "") + (it.Inert ? "S" : "") + (it.Iced ? "I" : "");
                res.Add(new KeyValuePair<Brick, string>(it.Brick, f));
            }
        }

        /// <summary>Состояние машины друга (kind 10).</summary>
        internal static bool ApplyStatus(Brick b, string flags)
        {
            var it = Find(b);
            if (it == null || !it.Remote) return false;
            it.NetJam = flags.IndexOf('J') >= 0;
            it.NetBroken = flags.IndexOf('B') >= 0;
            it.NetInert = flags.IndexOf('S') >= 0;
            it.NetIced = flags.IndexOf('I') >= 0;
            return true;
        }

        /// <summary>Чем стала машина/бочка для передачи по порталу: "barrel", "cannon", "cannon_he", "kaz" или null.</summary>
        internal static string SpecialOf(Brick b, out bool inert)
        {
            inert = false;
            var it = Find(b);
            if (it != null) { inert = it.Inert; return NetName(it.Type); }
            return Barrel.SpecialOf(b, out inert);
        }

        internal static string NetName(Machine m) { return m == Machine.He ? "cannon_he" : m == Machine.Kaz ? "kaz" : "cannon"; }

        internal static bool FromNetName(string s, out Machine m)
        {
            m = Machine.Cannon;
            if (s == "cannon") return true;
            if (s == "cannon_he") { m = Machine.He; return true; }
            if (s == "kaz") { m = Machine.Kaz; return true; }
            return false;
        }

        internal static Sprite BallSpriteFor(float d) { return BallSprite(d); }

        public static void OnHide(Brick b)
        {
            for (int i = All.Count - 1; i >= 0; i--)
                if (ReferenceEquals(All[i].Brick, b)) { DestroyArt(All[i]); All.RemoveAt(i); }
        }

        private static void DestroyArt(Info it)
        {
            try { if (it.Art != null) UnityEngine.Object.Destroy(it.Art); } catch { }
            try { if (it.Zone != null) UnityEngine.Object.Destroy(it.Zone); } catch { }
            it.Art = null; it.ArtR = null; it.Zone = null; it.ZoneR = null;
        }

        /// <summary>Есть ли машины в матче (для выпадения «Помех»).</summary>
        internal static bool AnyMachines { get { return All.Count > 0 || Queue.Count > 0; } }

        // ---------------- помехи ----------------

        public static void Jam(string slot, float seconds)
        {
            if (slot == null) return;
            float until = Time.time + Mathf.Max(1f, seconds);
            float cur;
            if (!Jammed.TryGetValue(slot, out cur) || cur < until) Jammed[slot] = until;
            _jams++;
        }

        private static bool IsJammed(AbstractGameController g, float now)
        {
            if (g == null) return false;
            float until;
            return Jammed.TryGetValue(Plugin.GameSlotId(g), out until) && now < until;
        }

        // ---------------- превращение O → машина ----------------

        private static Vector2 SizeOf(Machine m) { return m == Machine.Kaz ? new Vector2(3f, 2f) : new Vector2(2f, 4f); }

        private static void Convert(Info it)
        {
            var go = it.Brick.gameObject;
            it.Go = go;
            ResizeBoxes(it);
            foreach (var r in go.GetComponentsInChildren<Renderer>(true)) it.Original.Add(r.GetInstanceID());
            MakeArt(it);
            it.Converted = true;
            Hide(it);
            Plugin.Log.LogInfo("[machine] " + it.Type + (it.Remote ? " (сеть)" : "") + " готова: слой " + go.layer + ", рендеров " + it.Original.Count);
            try
            {
                if (it.Lgpc != null && ReferenceEquals(StateReader.F(it.Lgpc, "_currentBrick"), it.Brick))
                {
                    var guide = StateReader.F(it.Lgpc, "_brickGuide") as BrickGuide;
                    if (guide != null) guide.SetBrick(it.Brick);
                }
            }
            catch { }
        }

        /// <summary>2×2 → размер машины, по центру опоры блока (вращение и прицел без сдвига). Каждый коллайдер — один раз;
        /// новые (игра пересоздала картинку/коллайдеры блока) — тоже.</summary>
        private static bool ResizeBoxes(Info it)
        {
            var size = SizeOf(it.Type);
            bool any = false;
            foreach (var box in it.Go.GetComponentsInChildren<BoxCollider2D>(true))
            {
                if (box.isTrigger || !it.Boxes.Add(box.GetInstanceID())) continue;
                box.size = box.size + (size - new Vector2(2f, 2f));
                any = true;
            }
            return any;
        }

        /// <summary>Своя картинка (и сектор КАЗ) — детьми блока.</summary>
        private static void MakeArt(Info it)
        {
            var go = it.Go;
            SpriteRenderer src = null;
            foreach (var r in go.GetComponentsInChildren<SpriteRenderer>(true)) { if (it.Art != null && r.gameObject == it.Art) continue; src = r; if (r.gameObject.name == "Graphic") break; }
            var art = new GameObject("PurMachine");
            art.transform.SetParent(go.transform, false);
            art.transform.localPosition = new Vector3(0f, 0f, -0.01f);
            art.layer = src != null ? src.gameObject.layer : go.layer;
            var sr = art.AddComponent<SpriteRenderer>();
            sr.sprite = ArtSprite(it.Type);
            if (Mat() != null) sr.sharedMaterial = Mat();
            if (src != null) { sr.sortingLayerID = src.sortingLayerID; sr.sortingOrder = src.sortingOrder + 1; }
            it.Art = art;
            it.ArtR = sr;
            if (it.Type == Machine.Kaz)
            {
                var z = new GameObject("PurKazZone");
                z.transform.SetParent(go.transform, false);
                z.transform.localPosition = new Vector3(0f, 0f, 0.02f);
                z.layer = art.layer;
                var zr = z.AddComponent<SpriteRenderer>();
                zr.sprite = ZoneSprite();
                if (Mat() != null) zr.sharedMaterial = Mat();
                zr.sortingLayerID = sr.sortingLayerID;
                zr.sortingOrder = sr.sortingOrder - 2;
                it.Zone = z;
                it.ZoneR = zr;
                ScaleZone(it);
            }
        }

        /// <summary>Каждый кадр: игра (онлайн — NetworkBrick: UpdateGraphic, пересоздание картинки) может снести детей блока
        /// или подменить объект. Тогда картинку/сектор — заново, новые коллайдеры — под размер машины.
        /// В 0.19.2 у своих машин в онлайне картинка пропадала, а у машин друга (их превращаем позже) — нет.</summary>
        private static void Ensure(Info it)
        {
            var go = it.Brick.gameObject;
            if (go == null) return;
            if (go != it.Go)
            {
                it.Go = go;
                it.Boxes.Clear(); it.Original.Clear(); it.Squeezed.Clear();
                foreach (var r in go.GetComponentsInChildren<Renderer>(true)) it.Original.Add(r.GetInstanceID());
                DestroyArt(it);
                _healed++;
                Plugin.Log.LogInfo("[machine] " + it.Type + ": блок сменил объект — превращаю заново");
            }
            if (ResizeBoxes(it))
            {
                foreach (var r in go.GetComponentsInChildren<Renderer>(true)) if (it.Art == null || r.gameObject != it.Art) if (it.Zone == null || r.gameObject != it.Zone) it.Original.Add(r.GetInstanceID());
            }
            if (it.Inert) return;
            bool lost = it.Art == null || it.Art.transform.parent != go.transform || (it.Type == Machine.Kaz && it.Zone == null && !it.Broken);
            if (lost)
            {
                DestroyArt(it);
                MakeArt(it);
                _healed++;
                Plugin.Log.LogInfo("[machine] " + it.Type + (it.Remote ? " (сеть)" : "") + ": картинка пропала — нарисовал заново");
            }
            if (!it.Art.activeSelf) it.Art.SetActive(true);
            if (it.ArtR != null && !it.ArtR.enabled) it.ArtR.enabled = true;
        }

        private static void ScaleZone(Info it)
        {
            if (it.Zone == null) return;
            // спрайт зоны — 1 единица в поперечнике; диаметр 2R в мире, с поправкой на масштаб блока
            var ls = it.Brick.gameObject.transform.lossyScale;
            float d = 2f * Mathf.Max(0.5f, KazRadius.Value);
            it.Zone.transform.localScale = new Vector3(d / Mathf.Max(0.001f, Mathf.Abs(ls.x)), d / Mathf.Max(0.001f, Mathf.Abs(ls.y)), 1f);
        }

        /// <summary>Как у бочки: картинку O прятать, детали заклинаний (лиана) показывать, растянув под размер машины;
        /// окаменевшая машина показывает каменную картинку игры, растянутую так же.</summary>
        private static void Hide(Info it)
        {
            var b = it.Brick;
            var go = b.gameObject;
            if (go == null) return;
            GameObject graphic = null;
            try { graphic = b.graphic; } catch { }
            bool ivy = false;
            try { ivy = b.HasModifier<IvyBrickModifier>() || b.HasModifier<IvyChildBrickModifier>(); } catch { }
            var k = SizeOf(it.Type) / 2f;
            foreach (var r in go.GetComponentsInChildren<Renderer>(true))
            {
                if (r is ParticleSystemRenderer) continue;
                if (it.Art != null && r.gameObject == it.Art) continue;
                if (it.Zone != null && r.gameObject == it.Zone) continue;
                bool isGraphic = graphic != null && r.gameObject == graphic;
                if (it.Original.Contains(r.GetInstanceID())) { if (r.enabled) r.enabled = false; continue; }
                if (isGraphic ? !it.Inert : !(ivy || it.Inert)) { if (r.enabled) r.enabled = false; continue; }
                if (isGraphic && !r.enabled) r.enabled = true;
                if (it.ArtR != null && r.sortingLayerID == it.ArtR.sortingLayerID && r.sortingOrder <= it.ArtR.sortingOrder) r.sortingOrder = it.ArtR.sortingOrder + 1;
                var top = r.transform;
                while (top.parent != null && top.parent != go.transform) top = top.parent;
                if (top.parent == go.transform && top.gameObject != it.Art && top.gameObject != it.Zone && it.Squeezed.Add(top.GetInstanceID()))
                {
                    var sc = top.localScale; var lp = top.localPosition;
                    top.localScale = new Vector3(sc.x * k.x, sc.y * k.y, sc.z);
                    top.localPosition = new Vector3(lp.x * k.x, lp.y * k.y, lp.z);
                }
            }
        }

        private static void CheckModifiers(Info it)
        {
            bool petrified = false, iced = false;
            try { petrified = it.Brick.HasModifier<PetrifyBrickModifier>(); iced = it.Brick.HasModifier<IceBrickModifier>(); } catch { }
            petrified |= it.NetInert;
            iced |= it.NetIced;
            if (petrified && !it.Inert)
            {
                it.Inert = true;
                DestroyArt(it);
                Events.Add("cannon", null, Title(it.Type, false) + ": окаменела");
            }
            it.Iced = iced;
        }

        // ---------------- каждый кадр ----------------

        private static bool KeyDown(string id, ConfigEntry<string> cfg)
        {
            string txt;
            KeyCode kc;
            if (!KeyTexts.TryGetValue(id, out txt) || txt != cfg.Value)
            {
                KeyTexts[id] = cfg.Value;
                kc = KeyCode.None;
                if (!string.IsNullOrEmpty(cfg.Value) && !cfg.Value.Equals("Off", StringComparison.OrdinalIgnoreCase))
                    try { kc = (KeyCode)Enum.Parse(typeof(KeyCode), cfg.Value.Trim(), true); } catch { kc = KeyCode.None; }
                Keys[id] = kc;
            }
            kc = Keys[id];
            return kc != KeyCode.None && Input.GetKeyDown(kc);
        }

        public static void Update()
        {
            if (Enabled == null) return;
            bool games = Plugin.SeenGames.Count > 0;
            if (KeyDown("cannon", Key) && games) GiveAll("(клавиша)", Machine.Cannon, true);
            if (KeyDown("he", HeKey) && games) GiveAll("(клавиша)", Machine.He, true);
            if (KeyDown("kaz", KazKey) && games) GiveAll("(клавиша)", Machine.Kaz, true);
            if (KeyDown("mode", ModeKey)) SetMode(!MachineMode.Value, false);
            if (!games) { Queue.Clear(); All.Clear(); Jammed.Clear(); ClearBalls(); SpawnCount.Clear(); return; }

            float now = Time.time;
            for (int i = All.Count - 1; i >= 0; i--)
            {
                var it = All[i];
                bool alive = false;
                try { alive = it.Brick != null && !it.Brick.dead && it.Brick.hasGameObject && it.Brick.gameObject != null; } catch { }
                if (!alive) { DestroyArt(it); All.RemoveAt(i); continue; }
                if (it.BoomAt >= 0f && now >= it.BoomAt)
                {
                    All.RemoveAt(i);
                    _booms++;
                    DestroyArt(it);
                    try { Barrel.ExplodeBrick(it.Brick, it.Lgpc, Title(it.Type, false), 1f); } catch (Exception e) { _note = "boom: " + e.Message; }
                    continue;
                }
                if (!it.Converted) { try { Convert(it); } catch (Exception e) { _note = "convert: " + e.Message; } continue; }
                CheckModifiers(it);
                if (it.Inert) continue;
                if (it.Broken || it.NetBroken) { it.Broken = true; Tint(it, now, false); continue; }
                if (it.Zone != null) ScaleZone(it); // падающий блок «дорастает» — зона должна оставаться того же размера
                var owner = OwnerGame(it.Brick);
                bool jammed = IsJammed(owner, now) || it.NetJam;
                Tint(it, now, jammed);
                if (it.Remote) continue;
                bool physical = false;
                try { physical = it.Brick.physical; } catch { }
                if (!physical) continue;
                if (it.Type == Machine.Kaz) { if (!jammed) Guard(it, owner, now); continue; }
                if (it.NextShot < 0f) it.NextShot = now + Mathf.Max(3f, Interval.Value);
                if (jammed) { it.NextShot = Mathf.Max(it.NextShot, now + 2.5f); continue; } // помехи: фитиль не горит
                if (it.NextShot - now <= 0f)
                {
                    it.NextShot = now + Mathf.Max(3f, Interval.Value);
                    try { Fire(it, owner); } catch (Exception e) { _note = "fire: " + e.Message; }
                }
            }
            for (int i = Balls.Count - 1; i >= 0; i--)
            {
                var b = Balls[i];
                bool gone = b.Go == null || now > b.Until;
                if (!gone && b.He)
                {
                    if (b.Hit != null && b.Hit.Hit && now >= b.ArmedAt)
                    {
                        var p = b.Go.transform.position;
                        int layer = b.Go.layer;
                        UnityEngine.Object.Destroy(b.Go);
                        Balls.RemoveAt(i);
                        try { Barrel.Blast(p, layer, HePower.Value * b.Power, HePower.Value * Mathf.Sqrt(b.Power), null, b.Owner != null ? b.Owner.id : null, b.Power > 1.1f ? "большой фугас" : "фугас"); } catch (Exception e) { _note = "he: " + e.Message; }
                        continue;
                    }
                    var rb = b.Go.GetComponent<Rigidbody2D>();
                    if (rb != null && rb.velocity.sqrMagnitude > 0.5f)
                        b.Go.transform.rotation = Quaternion.Euler(0f, 0f, Mathf.Atan2(rb.velocity.y, rb.velocity.x) * Mathf.Rad2Deg - 90f);
                }
                if (!gone && BallPortal.Value) try { Portal(b); } catch (Exception e) { _note = "portal: " + e.Message; }
                if (b.Go == null) gone = true;
                if (!gone)
                {
                    var cam = b.Owner != null ? b.Owner.zoomableCamera : null;
                    var p = b.Go.transform.position;
                    if (cam != null && (p.y < cam.bottomEdge - 1f || p.x < cam.leftEdge - 3f || p.x > cam.rightEdge + 3f)) gone = true;
                }
                if (gone) { if (b.Go != null) UnityEngine.Object.Destroy(b.Go); Balls.RemoveAt(i); }
            }
            try { FlyMissiles(now); } catch (Exception e) { _note = "missile: " + e.Message; }
            try { SyncOut(now); } catch (Exception e) { _note = "sync: " + e.Message; }
            try { UpdateGhosts(); } catch (Exception e) { _note = "ghost: " + e.Message; }
        }

        /// <summary>Цвет картинки: фитиль перед выстрелом, лёд, помехи (серо-синее мерцание); зона КАЗ.</summary>
        private static void Tint(Info it, float now, bool jammed)
        {
            Color c = it.Iced ? new Color(0.62f, 0.86f, 1f, 1f) : Color.white;
            if (jammed) c = Mathf.Repeat(now * 9f, 1f) < 0.5f ? new Color(0.55f, 0.6f, 0.75f) : new Color(0.8f, 0.9f, 1f);
            else if (it.Type != Machine.Kaz && it.NextShot > 0f)
            {
                float left = it.NextShot - now;
                if (left < 2f && Mathf.Repeat(now * (left < 0.7f ? 12f : 5f), 1f) < 0.5f) c = new Color(1f, 0.7f, 0.55f);
            }
            if (it.Broken)
            {
                // выведен из строя: тёмный, изредка искрит
                c = Mathf.Repeat(now * 1.7f + it.Brick.GetHashCode() * 0.13f, 1f) < 0.06f ? new Color(1f, 0.85f, 0.5f) : new Color(0.38f, 0.38f, 0.42f);
                if (it.ArtR != null) it.ArtR.color = c;
                if (it.Zone != null && it.Zone.activeSelf) it.Zone.SetActive(false);
                return;
            }
            if (it.ArtR != null) it.ArtR.color = c;
            if (it.ZoneR != null)
            {
                Color z = jammed ? new Color(1f, 0.35f, 0.35f, 0.18f + 0.1f * Mathf.Repeat(now * 6f, 1f)) : new Color(0.35f, 1f, 0.6f, 0.35f);
                if (it.ZoneFlash > now) z = new Color(0.6f, 1f, 0.8f, 0.85f);
                else if (!jammed && now < it.NextReady) z.a = 0.18f;
                it.ZoneR.color = z;
            }
        }

        public static void LateUpdate()
        {
            foreach (var it in All) if (it.Converted) { try { Ensure(it); } catch (Exception e) { _note = "ensure: " + e.Message; } try { Sync(it); } catch { } try { Hide(it); } catch { } }
        }

        /// <summary>Слой и порядок отрисовки картинки — как у самого блока, каждый кадр. Игра меняет блоку слой
        /// после появления (онлайн, головоломка, перенос к соседу) — со старым слоем камера игрока картинку
        /// не рисовала, и машины были невидимы (0.19.1).</summary>
        private static void Sync(Info it)
        {
            var go = it.Brick.gameObject;
            if (go == null) return;
            GameObject graphic = null;
            try { graphic = it.Brick.graphic; } catch { }
            SpriteRenderer src = graphic != null ? graphic.GetComponentInChildren<SpriteRenderer>(true) : null;
            int layer = graphic != null ? graphic.layer : go.layer;
            if (layer == 0 && go.layer != 0) layer = go.layer;
            if (it.Art != null)
            {
                if (it.Art.layer != layer) it.Art.layer = layer;
                if (src != null && it.ArtR != null && src != it.ArtR)
                {
                    if (it.ArtR.sortingLayerID != src.sortingLayerID) it.ArtR.sortingLayerID = src.sortingLayerID;
                    if (it.ArtR.sortingOrder < src.sortingOrder + 1) it.ArtR.sortingOrder = src.sortingOrder + 1;
                }
            }
            if (it.Zone != null)
            {
                if (it.Zone.layer != layer) it.Zone.layer = layer;
                if (it.ZoneR != null && it.ArtR != null) { it.ZoneR.sortingLayerID = it.ArtR.sortingLayerID; it.ZoneR.sortingOrder = it.ArtR.sortingOrder - 2; }
            }
        }

        private static void ClearBalls()
        {
            foreach (var b in Balls) if (b.Go != null) UnityEngine.Object.Destroy(b.Go);
            Balls.Clear();
            foreach (var m in Missiles) if (m.Go != null) UnityEngine.Object.Destroy(m.Go);
            Missiles.Clear();
            foreach (var g in Ghosts.Values) if (g.Go != null) UnityEngine.Object.Destroy(g.Go);
            Ghosts.Clear();
            SentLive.Clear(); PuffIds.Clear(); SentWorld.Clear(); SentPos.Clear();
        }

        // ---------------- выстрел ----------------

        private static void Fire(Info it, AbstractGameController owner)
        {
            var go = it.Brick.gameObject;
            var rb = go.GetComponent<Rigidbody2D>();
            Vector2 dir = go.transform.up;
            bool he = it.Type == Machine.He;
            float sc = Barrel.ScaleOf(it.Brick); // большая пушка (LARGE): ядро крупнее и тяжелее, отдача и фугас сильнее
            float d = (he ? 0.7f : Mathf.Clamp(BallSize.Value, 0.2f, 1.5f)) * sc;
            Vector3 muzzle = go.transform.TransformPoint(new Vector3(0f, 2f + (he ? 0.75f : 0.55f * d / sc), 0f));
            int layer = it.Art != null ? it.Art.layer : go.layer; // слой, который камера рисует (как у картинки машины)

            var vel = dir * BallSpeed.Value + (rb != null ? rb.velocity : Vector2.zero);
            var brb = SpawnBall(go.transform.parent, layer, muzzle, vel, he, owner, owner, it.ArtR, rb != null ? rb.mass : 1f, rb != null ? rb.gravityScale : 1f, sc);
            if (brb != null) foreach (var bc in go.GetComponentsInChildren<Collider2D>()) Physics2D.IgnoreCollision(brb.GetComponent<Collider2D>(), bc);
            if (brb == null) return;

            // отдача, вспышка, звук
            if (rb != null && !rb.isKinematic) { rb.WakeUp(); rb.velocity -= dir * Recoil.Value * Mathf.Sqrt(sc); rb.angularVelocity += (UnityEngine.Random.value - 0.5f) * 60f; }
            try
            {
                var fx = ResourceManager.instance.InstantiateByName("EXPLOSION_PARTICLE", muzzle, null);
                if (fx != null)
                {
                    fx.transform.localScale = Vector3.one * 0.4f;
                    WBTools.SetLayerRecursively(fx, layer, (WBTools.LayerType)0);
                    UnityEngine.Object.Destroy(fx, 4f);
                }
            }
            catch { }
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", 0.6f, 0f, he ? 1.15f : 1.35f, false, true); } catch { }
            Shake.Start(layer, 0.2f, 0.15f);
            _shots++;
        }

        /// <summary>Ядро/фугас в мире игрока (parent — контейнер блоков этого мира).</summary>
        private static Rigidbody2D SpawnBall(Transform parent, int layer, Vector3 at, Vector2 vel, bool he, AbstractGameController owner, AbstractGameController shooter,
                                             SpriteRenderer like, float baseMass, float gravity, float scale = 1f)
        {
            float d = (he ? 0.7f : Mathf.Clamp(BallSize.Value, 0.2f, 1.5f)) * Mathf.Max(0.5f, scale);
            var ball = new GameObject(he ? "PurShell" : "PurCannonBall");
            ball.layer = layer;
            ball.transform.SetParent(parent, true);
            ball.transform.position = at;
            var ps = parent != null ? parent.lossyScale : Vector3.one;
            ball.transform.localScale = new Vector3(1f / Mathf.Max(0.001f, Mathf.Abs(ps.x)), 1f / Mathf.Max(0.001f, Mathf.Abs(ps.y)), 1f);
            var sr = ball.AddComponent<SpriteRenderer>();
            sr.sprite = he ? ShellSprite() : BallSprite(d);
            if (Mat() != null) sr.sharedMaterial = Mat();
            if (like != null) { sr.sortingLayerID = like.sortingLayerID; sr.sortingOrder = like.sortingOrder + 2; }
            else if (parent != null)
            {
                // нет своей машины в этом мире — порядок как у блоков мира, поверх
                var any = parent.GetComponentInChildren<SpriteRenderer>();
                if (any != null) { sr.sortingLayerID = any.sortingLayerID; sr.sortingOrder = any.sortingOrder + 10; }
            }
            var col = ball.AddComponent<CircleCollider2D>();
            col.radius = d * 0.5f;
            var brb = ball.AddComponent<Rigidbody2D>();
            brb.mass = baseMass * (he ? 0.4f : 0.6f);
            brb.gravityScale = gravity;
            brb.collisionDetectionMode = CollisionDetectionMode2D.Continuous;
            brb.velocity = vel;
            if (he) ball.transform.rotation = Quaternion.Euler(0f, 0f, Mathf.Atan2(vel.y, vel.x) * Mathf.Rad2Deg - 90f);
            if (he && Mathf.Abs(scale - 1f) > 0.01f) ball.transform.localScale *= scale;
            brb.mass *= scale * scale;
            var bl = new Ball { Go = ball, Until = Time.time + 10f, Owner = owner, Shooter = shooter, He = he, ArmedAt = Time.time + 0.08f, Size = d, Power = scale * scale };
            if (he) bl.Hit = ball.AddComponent<ShellHit>();
            Balls.Add(bl);
            return brb;
        }

        /// <summary>Снаряд друга перелетел к моему игроку по сети (NetSync kind 7): появляется у края экрана со стороны друга.</summary>
        internal static void Incoming(AbstractGameController to, AbstractGameController from, float rel, float over, Vector2 v, bool he, float scale = 1f)
        {
            if (to == null || to.finished || to.zoomableCamera == null) return;
            var tower = StateReader.F(to, "_tower") as Tower;
            var cont = StateReader.F(to, "_brickContainer") as GameObject;
            if (tower == null || cont == null) return;
            float side = from != null ? Mathf.Sign(Topple.CenterX(from) - Topple.CenterX(to)) : (v.x > 0f ? -1f : 1f);
            if (side == 0f) side = -1f;
            var cam = to.zoomableCamera;
            float x = side < 0f ? cam.leftEdge + over : cam.rightEdge - over;
            float y = Topple.FloorTop(tower) + rel;
            var vel = new Vector2(Mathf.Abs(v.x) * -side, v.y); // внутрь, от друга
            SpawnBall(cont.transform, cont.layer, new Vector3(x, y, cont.transform.position.z - 0.05f), vel, he, to, from, null, 1f, 1f, scale);
            _ported++;
            Events.Add("cannon", to.id, (he ? "фугас" : "ядро") + " ← " + (from != null ? from.id : "сеть"));
        }

        // ---------------- КАЗ ----------------

        /// <summary>Вражеский снаряд в секторе (KazAngle в сторону тарелки, KazRadius) — пустить по нему перехватчик (не чаще KazCooldown).</summary>
        private static void Guard(Info it, AbstractGameController owner, float now)
        {
            if (owner == null || now < it.NextReady) return;
            var tr = it.Brick.gameObject.transform;
            Vector2 c = tr.position;
            Vector2 up = tr.up;
            float sc = Barrel.ScaleOf(it.Brick); // большой КАЗ (LARGE): дальше видит и чаще пускает
            float R = Mathf.Max(0.5f, KazRadius.Value) * sc, half = Mathf.Clamp(KazAngle.Value, 5f, 360f) * 0.5f;
            Ball best = null;
            float bd = float.MaxValue;
            foreach (var b in Balls)
            {
                if (b.Go == null || b.Targeted || b.Owner != owner || b.Shooter == owner) continue;
                Vector2 d = (Vector2)b.Go.transform.position - c;
                float dist = d.magnitude;
                if (dist > R || dist < 0.01f || Vector2.Angle(up, d) > half) continue;
                if (dist >= bd) continue;
                if (!LineOfSight(it, b)) continue; // сквозь блоки не видит
                bd = dist; best = b;
            }
            if (best == null) return;
            Launch(it, owner, best);
            it.NextReady = now + Mathf.Max(0.2f, KazCooldown.Value / sc);
            it.ZoneFlash = now + 0.18f;
        }

        /// <summary>Между КАЗ и снарядом нет блоков (свои коллайдеры КАЗ, сам снаряд и триггеры не считаются).</summary>
        private static bool LineOfSight(Info it, Ball b)
        {
            try
            {
                var go = it.Brick.gameObject;
                Vector2 from = go.transform.TransformPoint(new Vector3(0f, 0.9f, 0f)); // от тарелки
                Vector2 to = b.Go.transform.position;
                int mask = 1 << b.Go.layer;
                if (go.layer != b.Go.layer) mask |= 1 << go.layer;
                foreach (var h in Physics2D.LinecastAll(from, to, mask))
                {
                    var col = h.collider;
                    if (col == null || col.isTrigger) continue;
                    if (col.gameObject == b.Go || col.transform.IsChildOf(go.transform)) continue;
                    var rb = col.attachedRigidbody;
                    if (rb != null && (rb.gameObject == b.Go || rb.gameObject == go)) continue;
                    bool isBall = false;
                    foreach (var o in Balls) if (o.Go != null && col.gameObject == o.Go) { isBall = true; break; }
                    if (isBall) continue;
                    return false;
                }
                return true;
            }
            catch { return true; }
        }

        private static void Launch(Info it, AbstractGameController owner, Ball target)
        {
            var tr = it.Brick.gameObject.transform;
            // из пусковой со стороны цели
            float side = tr.InverseTransformPoint(target.Go.transform.position).x >= 0f ? 1f : -1f;
            Vector3 from = tr.TransformPoint(new Vector3(1.05f * side, 0.9f, 0f));
            int layer = it.Art != null ? it.Art.layer : it.Brick.gameObject.layer;
            var go = new GameObject("PurKazMissile");
            go.layer = layer;
            go.transform.SetParent(tr.parent, true);
            go.transform.position = new Vector3(from.x, from.y, tr.position.z - 0.03f);
            var ps = tr.parent != null ? tr.parent.lossyScale : Vector3.one;
            go.transform.localScale = new Vector3(1f / Mathf.Max(0.001f, Mathf.Abs(ps.x)), 1f / Mathf.Max(0.001f, Mathf.Abs(ps.y)), 1f);
            var sr = go.AddComponent<SpriteRenderer>();
            sr.sprite = MissileSprite();
            if (Mat() != null) sr.sharedMaterial = Mat();
            if (it.ArtR != null) { sr.sortingLayerID = it.ArtR.sortingLayerID; sr.sortingOrder = it.ArtR.sortingOrder + 3; }
            try
            {
                var trail = go.AddComponent<TrailRenderer>();
                if (Mat() != null) trail.sharedMaterial = Mat();
                trail.time = 0.25f;
                trail.startWidth = 0.16f; trail.endWidth = 0.02f;
                trail.startColor = new Color(0.85f, 1f, 0.9f, 0.9f); trail.endColor = new Color(1f, 1f, 1f, 0f);
                if (it.ArtR != null) { trail.sortingLayerID = it.ArtR.sortingLayerID; trail.sortingOrder = it.ArtR.sortingOrder + 2; }
            }
            catch { }
            Vector2 dir = ((Vector2)target.Go.transform.position - (Vector2)from).normalized;
            go.transform.rotation = Quaternion.Euler(0f, 0f, Mathf.Atan2(dir.y, dir.x) * Mathf.Rad2Deg - 90f);
            target.Targeted = true;
            Missiles.Add(new Missile { Go = go, Target = target, Until = Time.time + 1.5f, Dir = dir, Owner = owner });
            _launches++;
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", 0.25f, 0f, 2.2f, false, true); } catch { }
        }

        /// <summary>Перехватчики летят к цели (самонаведение); попали — цель и ракета исчезают с хлопком.</summary>
        private static void FlyMissiles(float now)
        {
            float dt = Time.deltaTime, v = Mathf.Max(5f, KazMissileSpeed.Value);
            for (int i = Missiles.Count - 1; i >= 0; i--)
            {
                var m = Missiles[i];
                if (m.Go == null || now > m.Until) { if (m.Go != null) UnityEngine.Object.Destroy(m.Go); Missiles.RemoveAt(i); continue; }
                Vector2 p = m.Go.transform.position;
                bool alive = m.Target != null && m.Target.Go != null && Balls.Contains(m.Target) && m.Target.Owner == m.Owner;
                if (alive)
                {
                    Vector2 tp = m.Target.Go.transform.position;
                    Vector2 d = tp - p;
                    if (d.magnitude <= Mathf.Max(0.45f, v * dt))
                    {
                        Vector3 at = m.Target.Go.transform.position;
                        int layer = m.Target.Go.layer;
                        UnityEngine.Object.Destroy(m.Target.Go);
                        if (m.Target.NetId != 0) PuffIds.Add(m.Target.NetId);
                        if (m.NetId != 0) PuffIds.Add(m.NetId);
                        Balls.Remove(m.Target);
                        UnityEngine.Object.Destroy(m.Go);
                        Missiles.RemoveAt(i);
                        _intercepts++;
                        Puff(at, layer, 0.35f);
                        try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", 0.45f, 0f, 1.7f, false, true); } catch { }
                        Events.Add("kaz", m.Owner != null ? m.Owner.id : null, "перехват " + (m.Target.He ? "фугаса" : "ядра"));
                        continue;
                    }
                    m.Dir = d.normalized;
                }
                Vector2 np = p + m.Dir * v * dt;
                m.Go.transform.position = new Vector3(np.x, np.y, m.Go.transform.position.z);
                m.Go.transform.rotation = Quaternion.Euler(0f, 0f, Mathf.Atan2(m.Dir.y, m.Dir.x) * Mathf.Rad2Deg - 90f);
            }
        }

        // ---------------- снаряды на экране друга (0.20) ----------------

        /// <summary>Состояние моих снарядов и ракет — другу, 10 раз в секунду; исчезнувшие — сообщением «конец».</summary>
        private static void SyncOut(float now)
        {
            if (!Topple.Online() || !ToppleNet.Ready) { SentLive.Clear(); PuffIds.Clear(); SentWorld.Clear(); SentPos.Clear(); return; }
            var alive = new HashSet<int>();
            foreach (var b in Balls)
            {
                if (b.Go == null || !(b.Owner is LocalGameController)) continue;
                if (b.NetId == 0) b.NetId = ++_netSeq;
                alive.Add(b.NetId);
                var p = b.Go.transform.position;
                SentWorld[b.NetId] = b.Owner; SentPos[b.NetId] = p;
                if (now < b.NextSync) continue;
                b.NextSync = now + 0.1f;
                var rb = b.Go.GetComponent<Rigidbody2D>();
                NetSync.ProjState(b.Owner, b.NetId, b.He ? "he" : "ball", p, rb != null ? rb.velocity : Vector2.zero, b.Size, false, false);
                SentLive.Add(b.NetId);
            }
            float mv = Mathf.Max(5f, KazMissileSpeed.Value);
            foreach (var m in Missiles)
            {
                if (m.Go == null || !(m.Owner is LocalGameController)) continue;
                if (m.NetId == 0) m.NetId = ++_netSeq;
                alive.Add(m.NetId);
                var p = m.Go.transform.position;
                SentWorld[m.NetId] = m.Owner; SentPos[m.NetId] = p;
                if (now < m.NextSync) continue;
                m.NextSync = now + 0.08f;
                NetSync.ProjState(m.Owner, m.NetId, "missile", p, m.Dir * mv, 0f, false, false);
                SentLive.Add(m.NetId);
            }
            if (SentLive.Count == alive.Count) return;
            var gone = new List<int>();
            foreach (var id in SentLive) if (!alive.Contains(id)) gone.Add(id);
            foreach (var id in gone)
            {
                AbstractGameController w; Vector3 p;
                SentWorld.TryGetValue(id, out w); SentPos.TryGetValue(id, out p);
                NetSync.ProjState(w, id, "", p, Vector2.zero, 0f, true, PuffIds.Contains(id));
                SentLive.Remove(id); PuffIds.Remove(id); SentWorld.Remove(id); SentPos.Remove(id);
            }
        }

        /// <summary>Сообщение о снаряде друга (Kind 5): создать, сдвинуть или убрать его копию в мире друга на моём экране.</summary>
        internal static void GhostMsg(ToppleMessage m)
        {
            long key = ((long)m.From << 32) | (uint)m.Hops;
            Ghost g;
            Ghosts.TryGetValue(key, out g);
            if (m.Drop)
            {
                if (g != null)
                {
                    if (m.On && g.Go != null) Puff(g.Go.transform.position, g.Go.layer, 0.35f);
                    if (g.Go != null) UnityEngine.Object.Destroy(g.Go);
                    Ghosts.Remove(key);
                }
                return;
            }
            var w = NetSync.GameByNetId(m.To);
            if (w == null || w is LocalGameController) return; // мир друга на моём экране
            float fx, fy;
            if (!NetSync.Origin(w, out fx, out fy)) return;
            var cont = StateReader.F(w, "_brickContainer") as GameObject ?? StateReader.F(w, "_gameWorldContainer") as GameObject;
            if (cont == null) return;
            var at = new Vector3(fx + m.Rel, fy + m.Over, cont.transform.position.z - 0.05f);
            var v = new Vector2(m.Vx, m.Vy);
            if (g == null || g.Go == null || g.World != w)
            {
                if (g != null && g.Go != null) UnityEngine.Object.Destroy(g.Go);
                g = new Ghost { Type = m.Res, World = w };
                g.Go = MakeGhost(cont, at, m.Res, m.Rot);
                Ghosts[key] = g;
            }
            g.Target = at;
            g.V = v;
            g.Last = Time.time;
            if ((g.Go.transform.position - at).sqrMagnitude > 2.25f) g.Go.transform.position = at; // далеко разошлись — сразу на место
        }

        private static GameObject MakeGhost(GameObject cont, Vector3 at, string type, float size)
        {
            var go = new GameObject("PurProjectileGhost");
            go.layer = cont.layer;
            go.transform.SetParent(cont.transform, true);
            go.transform.position = at;
            var ps = cont.transform.lossyScale;
            go.transform.localScale = new Vector3(1f / Mathf.Max(0.001f, Mathf.Abs(ps.x)), 1f / Mathf.Max(0.001f, Mathf.Abs(ps.y)), 1f);
            var sr = go.AddComponent<SpriteRenderer>();
            sr.sprite = type == "missile" ? MissileSprite() : type == "he" ? ShellSprite() : BallSprite(Mathf.Clamp(size > 0f ? size : 1f, 0.2f, 1.5f));
            if (Mat() != null) sr.sharedMaterial = Mat();
            int order = 50, sl = 0;
            foreach (var r in cont.GetComponentsInChildren<SpriteRenderer>())
                if (r != null && r != sr && r.enabled) { sl = r.sortingLayerID; order = Mathf.Max(order, r.sortingOrder + 10); }
            sr.sortingLayerID = sl;
            sr.sortingOrder = order;
            if (type == "missile") AddTrail(go, sl, order - 1);
            return go;
        }

        private static void AddTrail(GameObject go, int sortingLayer, int order)
        {
            try
            {
                var trail = go.AddComponent<TrailRenderer>();
                if (Mat() != null) trail.sharedMaterial = Mat();
                trail.time = 0.3f;
                trail.startWidth = 0.22f; trail.endWidth = 0.03f;
                trail.startColor = new Color(1f, 0.95f, 0.7f, 0.95f); trail.endColor = new Color(1f, 1f, 1f, 0f);
                trail.sortingLayerID = sortingLayer; trail.sortingOrder = order;
            }
            catch { }
        }

        /// <summary>Копии снарядов друга: между сообщениями летят сами (ядро и фугас — с гравитацией), плавно подтягиваются к присланному месту.</summary>
        private static void UpdateGhosts()
        {
            if (Ghosts.Count == 0) return;
            float now = Time.time, dt = Time.deltaTime;
            List<long> drop = null;
            foreach (var kv in Ghosts)
            {
                var g = kv.Value;
                if (g.Go == null || now - g.Last > 0.6f) { (drop ?? (drop = new List<long>())).Add(kv.Key); continue; }
                if (g.Type != "missile") g.V += Physics2D.gravity * dt;
                g.Target += (Vector3)(g.V * dt);
                var p = g.Go.transform.position + (Vector3)(g.V * dt);
                p = Vector3.Lerp(p, g.Target, Mathf.Clamp01(12f * dt));
                g.Go.transform.position = p;
                if (g.Type != "ball" && g.V.sqrMagnitude > 0.25f)
                    g.Go.transform.rotation = Quaternion.Euler(0f, 0f, Mathf.Atan2(g.V.y, g.V.x) * Mathf.Rad2Deg - 90f);
            }
            if (drop != null) foreach (var k in drop) { Ghost g; if (Ghosts.TryGetValue(k, out g) && g.Go != null) UnityEngine.Object.Destroy(g.Go); Ghosts.Remove(k); }
        }

        private static void Puff(Vector3 at, int layer, float scale)
        {
            try
            {
                var fx = ResourceManager.instance.InstantiateByName("EXPLOSION_PARTICLE", at, null);
                if (fx != null)
                {
                    fx.transform.localScale = Vector3.one * scale;
                    WBTools.SetLayerRecursively(fx, layer, (WBTools.LayerType)0);
                    UnityEngine.Object.Destroy(fx, 3f);
                }
            }
            catch { }
        }

        // ---------------- взрывы рядом ----------------

        /// <summary>Взрыв задел объект go: если это машина — взорвать её чуть позже.</summary>
        internal static void OnBlast(GameObject go, float delay)
        {
            if (go == null || Explosive == null || !Explosive.Value) return;
            foreach (var it in All)
            {
                if (it.Remote || it.Inert || !it.Converted || it.BoomAt >= 0f || it.Broken) continue;
                try { if (!it.Brick.hasGameObject || it.Brick.gameObject != go) continue; } catch { continue; }
                if (!Barrel.Physical(it.Brick)) continue; // падающий блок игрока не трогаем — иначе игра ждёт его посадки вечно
                if (it.Type == Machine.Kaz)
                {
                    // КАЗ не взрывается — выходит из строя
                    it.Broken = true;
                    _broken++;
                    Puff(go.transform.position, go.layer, 0.5f);
                    Events.Add("kaz", null, "выведен из строя");
                    continue;
                }
                it.BoomAt = Time.time + delay;
            }
        }

        // ---------------- портал снарядов ----------------

        /// <summary>Снаряд пересёк боковой край экрана — переносим его к соседу с той стороны (как «портал» Topple).</summary>
        private static void Portal(Ball b)
        {
            var from = b.Owner;
            if (from == null || from.zoomableCamera == null) return;
            var camA = from.zoomableCamera;
            var rb = b.Go.GetComponent<Rigidbody2D>();
            Vector3 p = b.Go.transform.position;
            float dir, over;
            if (p.x > camA.rightEdge) { dir = 1f; over = p.x - camA.rightEdge; }
            else if (p.x < camA.leftEdge) { dir = -1f; over = camA.leftEdge - p.x; }
            else return;
            if (rb == null || rb.velocity.x * dir <= 0f) return;
            float cx = Topple.CenterX(from), best = float.MaxValue;
            AbstractGameController to = null;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (g == from || g.finished) continue;
                bool local = g is LocalGameController;
                if (local ? g.zoomableCamera == null : !ToppleNet.Ready) continue;
                float d = (Topple.CenterX(g) - cx) * dir;
                if (d > 0f && d < best) { best = d; to = g; }
            }
            if (to == null) return;
            if (!(to is LocalGameController))
            {
                // сосед по сети: снаряд уходит к нему сообщением, у нас исчезает
                var tA = StateReader.F(from, "_tower") as Tower;
                if (tA == null) return;
                if (NetSync.Projectile(from, to, p.y - Topple.FloorTop(tA), over, rb.velocity, b.He, Mathf.Sqrt(Mathf.Max(0.01f, b.Power))))
                {
                    UnityEngine.Object.Destroy(b.Go);
                    b.Go = null;
                    b.Until = 0f;
                    _ported++;
                    Events.Add("cannon", from.id, (b.He ? "фугас" : "ядро") + " → " + to.id + " (сеть)");
                }
                return;
            }
            var towerA = StateReader.F(from, "_tower") as Tower;
            var towerB = StateReader.F(to, "_tower") as Tower;
            var contA = StateReader.F(from, "_brickContainer") as GameObject;
            var contB = StateReader.F(to, "_brickContainer") as GameObject;
            if (towerA == null || towerB == null || contB == null) return;
            var camB = to.zoomableCamera;
            float y = Topple.FloorTop(towerB) + (p.y - Topple.FloorTop(towerA));
            float x = dir > 0f ? camB.leftEdge + over : camB.rightEdge - over;
            float z = contB.transform.position.z + (contA != null ? p.z - contA.transform.position.z : 0f);
            Vector2 v = rb.velocity;
            b.Go.transform.SetParent(contB.transform, true);
            b.Go.layer = contB.layer;
            var ps = contB.transform.lossyScale;
            b.Go.transform.localScale = new Vector3(1f / Mathf.Max(0.001f, Mathf.Abs(ps.x)), 1f / Mathf.Max(0.001f, Mathf.Abs(ps.y)), 1f);
            b.Go.transform.position = new Vector3(x, y, z);
            rb.position = new Vector2(x, y);
            rb.velocity = v;
            rb.WakeUp();
            b.Owner = to;
            b.Until = Mathf.Max(b.Until, Time.time + 6f);
            _ported++;
            Events.Add("cannon", from.id, (b.He ? "фугас" : "ядро") + " → " + to.id);
        }

        private static AbstractGameController OwnerGame(Brick b)
        {
            try
            {
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    var t = StateReader.F(g, "_tower") as Tower;
                    if (t != null && t.towerParts != null && t.towerParts.Contains(b)) return g;
                }
            }
            catch { }
            return null;
        }

        // ---------------- картинки ----------------

        private static Material Mat()
        {
            if (_mat == null) { var sh = Shader.Find("Sprites/Default"); if (sh != null) _mat = new Material(sh); }
            return _mat;
        }

        private static Texture2D Tex(string res)
        {
            using (var s = typeof(Cannon).Assembly.GetManifestResourceStream(res))
            {
                if (s == null) return null;
                var b = new byte[s.Length];
                int n = 0;
                while (n < b.Length) { int k = s.Read(b, n, b.Length - n); if (k <= 0) break; n += k; }
                var t = new Texture2D(2, 2, TextureFormat.ARGB32, true);
                if (!t.LoadImage(b)) return null;
                t.filterMode = FilterMode.Trilinear;
                t.wrapMode = TextureWrapMode.Clamp;
                t.hideFlags = HideFlags.DontUnloadUnusedAsset; // смена сцены не должна выгрузить
                return t;
            }
        }

        /// <summary>Спрайт из ресурса, шириной units единиц; кэш переживает смену сцены.</summary>
        private static Sprite Res(string res, float units, Color fallback)
        {
            Sprite s;
            if (Sprites.TryGetValue(res + "|" + units, out s) && s != null && s.texture != null) return s;
            var t = Tex(res);
            if (t == null) { t = new Texture2D(2, 2); var px = new Color[4]; for (int i = 0; i < 4; i++) px[i] = fallback; t.SetPixels(px); t.Apply(); t.hideFlags = HideFlags.DontUnloadUnusedAsset; }
            s = Sprite.Create(t, new Rect(0, 0, t.width, t.height), new Vector2(0.5f, 0.5f), t.width / units);
            s.hideFlags = HideFlags.DontUnloadUnusedAsset;
            Sprites[res + "|" + units] = s;
            return s;
        }

        internal static Sprite ArtSprite(Machine m = Machine.Cannon)
        {
            switch (m)
            {
                case Machine.He: return Res("he_cannon.png", 2f, new Color(0.35f, 0.4f, 0.25f));
                case Machine.Kaz: return Res("kaz.png", 3f, new Color(0.4f, 0.45f, 0.5f));
                default: return Res("cannon.png", 2f, new Color(0.2f, 0.2f, 0.25f));
            }
        }

        private static Sprite MissileSprite() { return Res("missile.png", 0.3f, Color.white); }

        private static Sprite ShellSprite() { return Res("shell.png", 0.6f, new Color(0.35f, 0.4f, 0.25f)); }

        private static Sprite BallSprite(float d) { return Res("ball.png", d, Color.black); }

        private static Sprite _zone;
        private static float _zoneAngle = -1f;
        /// <summary>Сектор зоны КАЗ: вершина в центре спрайта (1 единица в поперечнике = 2R), раскрыт вверх на KazAngle;
        /// мягкая заливка и пунктирный край; цвет задаётся SpriteRenderer.color.</summary>
        private static Sprite ZoneSprite()
        {
            float ang = Mathf.Clamp(KazAngle.Value, 5f, 360f);
            if (_zone != null && _zone.texture != null && Mathf.Abs(_zoneAngle - ang) < 0.01f) return _zone;
            const int N = 256;
            var t = new Texture2D(N, N, TextureFormat.ARGB32, true);
            var px = new Color[N * N];
            float r = N / 2f - 2f, half = ang * 0.5f;
            for (int y = 0; y < N; y++)
                for (int x = 0; x < N; x++)
                {
                    float dx = x - N / 2f + 0.5f, dy = y - N / 2f + 0.5f;
                    float d = Mathf.Sqrt(dx * dx + dy * dy);
                    float a = 0f;
                    float off = Mathf.Abs(Mathf.Atan2(dx, dy) * Mathf.Rad2Deg);      // угол от «вверх»
                    if (d <= r && off <= half)
                    {
                        a = 0.1f + 0.25f * Mathf.Pow(d / r, 4f);
                        float arc = 1f - Mathf.Clamp01(Mathf.Abs(d - (r - 3f)) / 3f);              // дуга
                        float edge = 1f - Mathf.Clamp01((half - off) * d * Mathf.Deg2Rad / 2.5f); // боковые края
                        bool dash = Mathf.Repeat(d / 10f, 2f) < 1.3f;
                        a = Mathf.Max(a, arc, dash ? edge * 0.9f : 0f);
                    }
                    px[y * N + x] = new Color(1f, 1f, 1f, Mathf.Clamp01(a));
                }
            t.SetPixels(px);
            t.Apply();
            t.wrapMode = TextureWrapMode.Clamp;
            t.hideFlags = HideFlags.DontUnloadUnusedAsset;
            _zone = Sprite.Create(t, new Rect(0, 0, N, N), new Vector2(0.5f, 0.5f), N);
            _zone.hideFlags = HideFlags.DontUnloadUnusedAsset;
            _zoneAngle = ang;
            return _zone;
        }

        public static void Write(Json j)
        {
            int kaz = 0, he = 0;
            foreach (var it in All) { if (it.Type == Machine.Kaz) kaz++; else if (it.Type == Machine.He) he++; }
            var sb = new System.Text.StringBuilder();
            foreach (var it in All)
            {
                if (sb.Length > 0) sb.Append("; ");
                sb.Append(it.Type).Append(it.Remote ? "/net" : "/loc");
                try
                {
                    var go = it.Brick.hasGameObject ? it.Brick.gameObject : null;
                    sb.Append(" art=").Append(it.Art != null ? (it.Art.activeInHierarchy ? "on" : "off") : "нет");
                    if (go != null) sb.Append(" goL=").Append(go.layer).Append(go != it.Go ? " NEWGO" : "");
                    if (it.Art != null) sb.Append(" artL=").Append(it.Art.layer);
                    if (it.ArtR != null) sb.Append(" sort=").Append(it.ArtR.sortingLayerName).Append(':').Append(it.ArtR.sortingOrder).Append(it.ArtR.enabled ? "" : " DISABLED");
                    var gr = it.Brick.graphic != null ? it.Brick.graphic.GetComponentInChildren<SpriteRenderer>(true) : null;
                    if (gr != null) sb.Append(" gfx=").Append(gr.sortingLayerName).Append(':').Append(gr.sortingOrder).Append(" gfxL=").Append(gr.gameObject.layer);
                    if (it.Inert) sb.Append(" камень");
                }
                catch (Exception e) { sb.Append(" ?").Append(e.GetType().Name); }
            }
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("active", All.Count).P("healed", _healed).P("list", sb.ToString()).P("he", he).P("kaz", kaz).P("balls", Balls.Count)
                .P("spawned", _spawned).P("shots", _shots).P("ported", _ported).P("booms", _booms)
                .P("intercepts", _intercepts).P("launches", _launches).P("missiles", Missiles.Count).P("broken", _broken).P("jams", _jams).P("jammed", Jammed.Count).P("note", _note).EndObj();
        }
    }

    /// <summary>Фугас: запоминает первое касание (взрыв — в Cannon.Update).</summary>
    public class ShellHit : MonoBehaviour
    {
        public bool Hit;
        private void OnCollisionEnter2D(Collision2D c) { Hit = true; }
    }
}
