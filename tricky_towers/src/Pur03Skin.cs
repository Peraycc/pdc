using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Пур 03 вместо мага №4 (с 0.14). Картинки нарисованы под те же детали, из которых собран маг игры
    /// (тело, лицо с 10 выражениями, руки, посох), так что работают родные анимации. Плащ мага 4 заменён
    /// хвостом-кабелем со штекером (кадры плаща → кадры хвоста), шляпа пустая — уши часть головы.
    /// Заменяются и картинки в меню/лобби (портрет при выборе, значок в игре).
    ///
    /// Как: спрайты вшиты в DLL (pur03/*.png + pur03/pur03.txt: имя, pivot, px/unit). Раз в полсекунды ищем
    /// SpriteRenderer/UI.Image со спрайтами мага 4 и запоминаем их; каждый кадр (LateUpdate, после аниматоров)
    /// подменяем спрайт по имени. Плащ общий с магом 1, поэтому хвост ставится только плащу того мага,
    /// у которого лицо — мага 4.
    /// </summary>
    internal static class Pur03Skin
    {
        internal static ConfigEntry<bool> Enabled;

        private static Dictionary<string, Sprite> _map;
        private static Sprite[] _tail;
        private static readonly HashSet<Sprite> Ours = new HashSet<Sprite>();
        private static readonly List<SpriteRenderer> Rends = new List<SpriteRenderer>();
        private static readonly List<SpriteRenderer> Capes = new List<SpriteRenderer>();
        private static readonly List<UnityEngine.UI.Image> Images = new List<UnityEngine.UI.Image>();
        private static float _nextScan;
        private static string _note;

        public static void Bind(ConfigFile cfg)
        {
            Enabled = cfg.Bind("Pur03", "Enabled", true, "Пур 03 вместо мага №4 (в игре, в лобби и в меню).");
        }

        // картинки из редактора: BepInEx\plugins\PurBridge\pur03\ (pur03.txt + *.png) — подхватываются на лету
        private static string Dir { get { return System.IO.Path.Combine(System.IO.Path.Combine(BepInEx.Paths.PluginPath, "PurBridge"), "pur03"); } }
        private static float _nextDirCheck;
        private static string _stamp = "?";
        private static bool _fromDisk;

        private static string Stamp()
        {
            try
            {
                var f = System.IO.Path.Combine(Dir, "pur03.txt");
                return System.IO.File.Exists(f) ? System.IO.File.GetLastWriteTimeUtc(f).Ticks.ToString() : "";
            }
            catch { return ""; }
        }

        private static bool Load()
        {
            float now = Time.realtimeSinceStartup;
            if (now >= _nextDirCheck)
            {
                _nextDirCheck = now + 1f;
                var st = Stamp();
                if (st != _stamp) { _stamp = st; _map = null; }
            }
            if (_map != null) return _map.Count > 0;
            var old = new List<Sprite>(Ours);
            var map = new Dictionary<string, Sprite>();
            var tails = new List<KeyValuePair<int, Sprite>>();
            Ours.Clear();
            _fromDisk = _stamp != "";
            try
            {
                string txt = _fromDisk ? DiskText("pur03.txt") : ReadText("pur03/pur03.txt");
                if (txt == null) { _note = "нет pur03.txt"; return false; }
                foreach (var raw in txt.Split('\n'))
                {
                    var line = raw.Trim();
                    if (line.Length == 0) continue;
                    var f = line.Split(' ');
                    if (f.Length < 4) continue;
                    var png = _fromDisk ? DiskBytes(f[0] + ".png") : ReadBytes("pur03/" + f[0] + ".png");
                    if (png == null) continue;
                    var tex = new Texture2D(2, 2, TextureFormat.ARGB32, true);
                    if (!tex.LoadImage(png)) continue;
                    tex.filterMode = FilterMode.Trilinear;
                    tex.wrapMode = TextureWrapMode.Clamp;
                    float px = float.Parse(f[1], System.Globalization.CultureInfo.InvariantCulture);
                    float py = float.Parse(f[2], System.Globalization.CultureInfo.InvariantCulture);
                    float ppu = float.Parse(f[3], System.Globalization.CultureInfo.InvariantCulture);
                    var sp = Sprite.Create(tex, new Rect(0, 0, tex.width, tex.height), new Vector2(px, py), ppu);
                    sp.name = "pur03_" + f[0];
                    Ours.Add(sp);
                    if (f[0].StartsWith("tail_")) tails.Add(new KeyValuePair<int, Sprite>(int.Parse(f[0].Substring(5)), sp));
                    else { map[f[0]] = sp; map[sp.name] = sp; }
                }
                tails.Sort((a, b) => a.Key.CompareTo(b.Key));
                _tail = new Sprite[tails.Count];
                for (int i = 0; i < tails.Count; i++) _tail[i] = tails[i].Value;
                Plugin.Log.LogInfo("[pur03] sprites: " + map.Count / 2 + " + tail " + _tail.Length + (_fromDisk ? " (из папки pur03)" : " (встроенные)"));
            }
            catch (Exception e) { _note = e.Message; Plugin.Log.LogWarning("[pur03] load: " + e); }
            _map = map;
            // старые текстуры освободить (на объектах их заменит LateUpdate по имени)
            foreach (var o in old) { try { if (o != null && !Ours.Contains(o)) { var t = o.texture; UnityEngine.Object.Destroy(o); if (t != null) UnityEngine.Object.Destroy(t); } } catch { } }
            if (_map.Count == 0 && _fromDisk) { _stamp = ""; _map = null; } // испорченная папка — встроенные
            return _map != null && _map.Count > 0;
        }

        private static byte[] DiskBytes(string name)
        {
            var f = System.IO.Path.Combine(Dir, name);
            return System.IO.File.Exists(f) ? System.IO.File.ReadAllBytes(f) : null;
        }

        private static string DiskText(string name)
        {
            var b = DiskBytes(name);
            return b == null ? null : System.Text.Encoding.UTF8.GetString(b);
        }

        private static byte[] ReadBytes(string name)
        {
            using (var s = typeof(Pur03Skin).Assembly.GetManifestResourceStream(name))
            {
                if (s == null) return null;
                var b = new byte[s.Length];
                int n = 0;
                while (n < b.Length) { int k = s.Read(b, n, b.Length - n); if (k <= 0) break; n += k; }
                return b;
            }
        }

        private static string ReadText(string name)
        {
            var b = ReadBytes(name);
            return b == null ? null : System.Text.Encoding.UTF8.GetString(b);
        }

        public static void LateUpdate()
        {
            if (Enabled == null || !Enabled.Value) return;
            if (!Load()) return;
            float now = Time.realtimeSinceStartup;
            if (now >= _nextScan) { _nextScan = now + 0.5f; Scan(); }

            Sprite rep;
            for (int i = Rends.Count - 1; i >= 0; i--)
            {
                var r = Rends[i];
                if (r == null) { Rends.RemoveAt(i); continue; }
                var s = r.sprite;
                if (s != null && !Ours.Contains(s) && _map.TryGetValue(s.name, out rep) && rep != s) r.sprite = rep;
            }
            for (int i = Capes.Count - 1; i >= 0; i--)
            {
                var r = Capes[i];
                if (r == null) { Capes.RemoveAt(i); continue; }
                var s = r.sprite;
                if (s == null || Ours.Contains(s) || _tail.Length == 0) continue;
                r.sprite = _tail[FrameOf(s.name) % _tail.Length];
            }
            for (int i = Images.Count - 1; i >= 0; i--)
            {
                var im = Images[i];
                if (im == null) { Images.RemoveAt(i); continue; }
                var s = im.sprite;
                if (s != null && !Ours.Contains(s) && _map.TryGetValue(s.name, out rep) && rep != s) im.sprite = rep;
            }
        }

        private static int FrameOf(string name)
        {
            int i = name.LastIndexOf('_');
            int n;
            return i >= 0 && int.TryParse(name.Substring(i + 1), out n) ? Math.Abs(n) : 0;
        }

        private static void Scan()
        {
            try
            {
                foreach (var r in UnityEngine.Object.FindObjectsOfType<SpriteRenderer>())
                {
                    var s = r.sprite;
                    if (s == null) continue;
                    bool known = Rends.Contains(r);
                    if (!known && (Ours.Contains(s) || _map.ContainsKey(s.name)))
                    {
                        Rends.Add(r);
                        // плащ того же мага → хвост
                        if (s.name.IndexOf("Face", StringComparison.Ordinal) >= 0) AddCape(r.transform);
                    }
                }
                foreach (var im in UnityEngine.Object.FindObjectsOfType<UnityEngine.UI.Image>())
                {
                    var s = im.sprite;
                    if (s != null && !Images.Contains(im) && (Ours.Contains(s) || _map.ContainsKey(s.name))) Images.Add(im);
                }
            }
            catch (Exception e) { _note = "scan: " + e.Message; }
        }

        private static void AddCape(Transform face)
        {
            // Wizard/Face/Sprite → Wizard/Back/Cape
            var wizard = face.parent != null ? face.parent.parent : null;
            if (wizard == null) return;
            var back = wizard.Find("Back");
            var cape = back != null ? back.Find("Cape") : null;
            var r = cape != null ? cape.GetComponent<SpriteRenderer>() : null;
            if (r != null && !Capes.Contains(r)) Capes.Add(r);
        }

        public static string Note { get { return _note; } }
    }
}
