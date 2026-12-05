using System;
using System.IO;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Музыка зарядки ульты (с 0.21): «Кимигаё» (гимн Японии; мелодия 1880 г., общественное достояние).
    /// Если в папке плагина лежит sounds/ult_anthem.ogg или .wav (или файл из [Ult] AnthemFile) — играется он,
    /// иначе мелодия синтезируется кодом (органный тембр). Играет, пока ульту заряжают, и затихает после выстрела.
    /// </summary>
    internal static class Anthem
    {
        private static AudioSource _src, _shout;
        private static AudioClip _embedded, _banzaiMain;
        private static readonly System.Collections.Generic.List<AudioClip> BanzaiAlt = new System.Collections.Generic.List<AudioClip>();
        private static bool _embTried;
        private static readonly System.Random Rng = new System.Random();
        private static AudioClip _synth, _file;
        private static bool _fileTried;
        private static WWW _www;
        private static float _fadeFrom = -1f, _fadeDur = 2.5f, _baseVol = 0.7f;

        private static AudioSource Src()
        {
            if (_src != null) return _src;
            var go = new GameObject("PurAnthem");
            UnityEngine.Object.DontDestroyOnLoad(go);
            _src = go.AddComponent<AudioSource>();
            _src.playOnAwake = false;
            _src.loop = false;
            _src.spatialBlend = 0f;
            return _src;
        }

        private static void TryFile()
        {
            if (_fileTried) return;
            _fileTried = true;
            try
            {
                string dir = Path.GetDirectoryName(typeof(Anthem).Assembly.Location);
                string custom = Ult.AnthemFile != null ? Ult.AnthemFile.Value : "";
                string[] cand = string.IsNullOrEmpty(custom)
                    ? new[] { Path.Combine(dir, "sounds/ult_anthem.ogg"), Path.Combine(dir, "sounds/ult_anthem.wav") }
                    : new[] { Path.IsPathRooted(custom) ? custom : Path.Combine(dir, custom) };
                foreach (var p in cand)
                    if (File.Exists(p)) { _www = new WWW("file:///" + p.Replace('\\', '/')); Plugin.Log.LogInfo("[ult] гимн из файла " + p); break; }
            }
            catch (Exception e) { Plugin.Log.LogWarning("[ult] гимн: " + e.Message); }
        }

        private static AudioClip Clip()
        {
            TryFile();
            if (_file == null && _www != null && _www.isDone)
            {
                try { if (string.IsNullOrEmpty(_www.error)) _file = _www.GetAudioClip(false, false); } catch { }
                _www = null;
            }
            if (_file != null && _file.loadState == AudioDataLoadState.Loaded) return _file;
            LoadEmbedded();
            if (_embedded != null) return _embedded;
            return _synth ?? (_synth = Synth());
        }

        public static void Play(float volume)
        {
            try
            {
                var s = Src();
                _baseVol = Mathf.Clamp01(volume * (Ult.AnthemVolume != null ? Ult.AnthemVolume.Value : 0.7f));
                if (_baseVol <= 0f) return;
                var c = Clip();
                if (s.isPlaying && s.clip == c && _fadeFrom < 0f) return;
                s.clip = c;
                s.volume = _baseVol;
                s.time = 0f;
                s.Play();
                _fadeFrom = -1f;
            }
            catch (Exception e) { Plugin.Log.LogWarning("[ult] play: " + e.Message); }
        }

        public static void FadeOut(float seconds)
        {
            if (_src == null || !_src.isPlaying) return;
            if (_fadeFrom >= 0f) return;
            _fadeFrom = Time.time;
            _fadeDur = Mathf.Max(0.1f, seconds);
        }

        /// <summary>Крик «Банзай!» поверх гимна после выстрела ульты: обычно основной (0:11–0:14 записи),
        /// изредка (BanzaiAltChance) — случайный другой из той же записи.</summary>
        public static float Banzai(float volume)
        {
            try
            {
                LoadEmbedded();
                AudioClip c = _banzaiMain;
                float alt = Ult.BanzaiAltChance != null ? Ult.BanzaiAltChance.Value : 0.15f;
                if (BanzaiAlt.Count > 0 && (c == null || Rng.NextDouble() < alt)) c = BanzaiAlt[Rng.Next(BanzaiAlt.Count)];
                if (c == null) return 0f;
                if (_shout == null)
                {
                    _shout = Src().gameObject.AddComponent<AudioSource>();
                    _shout.playOnAwake = false;
                    _shout.spatialBlend = 0f;
                }
                float v = Mathf.Clamp01(volume * (Ult.BanzaiVolume != null ? Ult.BanzaiVolume.Value : 1f));
                if (v <= 0f) return 0f;
                _shout.PlayOneShot(c, v);
                return c.length;
            }
            catch (Exception e) { Plugin.Log.LogWarning("[ult] banzai: " + e.Message); }
            return 0f;
        }

        /// <summary>Встроенные звуки (WAV PCM16 в ресурсах DLL): гимн и крики.</summary>
        private static void LoadEmbedded()
        {
            if (_embTried) return;
            _embTried = true;
            try
            {
                var asm = typeof(Anthem).Assembly;
                foreach (var name in asm.GetManifestResourceNames())
                {
                    if (!name.StartsWith("sounds/") || !name.EndsWith(".wav")) continue;
                    var clip = Wav(asm, name);
                    if (clip == null) continue;
                    string n = name.Substring(7);
                    if (n == "ult_anthem.wav") _embedded = clip;
                    else if (n == "banzai_main.wav") _banzaiMain = clip;
                    else if (n.StartsWith("banzai_")) BanzaiAlt.Add(clip);
                }
                Plugin.Log.LogInfo("[ult] звуки: гимн " + (_embedded != null ? "есть" : "нет") + ", банзай " + (_banzaiMain != null ? 1 : 0) + "+" + BanzaiAlt.Count);
            }
            catch (Exception e) { Plugin.Log.LogWarning("[ult] звуки: " + e.Message); }
        }

        private static AudioClip Wav(System.Reflection.Assembly asm, string res)
        {
            using (var st = asm.GetManifestResourceStream(res))
            {
                if (st == null) return null;
                var b = new byte[st.Length];
                int n = 0;
                while (n < b.Length) { int k = st.Read(b, n, b.Length - n); if (k <= 0) break; n += k; }
                int ch = 1, rate = 44100, bits = 16, pos = 12, dataAt = -1, dataLen = 0;
                while (pos + 8 <= b.Length)
                {
                    string id = System.Text.Encoding.ASCII.GetString(b, pos, 4);
                    int len = BitConverter.ToInt32(b, pos + 4);
                    if (id == "fmt ") { ch = BitConverter.ToInt16(b, pos + 10); rate = BitConverter.ToInt32(b, pos + 12); bits = BitConverter.ToInt16(b, pos + 22); }
                    else if (id == "data") { dataAt = pos + 8; dataLen = Math.Min(len, b.Length - dataAt); break; }
                    pos += 8 + len + (len & 1);
                }
                if (dataAt < 0 || bits != 16) return null;
                int samples = dataLen / 2;
                var data = new float[samples];
                for (int i = 0; i < samples; i++) data[i] = BitConverter.ToInt16(b, dataAt + i * 2) / 32768f;
                var clip = AudioClip.Create(res, samples / ch, ch, rate, false);
                clip.SetData(data, 0);
                return clip;
            }
        }

        public static void Stop() { if (_src != null) _src.Stop(); _fadeFrom = -1f; }

        public static void Update()
        {
            TryFile();
            if (_www != null && _www.isDone) Clip();
            if (_src == null || _fadeFrom < 0f) return;
            float k = 1f - (Time.time - _fadeFrom) / _fadeDur;
            if (k <= 0f) { _src.Stop(); _fadeFrom = -1f; return; }
            _src.volume = _baseVol * k;
        }

        // ---------------- синтез ----------------

        // цифровая запись (1 = до): «Кимигаё», по фразам; число после нот — длительность в долях
        private static readonly string[] Score =
        {
            "2 1 2 3 5 3 2:2",
            "3 5 6 5 6 2' 7 6 5:2",
            "3 5 6 2' 1' 2':2",
            "3' 5' 3' 2' 3' 2' 7 6 7 5:2",
            "6 1' 2' 6 5 6 5 3 2:3",
        };

        private static AudioClip Synth()
        {
            const int rate = 22050;
            const float beat = 0.72f;
            var notes = new System.Collections.Generic.List<KeyValuePair>();
            foreach (var phrase in Score)
                foreach (var tok in phrase.Split(' '))
                {
                    string t = tok;
                    float dur = 1f;
                    int c = t.IndexOf(':');
                    if (c > 0) { dur = float.Parse(t.Substring(c + 1)); t = t.Substring(0, c); }
                    int oct = 0;
                    while (t.EndsWith("'")) { oct++; t = t.Substring(0, t.Length - 1); }
                    int deg = int.Parse(t);
                    int[] semis = { 0, 0, 2, 4, 5, 7, 9, 11 };
                    notes.Add(new KeyValuePair { Semi = semis[deg] + 12 * oct, Beats = dur });
                }
            float total = 0f;
            foreach (var n in notes) total += n.Beats * beat;
            int len = (int)((total + 1f) * rate);
            var data = new float[len];
            float tpos = 0f;
            foreach (var n in notes)
            {
                float f = 261.63f * Mathf.Pow(2f, n.Semi / 12f);
                float d = n.Beats * beat;
                int s0 = (int)(tpos * rate), cnt = (int)((d + 0.25f) * rate);
                for (int i = 0; i < cnt && s0 + i < len; i++)
                {
                    float t = i / (float)rate;
                    float env = Mathf.Min(1f, t / 0.06f) * (t < d ? 1f : Mathf.Max(0f, 1f - (t - d) / 0.25f)) * (0.85f + 0.15f * Mathf.Exp(-t * 3f));
                    float vib = 1f + 0.004f * Mathf.Sin(2f * Mathf.PI * 5.2f * t);
                    float ph = 2f * Mathf.PI * f * vib * t;
                    float v = Mathf.Sin(ph) * 0.55f + Mathf.Sin(2f * ph) * 0.25f + Mathf.Sin(3f * ph) * 0.12f + Mathf.Sin(4f * ph) * 0.06f
                            + Mathf.Sin(ph * 0.5f) * 0.12f; // органный тембр с басом октавой ниже
                    data[s0 + i] += v * env * 0.35f;
                }
                tpos += d;
            }
            var clip = AudioClip.Create("PurAnthemSynth", len, 1, rate, false);
            clip.SetData(data, 0);
            return clip;
        }

        private struct KeyValuePair { public int Semi; public float Beats; }
    }
}
