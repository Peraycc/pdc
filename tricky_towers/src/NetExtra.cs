using System;
using System.Collections.Generic;
using System.Text;
using BepInEx.Configuration;
using UnityEngine;
using UnityEngine.Networking;

namespace PurBridge
{
    /// <summary>
    /// Сетевые добавки 0.21 (сообщения ToppleNet):
    ///  Kind 9  — настройки хоста. Хост в начале каждого сетевого матча рассылает игровые настройки мода
    ///            (разделы ниже, без клавиш и личных настроек вида). Клиент применяет их в памяти, не записывая
    ///            в свой файл, и возвращает свои, когда соединение закончилось.
    ///  Kind 10 — состояние моих бочек и машин для друга: помехи, сломан, окаменела, лёд (у друга модификаторов нет).
    ///  Kind 11 — ульта: «зажал/заряжаю» (гимн и туча у друга), «выстрелил» (сброс заряда), «отпустил».
    /// </summary>
    internal static class NetExtra
    {
        private static readonly string[] Sections = { "Topple", "Barrel", "DarkSpells", "PurSpells", "Spells", "Machines", "Cannon", "Ult", "Health" };
        private static readonly string[] SkipKeys = { "GamepadY", "CloudIndicator", "ChargedIsBlack", "AnthemVolume", "AnthemFile" };

        // ---------------- настройки хоста ----------------

        private static bool _wasReady;
        private static readonly Dictionary<ConfigDefinition, string> Saved = new Dictionary<ConfigDefinition, string>();
        private static bool _savedSaveFlag = true;
        private static int _applied;
        private static string _note;

        private static bool Synced(ConfigDefinition d)
        {
            if (Array.IndexOf(Sections, d.Section) < 0) return false;
            if (d.Key.EndsWith("Key") || Array.IndexOf(SkipKeys, d.Key) >= 0) return false;
            return true;
        }

        private static void SendConfig()
        {
            var cfg = Plugin.I != null ? Plugin.I.Config : null;
            if (cfg == null) return;
            var chunks = new List<string>();
            var sb = new StringBuilder();
            int n = 0;
            foreach (var kv in cfg)
            {
                if (!Synced(kv.Key)) continue;
                string line = kv.Key.Section + "\t" + kv.Key.Key + "\t" + kv.Value.GetSerializedValue();
                if (sb.Length + line.Length + 1 > 700) { chunks.Add(sb.ToString()); sb.Length = 0; }
                if (sb.Length > 0) sb.Append('\n');
                sb.Append(line);
                n++;
            }
            if (sb.Length > 0) chunks.Add(sb.ToString());
            for (int i = 0; i < chunks.Count; i++)
                ToppleNet.SendRaw(new ToppleMessage { Kind = 9, Res = chunks[i], Hops = i, On = i == chunks.Count - 1 });
            _note = "разослал " + n + " настроек (" + chunks.Count + " сообщ.)";
            Plugin.Log.LogInfo("[net] host config: " + _note);
        }

        internal static void ReceiveConfig(ToppleMessage m)
        {
            if (NetworkServer.active) return; // хост сам себе не клиент
            var cfg = Plugin.I != null ? Plugin.I.Config : null;
            if (cfg == null || string.IsNullOrEmpty(m.Res)) return;
            if (Saved.Count == 0) { _savedSaveFlag = cfg.SaveOnConfigSet; }
            cfg.SaveOnConfigSet = false; // настройки хоста — только в памяти, файл друга не трогаем
            int changed = 0;
            foreach (var line in m.Res.Split('\n'))
            {
                var p = line.Split('\t');
                if (p.Length < 3) continue;
                var def = new ConfigDefinition(p[0], p[1]);
                if (!Synced(def)) continue;
                ConfigEntryBase e;
                if (!((IDictionary<ConfigDefinition, ConfigEntryBase>)cfg).TryGetValue(def, out e) || e == null) continue;
                string mine = e.GetSerializedValue();
                if (mine == p[2]) continue;
                if (!Saved.ContainsKey(def)) Saved[def] = mine;
                try { e.SetSerializedValue(p[2]); changed++; } catch { }
            }
            _applied += changed;
            if (m.On)
            {
                _note = "настройки хоста: изменено " + _applied;
                Plugin.Log.LogInfo("[net] " + _note);
                if (_applied > 0) Toast.Show("Настройки игры — как у хоста (" + _applied + ")", new Color(0.6f, 0.85f, 1f));
                _applied = 0;
            }
        }

        private static void RestoreConfig()
        {
            if (Saved.Count == 0) return;
            var cfg = Plugin.I != null ? Plugin.I.Config : null;
            if (cfg == null) { Saved.Clear(); return; }
            foreach (var kv in Saved)
            {
                ConfigEntryBase e;
                if (((IDictionary<ConfigDefinition, ConfigEntryBase>)cfg).TryGetValue(kv.Key, out e) && e != null) try { e.SetSerializedValue(kv.Value); } catch { }
            }
            Plugin.Log.LogInfo("[net] свои настройки возвращены (" + Saved.Count + ")");
            Saved.Clear();
            cfg.SaveOnConfigSet = _savedSaveFlag;
        }

        // ---------------- состояние бочек и машин ----------------

        private static float _nextStatus, _lastFull;
        private static string _lastStatus = "";

        private static void SendStatus(float now)
        {
            if (now < _nextStatus) return;
            _nextStatus = now + 0.5f;
            var list = new List<KeyValuePair<Brick, string>>();
            Cannon.CollectStatus(list);
            Barrel.CollectStatus(list);
            var sb = new StringBuilder();
            foreach (var kv in list)
            {
                uint id = 0;
                try
                {
                    var ni = kv.Key.hasGameObject && kv.Key.gameObject != null ? kv.Key.gameObject.GetComponent<NetworkIdentity>() : null;
                    if (ni != null) id = ni.netId.Value;
                }
                catch { }
                if (id == 0) continue;
                if (sb.Length > 0) sb.Append(';');
                sb.Append(id).Append(':').Append(kv.Value);
                if (sb.Length > 900) break;
            }
            string s = sb.ToString();
            if (s == _lastStatus && now - _lastFull < 3f) return;
            _lastStatus = s;
            _lastFull = now;
            if (s.Length == 0) return;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 10, Res = s });
        }

        internal static void ReceiveStatus(ToppleMessage m)
        {
            if (string.IsNullOrEmpty(m.Res)) return;
            foreach (var part in m.Res.Split(';'))
            {
                int c = part.IndexOf(':');
                if (c <= 0) continue;
                uint id;
                if (!uint.TryParse(part.Substring(0, c), out id)) continue;
                string flags = part.Substring(c + 1);
                GameObject go = null;
                try
                {
                    var nid = new NetworkInstanceId(id);
                    go = NetworkServer.active ? NetworkServer.FindLocalObject(nid) : ClientScene.FindLocalObject(nid);
                }
                catch { }
                if (go == null) continue;
                var b = NetSync.FindBrick(go);
                if (b == null) continue;
                if (!Cannon.ApplyStatus(b, flags)) Barrel.ApplyStatus(b, flags);
            }
        }

        // ---------------- ульта ----------------

        internal static void SendUlt(AbstractGameController g, string what, float value)
        {
            if (!ToppleNet.Ready || g == null) return;
            uint id = ToppleNet.NetIdOf(g);
            if (id == 0) return;
            ToppleNet.SendRaw(new ToppleMessage { Kind = 11, From = id, Res = what, Rel = value });
        }

        internal static void ReceiveUlt(ToppleMessage m)
        {
            var g = NetSync.GameByNetId(m.From);
            if (g == null || g is LocalGameController) return;
            Ult.RemoteEvent(g, m.Res, m.Rel);
        }

        // ---------------- каждый кадр ----------------

        public static void Update()
        {
            bool ready = ToppleNet.Ready;
            if (ready && !_wasReady && NetworkServer.active) { try { SendConfig(); } catch (Exception e) { Plugin.Log.LogWarning("[net] config: " + e.Message); } }
            _wasReady = ready;
            if (ready) { try { SendStatus(Time.realtimeSinceStartup); } catch { } }
            // соединение закончилось — вернуть свои настройки
            bool connected = false;
            try { connected = NetworkClient.active || NetworkServer.active; } catch { }
            if (!connected && Saved.Count > 0) RestoreConfig();
        }

        public static void Write(Json j)
        {
            j.Obj().P("hostOverrides", Saved.Count).P("note", _note).P("status", _lastStatus).EndObj();
        }
    }
}
