using System;
using BepInEx.Configuration;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Кнопки в меню (вне матча, вверху справа) и клавиши (с 0.19.4):
    ///  • «Пур в сети» — добавлять ли Пур вторым игроком в сетевое лобби (Online.Join: off ↔ private/any).
    ///    Действует при следующем входе в лобби (уже собранное лобби игра не перестраивает).
    ///  • «Режим машин» — выживание с машинами (Cannon.MachineMode); у друга включается тоже (NetSync kind 8).
    ///  • «Выбор заклинаний» — выбор из 3–4 светлых (PurSpells.Choice); с 0.20 по умолчанию выключен.
    /// </summary>
    internal static class MenuButtons
    {
        internal static ConfigEntry<string> PurKey;
        private static ConfigEntry<string> _lastJoin;
        private static KeyCode _key = KeyCode.None;
        private static string _keyText;
        private static GUIStyle _style;

        public static void Bind(ConfigFile cfg)
        {
            PurKey = cfg.Bind("Online", "ToggleKey", "PageDown", "Клавиша: Пур в сетевой игре вкл/выкл (со следующего входа в лобби). Off — без клавиши.");
            _lastJoin = cfg.Bind("Online", "LastJoin", "private", "Каким был Online.Join до выключения кнопкой (чтобы вернуть).");
        }

        public static bool PurOnline { get { var p = Plugin.I; return p != null && p.OnlineJoin.Value != "off"; } }

        public static void TogglePur()
        {
            var p = Plugin.I;
            if (p == null) return;
            if (p.OnlineJoin.Value != "off") { _lastJoin.Value = p.OnlineJoin.Value; p.OnlineJoin.Value = "off"; }
            else p.OnlineJoin.Value = string.IsNullOrEmpty(_lastJoin.Value) || _lastJoin.Value == "off" ? "private" : _lastJoin.Value;
            Toast.Show("Пур в сетевой игре: " + (PurOnline ? "ВКЛ" : "ВЫКЛ") + " (со следующего входа в лобби)", new Color(0.5f, 0.85f, 0.75f));
        }

        public static void Update()
        {
            if (PurKey == null) return;
            if (PurKey.Value != _keyText)
            {
                _keyText = PurKey.Value;
                _key = KeyCode.None;
                if (!string.IsNullOrEmpty(_keyText) && !_keyText.Equals("Off", StringComparison.OrdinalIgnoreCase))
                    try { _key = (KeyCode)Enum.Parse(typeof(KeyCode), _keyText.Trim(), true); } catch { _key = KeyCode.None; }
            }
            if (_key != KeyCode.None && Input.GetKeyDown(_key)) TogglePur();
        }

        public static void OnGUI()
        {
            if (Plugin.SeenGames.Count > 0) return; // только в меню и лобби
            if (_style == null)
            {
                _style = new GUIStyle(GUI.skin.button) { fontSize = 13, alignment = TextAnchor.MiddleCenter };
                _style.normal.textColor = Color.white;
            }
            float w = 210f, h = 28f, x = Screen.width - w - 10f, y = 10f;
            var old = GUI.color;
            GUI.color = PurOnline ? new Color(0.5f, 1f, 0.8f) : new Color(1f, 1f, 1f, 0.8f);
            if (GUI.Button(new Rect(x, y, w, h), "Пур в сети: " + (PurOnline ? "ВКЛ" : "ВЫКЛ") + "  [" + _keyText + "]", _style)) TogglePur();
            bool mm = Cannon.MachineMode != null && Cannon.MachineMode.Value;
            GUI.color = mm ? new Color(1f, 0.85f, 0.35f) : new Color(1f, 1f, 1f, 0.8f);
            if (GUI.Button(new Rect(x, y + h + 6f, w, h), "Режим «Машины»: " + (mm ? "ВКЛ" : "ВЫКЛ") + (Cannon.RemoteMode ? " (у друга ВКЛ)" : "") + "  [" + (Cannon.ModeKey != null ? Cannon.ModeKey.Value : "") + "]", _style))
                Cannon.SetMode(!mm, false);
            bool ch = PurSpells.ChoiceOn != null && PurSpells.ChoiceOn.Value;
            GUI.color = ch ? new Color(0.75f, 0.8f, 1f) : new Color(1f, 1f, 1f, 0.8f);
            if (GUI.Button(new Rect(x, y + 2f * (h + 6f), w, h), "Выбор заклинаний: " + (ch ? "ВКЛ" : "ВЫКЛ"), _style) && PurSpells.ChoiceOn != null)
            {
                PurSpells.ChoiceOn.Value = !ch;
                Toast.Show("Выбор из нескольких светлых заклинаний: " + (PurSpells.ChoiceOn.Value ? "ВКЛ" : "ВЫКЛ"), new Color(0.75f, 0.8f, 1f));
            }
            GUI.color = old;
        }
    }
}
