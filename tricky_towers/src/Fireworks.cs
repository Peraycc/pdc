using System;
using System.Collections.Generic;
using BepInEx.Configuration;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Салют в конце раунда (с 0.21): когда раунд решён (у кого-то волшебник-победитель или все закончили),
    /// над башней победителя взлетают ракеты и рассыпаются цветными искрами; над остальными башнями — пара
    /// скромных. Рисуется каждым клиентом для всех миров, которые он видит (в т.ч. соседа по сети), — сообщения
    /// не нужны. Частицы — свои спрайты (кружок), слой — мир игрока, чтобы его камера их рисовала.
    /// </summary>
    internal static class Fireworks
    {
        internal static ConfigEntry<bool> Enabled;
        internal static ConfigEntry<int> Rockets;

        private class Spark
        {
            public GameObject Go; public SpriteRenderer R; public Vector2 V; public float Born, Life; public Color C;
            public bool Rocket; public float BurstAt; public int Layer; public int SortLayer, Order; public Transform Parent; public float Size;
            public float Grav = 5f, Drag = 0.35f;      // ускорение вниз, сопротивление (доля скорости, остающаяся за 1 с)
            public float TrailEvery, NextTrail; public Color TrailC; // шлейф
            public float SplitAt; public int SplitN;    // «перекрестье»: разлетается ещё раз
            public bool Glitter;                        // мерцает всю жизнь
            public bool Flash; public float Size0;      // вспышка: растёт и гаснет
            public Kind Type; public bool Big;
        }

        internal enum Kind { Ring, Peony, Willow, Crossette, DoubleRing, Palm, Crackle, Heart, Star }

        private static readonly List<Spark> Live = new List<Spark>();
        private static readonly List<KeyValuePair<float, Action>> Planned = new List<KeyValuePair<float, Action>>();
        private static bool _shown;
        private static Sprite _dot;
        private static Material _mat;
        private static readonly System.Random Rng = new System.Random();
        private static int _shows;

        private static readonly Color[] Palette =
        {
            new Color(1f, 0.35f, 0.3f), new Color(1f, 0.8f, 0.25f), new Color(0.4f, 1f, 0.5f),
            new Color(0.4f, 0.75f, 1f), new Color(0.85f, 0.45f, 1f), new Color(1f, 1f, 1f),
            new Color(1f, 0.25f, 0.65f), new Color(0.2f, 1f, 0.9f), new Color(1f, 0.55f, 0.1f), new Color(0.6f, 0.4f, 1f),
        };
        private static readonly Color Gold = new Color(1f, 0.78f, 0.35f);

        public static void Bind(ConfigFile cfg)
        {
            Enabled = cfg.Bind("Fireworks", "Enabled", true, "Салют над башней победителя в конце раунда (и пара ракет над остальными).");
            Rockets = cfg.Bind("Fireworks", "Rockets", 14, "Сколько ракет у победителя (плюс финальный залп).");
            if (Rockets.Value == 8) Rockets.Value = 14; // 0.21.0–0.21.2
        }

        public static void Update()
        {
            float now = Time.time;
            if (Plugin.SeenGames.Count == 0) { _shown = false; Planned.Clear(); return; }
            if (Enabled != null && Enabled.Value && !_shown) Check(now);
            for (int i = Planned.Count - 1; i >= 0; i--)
                if (now >= Planned[i].Key) { var a = Planned[i].Value; Planned.RemoveAt(i); try { a(); } catch { } }
            Step(now, Time.deltaTime);
        }

        private static void Check(float now)
        {
            AbstractGameController winner = null;
            bool allDone = true;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                if (!g.finished) allDone = false;
                try { var w = StateReader.F(g, "_wizard") as AbstractWizard; if (w != null && w.winner) winner = g; } catch { }
            }
            if (winner == null && !allDone) return;
            _shown = true;
            _shows++;
            foreach (var g in Plugin.SeenGames.Keys)
            {
                bool win = g == winner;
                int n = win ? Mathf.Max(1, Rockets.Value) : (winner == null ? 4 : 3);
                float span = win ? 6f : 2.5f;
                for (int i = 0; i < n; i++)
                {
                    var game = g;
                    float delay = 0.4f + (float)Rng.NextDouble() * span + (win ? 0f : 1f);
                    Planned.Add(new KeyValuePair<float, Action>(now + delay, () => Launch(game, win, -9f)));
                }
                if (win)
                {
                    // финальный залп: веер ракет одновременно
                    var game = g;
                    for (int i = 0; i < 6; i++)
                    {
                        float off = (i - 2.5f) / 2.5f;
                        Planned.Add(new KeyValuePair<float, Action>(now + span + 1.2f + i * 0.06f, () => Launch(game, true, off)));
                    }
                }
            }
            Events.Add("fireworks", winner != null ? winner.id : null, winner != null ? "winner" : "round");
        }

        private static void Launch(AbstractGameController g, bool big, float fan)
        {
            var tower = StateReader.F(g, "_tower") as Tower;
            var wc = StateReader.F(g, "_gameWorldContainer") as GameObject;
            var cont = StateReader.F(g, "_brickContainer") as GameObject;
            if (tower == null || wc == null) return;
            float x = Topple.CenterX(g) + (fan > -5f ? fan * 2.5f : ((float)Rng.NextDouble() - 0.5f) * 6f);
            float y = Topple.TopY(tower, null);
            int sortLayer = 0, order = 50;
            try
            {
                foreach (var p in tower.towerParts)
                {
                    if (p == null || !p.hasGameObject || p.gameObject == null) continue;
                    var r = p.gameObject.GetComponentInChildren<SpriteRenderer>();
                    if (r != null) { sortLayer = r.sortingLayerID; order = r.sortingOrder + 40; break; }
                }
            }
            catch { }
            var parent = cont != null ? cont.transform : wc.transform;
            float z = parent.position.z - 0.2f;
            var s = Make(parent, wc.layer, sortLayer, order, new Vector3(x, y - 1f, z), 0.22f, new Color(1f, 0.9f, 0.6f));
            s.Rocket = true;
            s.Big = big;
            s.V = fan > -5f ? new Vector2(fan * 4f, 15f + (float)Rng.NextDouble() * 2f)
                             : new Vector2(((float)Rng.NextDouble() - 0.5f) * 2.5f, 12f + (float)Rng.NextDouble() * 5f);
            s.Life = 5f;
            s.BurstAt = Time.time + 0.75f + (float)Rng.NextDouble() * 0.55f;
            s.Size = big ? 1.25f : 0.7f;
            s.Grav = 6f; s.Drag = 1f;
            s.TrailEvery = 0.025f; s.TrailC = new Color(1f, 0.7f, 0.35f);
            var kinds = (Kind[])Enum.GetValues(typeof(Kind));
            s.Type = big ? kinds[Rng.Next(kinds.Length)] : (Rng.Next(2) == 0 ? Kind.Ring : Kind.Peony);
            if (fan > -5f) s.Type = Rng.Next(3) == 0 ? Kind.Peony : Kind.Willow;
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_CAST_LIGHT_MAGIC_1", 0.35f, 0f, 1.6f, false, true); } catch { }
        }

        private static float Rnd() { return (float)Rng.NextDouble(); }
        private static Color Pick() { return Palette[Rng.Next(Palette.Length)]; }

        private static Spark Piece(Spark r, Vector3 at, Vector2 v, float size, Color c, float life)
        {
            var s = Make(r.Parent, r.Layer, r.SortLayer, r.Order, at, size, c);
            s.V = v; s.Life = life;
            return s;
        }

        private static void Burst(Spark r)
        {
            Vector3 at = r.Go.transform.position;
            float sz = r.Size;
            var c1 = Pick(); var c2 = Pick();
            float sp = 8f * (0.75f + 0.35f * sz);
            // вспышка в центре
            var fl = Make(r.Parent, r.Layer, r.SortLayer, r.Order + 1, at, 1.6f * sz, new Color(1f, 1f, 0.9f));
            fl.Flash = true; fl.Size0 = 1.6f * sz; fl.Life = 0.3f; fl.Grav = 0f;
            int n;
            switch (r.Type)
            {
                case Kind.Ring:
                    n = (int)(50 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float a = i * 2f * Mathf.PI / n;
                        Piece(r, at, new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * sp, 0.2f, i % 2 == 0 ? c1 : c2, 1.4f + Rnd() * 0.5f).Drag = 0.25f;
                    }
                    break;
                case Kind.DoubleRing:
                    n = (int)(40 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float a = i * 2f * Mathf.PI / n;
                        var d = new Vector2(Mathf.Cos(a), Mathf.Sin(a));
                        Piece(r, at, d * sp * 1.15f, 0.2f, c1, 1.6f).Drag = 0.25f;
                        Piece(r, at, d * sp * 0.6f, 0.17f, c2, 1.5f).Drag = 0.25f;
                    }
                    break;
                case Kind.Peony:
                    n = (int)(80 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float a = Rnd() * 2f * Mathf.PI, v = sp * Mathf.Sqrt(Rnd());
                        var s = Piece(r, at, new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * v, 0.18f + 0.06f * Rnd(), Rnd() < 0.5f ? c1 : c2, 1.3f + Rnd() * 0.8f);
                        s.TrailEvery = 0.08f; s.TrailC = s.C;
                    }
                    break;
                case Kind.Willow:
                    n = (int)(42 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float a = i * 2f * Mathf.PI / n + Rnd() * 0.1f, v = sp * (0.7f + 0.3f * Rnd());
                        var s = Piece(r, at, new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * v, 0.16f, Gold, 2.6f + Rnd() * 0.8f);
                        s.Grav = 3f; s.Drag = 0.2f; s.TrailEvery = 0.05f; s.TrailC = new Color(1f, 0.6f, 0.2f); s.Glitter = true;
                    }
                    break;
                case Kind.Crossette:
                    n = 8 + Rng.Next(4);
                    for (int i = 0; i < n; i++)
                    {
                        float a = i * 2f * Mathf.PI / n;
                        var s = Piece(r, at, new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * sp * 0.8f, 0.26f, c1, 2f);
                        s.SplitAt = Time.time + 0.45f + Rnd() * 0.15f; s.SplitN = 4; s.TrailEvery = 0.04f; s.TrailC = c1;
                    }
                    break;
                case Kind.Palm:
                    n = 7;
                    for (int i = 0; i < n; i++)
                    {
                        float a = Mathf.PI * (0.15f + 0.7f * i / (n - 1)) + Rnd() * 0.1f;
                        var s = Piece(r, at, new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * sp * 1.1f, 0.3f, Rnd() < 0.5f ? Gold : new Color(0.5f, 1f, 0.4f), 2.4f);
                        s.Grav = 6f; s.Drag = 0.3f; s.TrailEvery = 0.025f; s.TrailC = s.C;
                    }
                    break;
                case Kind.Crackle:
                    n = (int)(60 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float a = Rnd() * 2f * Mathf.PI, v = sp * (0.4f + 0.6f * Rnd());
                        var s = Piece(r, at, new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * v, 0.14f, Color.white, 1f + Rnd() * 0.6f);
                        s.Glitter = true; s.SplitAt = Time.time + 0.5f + Rnd() * 0.5f; s.SplitN = 2;
                    }
                    break;
                case Kind.Heart:
                    n = (int)(56 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float t = i * 2f * Mathf.PI / n;
                        float hx = 16f * Mathf.Pow(Mathf.Sin(t), 3f);
                        float hy = 13f * Mathf.Cos(t) - 5f * Mathf.Cos(2f * t) - 2f * Mathf.Cos(3f * t) - Mathf.Cos(4f * t);
                        var s = Piece(r, at, new Vector2(hx, hy) * (sp / 17f), 0.2f, new Color(1f, 0.3f, 0.45f), 1.7f);
                        s.Drag = 0.2f; s.Grav = 1.5f;
                    }
                    break;
                case Kind.Star:
                    n = (int)(60 * sz);
                    for (int i = 0; i < n; i++)
                    {
                        float a = i * 2f * Mathf.PI / n;
                        float rr = 0.55f + 0.45f * Mathf.Abs(Mathf.Cos(a * 2.5f)); // пятиконечная звезда
                        var s = Piece(r, at, new Vector2(Mathf.Sin(a), Mathf.Cos(a)) * sp * rr, 0.2f, i % 3 == 0 ? Color.white : c1, 1.6f);
                        s.Drag = 0.22f; s.Grav = 2f;
                    }
                    break;
            }
            try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", Mathf.Min(1f, 0.35f * sz), 0f, 1.3f + Rnd() * 0.5f, false, true); } catch { }
            if (r.Type == Kind.Crackle || r.Type == Kind.Crossette)
                Planned.Add(new KeyValuePair<float, Action>(Time.time + 0.55f, () => { try { MonoBehaviourSingleton<AudioManager>.instance.PlaySfx("SFX_EXPLOSION", 0.18f, 0f, 2.2f, false, true); } catch { } }));
        }

        private static void Split(Spark p)
        {
            Vector3 at = p.Go.transform.position;
            float a0 = Rnd() * Mathf.PI;
            for (int i = 0; i < p.SplitN; i++)
            {
                float a = a0 + i * 2f * Mathf.PI / p.SplitN;
                var s = Make(p.Parent, p.Layer, p.SortLayer, p.Order, at, 0.15f, p.Glitter ? Pick() : p.C);
                s.V = p.V * 0.3f + new Vector2(Mathf.Cos(a), Mathf.Sin(a)) * 4f;
                s.Life = 0.7f + Rnd() * 0.3f; s.Drag = 0.3f;
            }
        }

        private static Spark Make(Transform parent, int layer, int sortLayer, int order, Vector3 at, float size, Color c)
        {
            var go = new GameObject("PurFirework");
            go.layer = layer;
            go.transform.SetParent(parent, true);
            go.transform.position = at;
            var ps = parent != null ? parent.lossyScale : Vector3.one;
            go.transform.localScale = new Vector3(size / Mathf.Max(0.001f, Mathf.Abs(ps.x)), size / Mathf.Max(0.001f, Mathf.Abs(ps.y)), 1f);
            var r = go.AddComponent<SpriteRenderer>();
            r.sprite = Dot();
            if (Mat() != null) r.sharedMaterial = Mat();
            r.sortingLayerID = sortLayer;
            r.sortingOrder = order;
            r.color = c;
            var s = new Spark { Go = go, R = r, Born = Time.time, C = c, Layer = layer, SortLayer = sortLayer, Order = order, Parent = parent, Size = 1f };
            Live.Add(s);
            return s;
        }

        private static void Step(float now, float dt)
        {
            for (int i = Live.Count - 1; i >= 0; i--)
            {
                if (i >= Live.Count) continue;
                var s = Live[i];
                if (s.Go == null) { Live.RemoveAt(i); continue; }
                float age = now - s.Born;
                if (s.Rocket && now >= s.BurstAt)
                {
                    Burst(s);
                    UnityEngine.Object.Destroy(s.Go);
                    Live.Remove(s);
                    continue;
                }
                if (s.SplitN > 0 && s.SplitAt > 0f && now >= s.SplitAt)
                {
                    Split(s);
                    UnityEngine.Object.Destroy(s.Go);
                    Live.Remove(s);
                    continue;
                }
                if (age > s.Life) { UnityEngine.Object.Destroy(s.Go); Live.Remove(s); continue; }
                s.V += new Vector2(0f, -s.Grav) * dt;
                if (s.Drag < 1f) s.V *= Mathf.Pow(s.Drag, dt);
                var p = s.Go.transform.position;
                s.Go.transform.position = new Vector3(p.x + s.V.x * dt, p.y + s.V.y * dt, p.z);
                if (s.TrailEvery > 0f && now >= s.NextTrail && Live.Count < 1600)
                {
                    s.NextTrail = now + s.TrailEvery;
                    var t = Make(s.Parent, s.Layer, s.SortLayer, s.Order - 1, s.Go.transform.position, s.Rocket ? 0.14f : 0.1f, s.TrailC);
                    t.V = s.V * 0.1f + new Vector2(Rnd() - 0.5f, Rnd() - 0.5f) * 0.6f;
                    t.Life = s.Rocket ? 0.45f : 0.55f; t.Grav = 1.5f; t.Drag = 0.2f;
                }
                if (s.Flash)
                {
                    float f = age / s.Life;
                    float sc = s.Size0 * (0.6f + 0.8f * f);
                    var ps = s.Parent != null ? s.Parent.lossyScale : Vector3.one;
                    s.Go.transform.localScale = new Vector3(sc / Mathf.Max(0.001f, Mathf.Abs(ps.x)), sc / Mathf.Max(0.001f, Mathf.Abs(ps.y)), 1f);
                    s.R.color = new Color(s.C.r, s.C.g, s.C.b, 0.9f * (1f - f));
                    continue;
                }
                float k = s.Rocket ? 1f : 1f - age / s.Life;
                bool twinkle = !s.Rocket && (s.Glitter ? age > 0.25f : age > s.Life * 0.6f) && Mathf.Repeat(now * 23f + i * 0.37f, 1f) < 0.35f;
                s.R.color = new Color(s.C.r, s.C.g, s.C.b, twinkle ? 0.15f : Mathf.Clamp01(k * 1.4f));
            }
        }

        private static Material Mat()
        {
            if (_mat == null) { var sh = Shader.Find("Sprites/Default"); if (sh != null) _mat = new Material(sh); }
            return _mat;
        }

        /// <summary>Мягкий кружок 1×1 единицу.</summary>
        private static Sprite Dot()
        {
            if (_dot != null && _dot.texture != null) return _dot;
            const int N = 32;
            var t = new Texture2D(N, N, TextureFormat.ARGB32, false);
            var px = new Color[N * N];
            for (int y = 0; y < N; y++)
                for (int x = 0; x < N; x++)
                {
                    float d = Mathf.Sqrt((x - N / 2f + 0.5f) * (x - N / 2f + 0.5f) + (y - N / 2f + 0.5f) * (y - N / 2f + 0.5f)) / (N / 2f);
                    float a = Mathf.Clamp01(1f - d);
                    px[y * N + x] = new Color(1f, 1f, 1f, a * a * (0.6f + 0.4f * a));
                }
            t.SetPixels(px);
            t.Apply();
            t.hideFlags = HideFlags.DontUnloadUnusedAsset;
            _dot = Sprite.Create(t, new Rect(0, 0, N, N), new Vector2(0.5f, 0.5f), N);
            _dot.hideFlags = HideFlags.DontUnloadUnusedAsset;
            return _dot;
        }

        public static void Write(Json j)
        {
            j.Obj().P("enabled", Enabled != null && Enabled.Value).P("shows", _shows).P("live", Live.Count).EndObj();
        }
    }
}
