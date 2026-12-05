using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using BepInEx;
using BepInEx.Configuration;
using BepInEx.Logging;
using HarmonyLib;
using InControl;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// PurBridge — Pur in Tricky Towers.
    /// 1) A virtual gamepad "Pur 01": the game treats it as a normal controller, so Pur joins like a person.
    /// 2) The live state of every tower as JSON on http://127.0.0.1:{port}/state, match events on /events.
    /// 3) PurBot plays her bricks (planner + gamepad), with skill, adaptive level and spells.
    /// 4) Online: in private/invite lobbies Pur is added as a second local player of this PC.
    /// 5) Test panel on http://127.0.0.1:{port}/.
    /// 6) «Обвал на соседа» (Topple.cs): блоки, улетевшие с башни, падают на башню другого игрока; F10.
    /// </summary>
    [BepInPlugin(Guid, "PurBridge", Version)]
    public class Plugin : BaseUnityPlugin
    {
        public const string Guid = "pur.bridge";
        public const string Version = "0.21.4";

        internal static Plugin I;
        internal static ManualLogSource Log;

        private ConfigEntry<bool> _attachDevice;
        private ConfigEntry<string> _deviceName;
        private ConfigEntry<int> _port;
        private ConfigEntry<string> _hotkeys;
        private ConfigEntry<bool> _runInBackground;
        private string _lastLoggedSlot;
        private ConfigEntry<float> _tapSeconds;
        private ConfigEntry<bool> _dumpFile;
        private ConfigEntry<bool> _botEnabled;
        private ConfigEntry<float> _botSkill;
        private ConfigEntry<bool> _botAdaptive;
        private ConfigEntry<string> _botSpells;
        internal ConfigEntry<string> OnlineJoin;
        internal ConfigEntry<int> OnlineWizard;

        internal readonly Bot.PurBot Bot = new Bot.PurBot();
        private readonly PurBridge.Bot.HumanRecorder _humans = new PurBridge.Bot.HumanRecorder();
        private readonly ReplayRecorder _replay = new ReplayRecorder();
        private ConfigEntry<bool> _recordReplays;
        private static string _replayDir;
        private ConfigEntry<bool> _recordHumans;
        private readonly Queue<Action> _mainActions = new Queue<Action>();
        private object _onlinePlayer;
        private int _readyPresses;
        private float _nextReadyAt;

        private PurDevice _device;
        private string _deviceSlot;

        // controllers seen in FixedUpdate during the last second = the live match
        internal static readonly Dictionary<AbstractGameController, float> SeenGames = new Dictionary<AbstractGameController, float>();
        internal static object CurrentMode;

        private readonly object _stateLock = new object();
        private string _latestState = "{}";
        private float _nextStateAt;
        private float _nextDumpAt;
        private float _nextSlotAt;
        private float _nextBotErrorLog;
        private bool _schemaLogged;

        private struct Cmd
        {
            public InputControlType Button;
            public float Seconds;
            public float At;     // realtime when to press
            public int HoldMode; // 0 tap/press, 1 hold on, 2 hold off, 3 release all
        }

        private readonly Queue<Cmd> _incoming = new Queue<Cmd>();
        private readonly List<Cmd> _scheduled = new List<Cmd>();
        private TcpListener _listener;
        private Thread _serverThread;
        private volatile bool _running;

        private void Awake()
        {
            I = this;
            Log = Logger;
            _attachDevice = Config.Bind("Device", "Attach", true, "Add Pur's virtual gamepad to the game.");
            _deviceName = Config.Bind("Device", "Name", "Pur 01", "Controller name shown to the game.");
            _tapSeconds = Config.Bind("Device", "TapSeconds", 0.06f, "How long a tap holds the button, seconds.");
            _port = Config.Bind("Bridge", "Port", 7777, "Local port for /state and /press (127.0.0.1 only).");
            _hotkeys = Config.Bind("Debug", "Hotkeys", "FKeys",
                "Test keys for Pur's gamepad. FKeys: F1 A (join/ok/rotate), F2 left, F3 right, F4 up (rotate), F5 down (hold = drop), F6 B (back/dark spell), F7 X (light spell), F8 Start. Numpad: 4/6 move, 8 rotate, 7 rotate left, 2 drop, 1/3 nudge, 5 A, 0 B, . X, + Start. Off: none. F9 always writes a state dump.");
            _dumpFile = Config.Bind("Debug", "DumpStateFile", true, "Every 2 s during a match write BepInEx/pur_state.json.");
            _botEnabled = Config.Bind("Bot", "Enabled", true, "Pur plays her bricks herself.");
            _botSkill = Config.Bind("Bot", "Skill", 0.6f, "0.1 weak … 1 strong.");
            _botAdaptive = Config.Bind("Bot", "Adaptive", true, "Play a bit worse when ahead of the opponent and better when behind.");
            _botSpells = Config.Bind("Bot", "Spells", "auto", "auto: Pur casts spells herself; manual: only on command (/spell); off.");
            _recordHumans = Config.Bind("Bot", "RecordHumans", true, "Record human players' bricks to pur_humans.jsonl (for learning from players).");
            OnlineJoin = Config.Bind("Online", "Join", "private",
                "Add Pur as a second local player in online lobbies. private: only when you invite friends or accept an invite; any: also public matchmaking; off.");
            OnlineWizard = Config.Bind("Online", "WizardId", -1, "Pur's character online (0-7), -1 = next after yours.");
            Bot.Enabled = _botEnabled.Value;
            Bot.Skill = _botSkill.Value;
            Bot.Adaptive = _botAdaptive.Value;
            Bot.SpellMode = _botSpells.Value;
            Bot.JournalPath = Path.Combine(Paths.BepInExRootPath, "pur_bot.jsonl");
            _humans.Path = _recordHumans.Value ? Path.Combine(Paths.BepInExRootPath, "pur_humans.jsonl") : null;
            _recordReplays = Config.Bind("Debug", "RecordReplays", true, "Record every match to BepInEx/pur_replays (viewer: http://127.0.0.1:7777/replay). The last 60 are kept.");
            _replayDir = Path.Combine(Paths.BepInExRootPath, "pur_replays");
            _replay.Dir = _replayDir;
            // weights fitted on human games (or edited by hand): mode.feature = value
            var weightsPath = Path.Combine(Paths.BepInExRootPath, "pur_weights.txt");
            try
            {
                // the current defaults, for reference; pur_weights.txt holds only overrides (edited or fitted ones)
                File.WriteAllText(Path.Combine(Paths.BepInExRootPath, "pur_weights.defaults.txt"),
                    "# PurBot " + Version + " default weights: mode.feature = value (race, survival, puzzle, other)\n" +
                    "# copy lines to pur_weights.txt to change them\n" + PurBridge.Bot.Weights.Default.ToText());
                if (File.Exists(weightsPath))
                {
                    var text = File.ReadAllText(weightsPath);
                    if (text.Contains("# defaults below; edit or replace with fitted ones"))
                    {
                        // an untouched copy of old defaults written by an earlier version: it would hide the new ones
                        File.Delete(weightsPath);
                        Log.LogInfo("Old default pur_weights.txt removed (defaults are in pur_weights.defaults.txt now)");
                    }
                    else
                    {
                        PurBridge.Bot.PurBot.CurrentWeights = PurBridge.Bot.Weights.Load(text);
                        Log.LogInfo("Bot weights loaded from pur_weights.txt");
                    }
                }
            }
            catch (Exception e) { Log.LogWarning("Weights: " + e.Message); }
            _runInBackground = Config.Bind("Bridge", "RunInBackground", true,
                "Keep the game and gamepads running when the game window is not focused (needed for the browser panel).");

            try
            {
                var harmony = new Harmony(Guid);
                Patches.Apply(harmony);
                Topple.Bind(Config, harmony);
                Barrel.Bind(Config, harmony);
                NextPreview.Bind(harmony);
                MenuButtons.Bind(Config);
                DarkSpells.Bind(Config, harmony);
                Cannon.Bind(Config);
                Luck.Bind(Config, harmony);
                PurSpells.Bind(Config, harmony);
                Ult.Bind(Config);
                Pur03Skin.Bind(Config);
                Health.Bind(Config, harmony);
                Fireworks.Bind(Config);
            }
            catch (Exception e)
            {
                Log.LogError("Harmony patches failed: " + e);
            }
            StartServer();
            Log.LogInfo("PurBridge " + Version + " loaded. Port " + _port.Value + ".");
        }

        private void OnDestroy()
        {
            try { _replay.Close(Time.realtimeSinceStartup); } catch { }
            _running = false;
            try { if (_listener != null) _listener.Stop(); } catch { }
        }

        private void Update()
        {
            float now = Time.realtimeSinceStartup;

            // attach the virtual gamepad once InControl is up
            if (_device == null && _attachDevice.Value && InControl.InputManager.IsSetup)
                AttachDevice();

            if (_runInBackground.Value)
            {
                if (!Application.runInBackground) Application.runInBackground = true;
                if (InControl.InputManager.SuspendInBackground)
                {
                    try
                    {
                        AccessTools.Property(typeof(InControl.InputManager), "SuspendInBackground").SetValue(null, false, null);
                        Log.LogInfo("InControl: input keeps working in background.");
                    }
                    catch (Exception e)
                    {
                        Log.LogWarning("Could not disable SuspendInBackground: " + e.Message);
                        _runInBackground.Value = false;
                    }
                }
            }

            HandleHotkeys();
            try { Topple.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Topple: " + e.Message); } }
            try { Barrel.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Barrel: " + e.Message); } }
            try { DarkSpells.Update(); } catch { }
            try { MenuButtons.Update(); } catch { }
            try { Cannon.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Cannon: " + e.Message); } }
            try { Luck.Update(); } catch { }
            try { VictoryShow.Update(); } catch { }
            try { NetSync.Update(); } catch { }
            try { PurSpells.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("PurSpells: " + e.Message); } }
            try { Ult.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Ult: " + e.Message); } }
            try { NetExtra.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("NetExtra: " + e.Message); } }
            try { Health.Update(); } catch { }
            try { Anthem.Update(); } catch { }
            try { Fireworks.Update(); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Fireworks: " + e.Message); } }

            // commands from the network thread
            lock (_incoming)
            {
                while (_incoming.Count > 0)
                {
                    var c = _incoming.Dequeue();
                    c.At = now - c.At; // At holds -delay; make it absolute
                    _scheduled.Add(c);
                }
            }
            for (int i = _scheduled.Count - 1; i >= 0; i--)
            {
                var c = _scheduled[i];
                if (c.At > now) continue;
                _scheduled.RemoveAt(i);
                if (_device == null) continue;
                switch (c.HoldMode)
                {
                    case 0: _device.Press(c.Button, c.Seconds); break;
                    case 1: _device.SetHeld(c.Button, true); break;
                    case 2: _device.SetHeld(c.Button, false); break;
                    case 3: _device.ReleaseAll(); break;
                }
            }

            // forget controllers that stopped updating (match over)
            var stale = new List<AbstractGameController>();
            foreach (var kv in SeenGames)
                if (now - kv.Value > 1.5f) stale.Add(kv.Key);
            foreach (var g in stale) SeenGames.Remove(g);

            lock (_mainActions)
                while (_mainActions.Count > 0)
                {
                    try { _mainActions.Dequeue()(); } catch (Exception e) { Log.LogWarning("Command failed: " + e.Message); }
                }

            if (now >= _nextSlotAt) { _nextSlotAt = now + 0.25f; _deviceSlot = FindDeviceSlot(); }
            Events.PurSlot = _deviceSlot;
            var live = new List<AbstractGameController>(SeenGames.Keys);
            try { Bot.Tick(now, live, CurrentMode, _device, _deviceSlot); }
            catch (Exception e) { Bot.Note = "ошибка: " + e.Message; if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Bot: " + e); } }
            OnlineReadyHelper(now);
            try { _humans.Tick(live, CurrentMode, _deviceSlot); } catch { }
            _replay.Enabled = _recordReplays.Value;
            try { _replay.Tick(now, live, CurrentMode, Bot, _deviceSlot); } catch (Exception e) { if (now >= _nextBotErrorLog) { _nextBotErrorLog = now + 5f; Log.LogWarning("Replay: " + e); } }

            if (now >= _nextStateAt)
            {
                _nextStateAt = now + 0.1f;
                if (_deviceSlot != _lastLoggedSlot)
                {
                    _lastLoggedSlot = _deviceSlot;
                    Log.LogInfo("Pur gamepad slot: " + (_deviceSlot ?? "none"));
                }
                var games = new List<AbstractGameController>(SeenGames.Keys);
                games.Sort((a, b) => string.CompareOrdinal(a.id, b.id));
                string state;
                try
                {
                    state = StateReader.Build(games, CurrentMode, _device, _deviceSlot, true, j =>
                    {
                        j.Key("bot");
                        Bot.Write(j);
                        j.Key("online").Obj().P("join", OnlineJoin.Value).P("inLobby", _onlinePlayer != null).EndObj();
                        j.Key("topple");
                        Topple.Write(j);
                        j.Key("barrel");
                        Barrel.Write(j);
                        j.Key("ult");
                        Ult.Write(j);
                        j.Key("darkSpells");
                        DarkSpells.Write(j);
                        j.Key("net2"); NetExtra.Write(j);
                        j.Key("health"); Health.Write(j);
                        j.Key("fireworks"); Fireworks.Write(j);
                        j.Key("cannon");
                        Cannon.Write(j);
                        j.Key("nextPreview");
                        NextPreview.Write(j);
                        j.Key("spells");
                        Luck.Write(j);
                        j.Key("purSpells");
                        PurSpells.Write(j);
                    });
                }
                catch (Exception e) { state = "{\"error\":\"" + e.GetType().Name + "\"}"; }
                lock (_stateLock) _latestState = state;

                // only snapshots with bricks on the towers are worth keeping (after the finish towers are emptied)
                bool hasBricks = HasBricks(games);
                if (hasBricks && !_schemaLogged)
                {
                    _schemaLogged = true;
                    try { Log.LogInfo("Schema:\n" + StateReader.Schema(games)); } catch (Exception e) { Log.LogWarning("Schema failed: " + e.Message); }
                }
                if (_dumpFile.Value && hasBricks && now >= _nextDumpAt)
                {
                    _nextDumpAt = now + 2f;
                    WriteDump(state, "pur_state.json");
                }
            }

            if (Input.GetKeyDown(KeyCode.F9))
            {
                string s;
                lock (_stateLock) s = _latestState;
                WriteDump(s, "pur_state_" + DateTime.Now.ToString("HHmmss") + ".json");
                Log.LogInfo("F9: state dumped. Games: " + SeenGames.Count + ", device slot: " + (_deviceSlot ?? "none"));
            }
        }

        internal string PurSlot { get { return _deviceSlot; } }

        /// <summary>pur / other / id игрока → локальная игра.</summary>
        private AbstractGameController ResolveSlot(string who)
        {
            var locals = new List<AbstractGameController>();
            foreach (var g in SeenGames.Keys) if (g is LocalGameController) locals.Add(g);
            if (who == "pur") return _deviceSlot != null ? global::PurBridge.Bot.PurBot.FindGame(locals, _deviceSlot) : null;
            if (who == "other")
            {
                var mine = _deviceSlot != null ? global::PurBridge.Bot.PurBot.FindGame(locals, _deviceSlot) : null;
                foreach (var g in locals) if (g != mine) return g;
                return null;
            }
            return global::PurBridge.Bot.PurBot.FindGame(locals, who);
        }

        /// <summary>Id, которым LocalGamePlayController называет игрока (_gameControllerId).</summary>
        internal static string GameSlotId(AbstractGameController g)
        {
            var lgpc = StateReader.F(g, "_localGamePlayController");
            return (lgpc != null ? StateReader.F(lgpc, "_gameControllerId") as string : null) ?? g.id;
        }

        private void LateUpdate()
        {
            try { Barrel.LateUpdate(); } catch { }
            try { Ult.LateUpdate(); } catch { }
            try { DarkSpells.LateUpdate(); } catch { }
            try { Cannon.LateUpdate(); } catch { }
            try { NextPreview.LateUpdate(); } catch { }
            try { Pur03Skin.LateUpdate(); } catch (Exception e) { Log.LogWarning("Pur03: " + e.Message); }
        }

        private void OnGUI()
        {
            try { Topple.OnGUI(); } catch { }
            try { Toast.OnGUI(); } catch { }
            try { PurSpells.OnGUI(); } catch { }
            try { MenuButtons.OnGUI(); } catch { }
        }

        /// <summary>In an online lobby Pur readies up with her A button (a few tries, a person would too).</summary>
        private void OnlineReadyHelper(float now)
        {
            if (_device == null || _deviceSlot == null || OnlineJoin.Value == "off") { _onlinePlayer = null; return; }
            NetPlayer np = null;
            try { np = NetPlayer.GetLocalPlayerById(_deviceSlot); } catch { }
            if (np == null) { _onlinePlayer = null; return; }
            if (!ReferenceEquals(np, _onlinePlayer))
            {
                _onlinePlayer = np;
                _readyPresses = 0;
                _nextReadyAt = now + 2f;
                Events.Add("online_joined", _deviceSlot, null);
                Log.LogInfo("[online] Pur is in the lobby as " + _deviceSlot);
            }
            bool ready = false;
            try { ready = np.ready; } catch { }
            if (!ready && SeenGames.Count == 0 && _readyPresses < 6 && now >= _nextReadyAt)
            {
                _device.Press(InputControlType.Action1, 0.08f);
                _readyPresses++;
                _nextReadyAt = now + 3f;
            }
        }

        private void OnMain(Action a)
        {
            lock (_mainActions) _mainActions.Enqueue(a);
        }

        private static bool HasBricks(List<AbstractGameController> games)
        {
            foreach (var g in games)
            {
                var tower = StateReader.F(g, "_tower") as Tower;
                if (tower != null && tower.towerParts != null && tower.towerParts.Count > 1) return true;
            }
            return false;
        }

        private void WriteDump(string state, string name)
        {
            try { File.WriteAllText(Path.Combine(Paths.BepInExRootPath, name), state); }
            catch (Exception e) { Log.LogWarning("Dump failed: " + e.Message); }
        }

        private void AttachDevice()
        {
            try
            {
                _device = new PurDevice(_deviceName.Value);
                InControl.InputManager.AttachDevice(_device);
                Log.LogInfo("Virtual gamepad '" + _deviceName.Value + "' attached.");
            }
            catch (Exception e)
            {
                Log.LogError("Attach failed: " + e);
                _device = null;
                _attachDevice.Value = false;
            }
        }

        private void DetachDevice()
        {
            try { InControl.InputManager.DetachDevice(_device); } catch (Exception e) { Log.LogWarning("Detach: " + e.Message); }
            _device = null;
            Log.LogInfo("Virtual gamepad detached.");
        }

        private string FindDeviceSlot()
        {
            if (_device == null) return null;
            try
            {
                var cm = MonoBehaviourSingleton<ControllerManager>.instance;
                if (cm == null) return null;
                var devices = cm.inputDevices;
                for (int i = 0; i < devices.Length; i++)
                    if (devices[i] == _device)
                        return i < ControllerManager.controllerNames.Length ? ControllerManager.controllerNames[i] : "SLOT_" + i;
            }
            catch { }
            return null;
        }

        private void HandleHotkeys()
        {
            if (_device == null) return;
            string scheme = _hotkeys.Value ?? "";
            if (scheme.Equals("FKeys", StringComparison.OrdinalIgnoreCase)) HandleFKeys();
            else if (scheme.Equals("Numpad", StringComparison.OrdinalIgnoreCase)) HandleNumpad();
        }

        private void HandleFKeys()
        {
            float tap = _tapSeconds.Value;
            if (Input.GetKeyDown(KeyCode.F1)) _device.Press(InputControlType.Action1, tap);
            if (Input.GetKeyDown(KeyCode.F2)) _device.Press(InputControlType.DPadLeft, tap);
            if (Input.GetKeyDown(KeyCode.F3)) _device.Press(InputControlType.DPadRight, tap);
            if (Input.GetKeyDown(KeyCode.F4)) _device.Press(InputControlType.DPadUp, tap);
            if (Input.GetKeyDown(KeyCode.F6)) _device.Press(InputControlType.Action2, tap);
            if (Input.GetKeyDown(KeyCode.F7)) _device.Press(InputControlType.Action3, tap);
            if (Input.GetKeyDown(KeyCode.F8)) _device.Press(InputControlType.Options, tap);
            // F5 = hold down; only touch the button on key edges so the browser panel can hold it too
            if (Input.GetKeyDown(KeyCode.F5)) _device.SetHeld(InputControlType.DPadDown, true);
            if (Input.GetKeyUp(KeyCode.F5)) _device.SetHeld(InputControlType.DPadDown, false);
        }

        private void HandleNumpad()
        {
            float tap = _tapSeconds.Value;
            if (Input.GetKeyDown(KeyCode.Keypad4)) _device.Press(InputControlType.DPadLeft, tap);
            if (Input.GetKeyDown(KeyCode.Keypad6)) _device.Press(InputControlType.DPadRight, tap);
            if (Input.GetKeyDown(KeyCode.Keypad8)) _device.Press(InputControlType.DPadUp, tap);
            if (Input.GetKeyDown(KeyCode.Keypad7)) _device.Press(InputControlType.LeftTrigger, tap);
            if (Input.GetKeyDown(KeyCode.Keypad9)) _device.Press(InputControlType.RightTrigger, tap);
            if (Input.GetKeyDown(KeyCode.Keypad1)) _device.Press(InputControlType.LeftBumper, tap);
            if (Input.GetKeyDown(KeyCode.Keypad3)) _device.Press(InputControlType.RightBumper, tap);
            if (Input.GetKeyDown(KeyCode.Keypad5)) _device.Press(InputControlType.Action1, tap);
            if (Input.GetKeyDown(KeyCode.Keypad0)) _device.Press(InputControlType.Action2, tap);
            if (Input.GetKeyDown(KeyCode.KeypadPeriod)) _device.Press(InputControlType.Action3, tap);
            if (Input.GetKeyDown(KeyCode.KeypadMinus)) _device.Press(InputControlType.Action4, tap);
            if (Input.GetKeyDown(KeyCode.KeypadPlus)) _device.Press(InputControlType.Options, tap);
            if (Input.GetKeyDown(KeyCode.Keypad2)) _device.SetHeld(InputControlType.DPadDown, true);
            if (Input.GetKeyUp(KeyCode.Keypad2)) _device.SetHeld(InputControlType.DPadDown, false);
        }

        // ---------------- local command server ----------------

        private void StartServer()
        {
            try
            {
                _listener = new TcpListener(IPAddress.Loopback, _port.Value);
                _listener.Start();
                _running = true;
                _serverThread = new Thread(ServerLoop) { IsBackground = true, Name = "PurBridgeServer" };
                _serverThread.Start();
            }
            catch (Exception e)
            {
                Log.LogError("Server failed to start on port " + _port.Value + ": " + e.Message);
            }
        }

        private void ServerLoop()
        {
            while (_running)
            {
                TcpClient client = null;
                try
                {
                    client = _listener.AcceptTcpClient();
                    client.ReceiveTimeout = 2000;
                    client.SendTimeout = 2000;
                    var stream = client.GetStream();
                    var reader = new StreamReader(stream, Encoding.ASCII);
                    string requestLine = reader.ReadLine() ?? "";
                    while (!string.IsNullOrEmpty(reader.ReadLine())) { }
                    string body;
                    string contentType = "application/json; charset=utf-8";
                    var p = requestLine.Split(' ');
                    if (p.Length >= 2 && (p[1] == "/" || p[1] == "/panel"))
                    {
                        body = Panel.Html;
                        contentType = "text/html; charset=utf-8";
                    }
                    else if (p.Length >= 2 && (p[1] == "/replay" || p[1].StartsWith("/replay?")))
                    {
                        body = ReplayViewer.Html;
                        contentType = "text/html; charset=utf-8";
                    }
                    else if (p.Length >= 2 && p[1].StartsWith("/replays/"))
                    {
                        body = ReplayFile(Uri.UnescapeDataString(p[1].Substring("/replays/".Length)));
                        contentType = "text/plain; charset=utf-8";
                    }
                    else body = Handle(requestLine);
                    var bytes = Encoding.UTF8.GetBytes(body);
                    var header = "HTTP/1.0 200 OK\r\nContent-Type: " + contentType + "\r\nCache-Control: no-store\r\nContent-Length: " + bytes.Length + "\r\nConnection: close\r\n\r\n";
                    var hb = Encoding.ASCII.GetBytes(header);
                    stream.Write(hb, 0, hb.Length);
                    stream.Write(bytes, 0, bytes.Length);
                    stream.Flush();
                }
                catch (Exception)
                {
                    if (!_running) break;
                }
                finally
                {
                    try { if (client != null) client.Close(); } catch { }
                }
            }
        }

        private static string ReplayFile(string name)
        {
            // only plain file names from the replay folder
            foreach (char ch in name)
                if (!(char.IsLetterOrDigit(ch) || ch == '_' || ch == '-' || ch == '.')) return "";
            if (!name.EndsWith(".jsonl") || name.Contains("..")) return "";
            var path = Path.Combine(_replayDir, name);
            if (!File.Exists(path)) return "";
            using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            using (var sr = new StreamReader(fs)) return sr.ReadToEnd();
        }

        private static string ReplayList()
        {
            var j = new Json().Obj().Key("files").Arr();
            try
            {
                if (Directory.Exists(_replayDir))
                {
                    var files = new List<string>(Directory.GetFiles(_replayDir, "*.jsonl"));
                    files.Sort(StringComparer.Ordinal);
                    foreach (var f in files) j.Str(Path.GetFileName(f));
                }
            }
            catch { }
            return j.EndArr().EndObj().ToString();
        }

        /// <summary>
        /// GET /state                      — live state JSON
        /// GET /press?b=DPadLeft&amp;ms=60     — tap or press a button
        /// GET /seq?b=DPadLeft,DPadLeft,Action1&amp;gap=90&amp;ms=60 — taps in a row
        /// GET /hold?b=DPadDown&amp;on=1       — hold / release
        /// GET /release                    — release everything
        /// GET /info                       — plugin version, port, button names
        /// </summary>
        private string Handle(string requestLine)
        {
            var parts = requestLine.Split(' ');
            if (parts.Length < 2) return "{\"error\":\"bad request\"}";
            string target = parts[1];
            string path = target;
            var q = new Dictionary<string, string>();
            int qi = target.IndexOf('?');
            if (qi >= 0)
            {
                path = target.Substring(0, qi);
                foreach (var kv in target.Substring(qi + 1).Split('&'))
                {
                    int e = kv.IndexOf('=');
                    if (e > 0) q[Uri.UnescapeDataString(kv.Substring(0, e))] = Uri.UnescapeDataString(kv.Substring(e + 1));
                }
            }
            switch (path)
            {
                case "/state":
                    lock (_stateLock) return _latestState;
                case "/replays":
                    return ReplayList();
                case "/info":
                    var j = new Json().Obj().P("plugin", "PurBridge").P("version", Version).P("port", _port.Value);
                    j.Key("buttons").Arr();
                    foreach (var b in PurDevice.Buttons) j.Str(b.ToString());
                    j.EndArr().EndObj();
                    return j.ToString();
                case "/press":
                {
                    InputControlType btn;
                    if (!TryButton(q, out btn)) return "{\"error\":\"unknown button\"}";
                    float sec = GetMs(q, "ms", _tapSeconds.Value * 1000f) / 1000f;
                    Enqueue(new Cmd { Button = btn, Seconds = sec, HoldMode = 0 }, 0f);
                    return "{\"ok\":true}";
                }
                case "/seq":
                {
                    string list;
                    if (!q.TryGetValue("b", out list)) return "{\"error\":\"no buttons\"}";
                    float sec = GetMs(q, "ms", _tapSeconds.Value * 1000f) / 1000f;
                    float gap = GetMs(q, "gap", 100f) / 1000f;
                    float delay = 0f;
                    foreach (var name in list.Split(','))
                    {
                        InputControlType btn;
                        if (!ParseButton(name.Trim(), out btn)) return "{\"error\":\"unknown button " + name + "\"}";
                        Enqueue(new Cmd { Button = btn, Seconds = sec, HoldMode = 0 }, delay);
                        delay += gap;
                    }
                    return "{\"ok\":true}";
                }
                case "/hold":
                {
                    InputControlType btn;
                    if (!TryButton(q, out btn)) return "{\"error\":\"unknown button\"}";
                    string on;
                    bool hold = !q.TryGetValue("on", out on) || on == "1" || on == "true";
                    Enqueue(new Cmd { Button = btn, HoldMode = hold ? 1 : 2 }, 0f);
                    return "{\"ok\":true}";
                }
                case "/release":
                    Enqueue(new Cmd { HoldMode = 3 }, 0f);
                    return "{\"ok\":true}";
                case "/events":
                {
                    string since;
                    int n = 0;
                    if (q.TryGetValue("since", out since)) int.TryParse(since, out n);
                    return Events.Since(n);
                }
                case "/spell":
                {
                    string kind;
                    q.TryGetValue("kind", out kind);
                    bool dark = kind == "dark";
                    OnMain(() => Bot.CastSpell(_device, dark));
                    return "{\"ok\":true}";
                }
                case "/bot":
                {
                    string v;
                    if (q.TryGetValue("on", out v)) { bool on = v == "1" || v == "true"; OnMain(() => { Bot.Enabled = on; _botEnabled.Value = on; }); }
                    if (q.TryGetValue("skill", out v))
                    {
                        float f;
                        if (float.TryParse(v, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out f))
                        {
                            f = Mathf.Clamp(f, 0.05f, 1f);
                            OnMain(() => { Bot.Skill = f; _botSkill.Value = f; });
                        }
                    }
                    if (q.TryGetValue("adaptive", out v)) { bool a = v == "1" || v == "true"; OnMain(() => { Bot.Adaptive = a; _botAdaptive.Value = a; }); }
                    if (q.TryGetValue("spells", out v) && (v == "auto" || v == "manual" || v == "off")) { string sm = v; OnMain(() => { Bot.SpellMode = sm; _botSpells.Value = sm; }); }
                    var jb = new Json();
                    Bot.Write(jb);
                    return jb.ToString();
                }
                case "/topple":
                {
                    // /topple?on=1|0  /topple?push=SLOT (или push=pur / push=other)  /topple?target=side|tallest|random
                    string v;
                    if (q.TryGetValue("on", out v)) { bool on = v == "1" || v == "true"; OnMain(() => Topple.SetEnabled(on)); }
                    if (q.TryGetValue("target", out v) && (v == "side" || v == "tallest" || v == "random")) { string tm = v; OnMain(() => Topple.Target.Value = tm); }
                    if (q.TryGetValue("push", out v))
                    {
                        string who = v;
                        OnMain(() =>
                        {
                            string slot = who;
                            if (who == "pur") slot = _deviceSlot;
                            else if (who == "other")
                            {
                                slot = null;
                                foreach (var g in SeenGames.Keys) if (g is LocalGameController && g.id != _deviceSlot) { slot = g.id; break; }
                            }
                            var err = slot != null ? Topple.Push(slot) : "нет такого игрока";
                            if (err != null) Log.LogInfo("[topple] push: " + err);
                        });
                    }
                    var jt = new Json();
                    Topple.Write(jt);
                    return jt.ToString();
                }
                case "/ult":
                {
                    // /ult?slot=SLOT|pur|other&dir=left|right|auto — применить; без slot — состояние
                    string v;
                    if (q.TryGetValue("slot", out v))
                    {
                        string who = v;
                        string dv;
                        int dir = q.TryGetValue("dir", out dv) ? (dv == "left" ? -1 : dv == "right" ? 1 : 0) : 0;
                        OnMain(() =>
                        {
                            var g = ResolveSlot(who);
                            var err = g != null ? Ult.Fire(g, dir) : "нет такого игрока";
                            if (err != null) Log.LogInfo("[ult] " + who + ": " + err);
                        });
                    }
                    if (q.TryGetValue("on", out v)) { bool on = v == "1" || v == "true"; OnMain(() => Ult.Enabled.Value = on); }
                    var ju = new Json();
                    Ult.Write(ju);
                    return ju.ToString();
                }
                case "/cannon":
                {
                    // /cannon?next=pur|other|ID|all[&type=cannon|he|kaz]  /cannon?emp=pur|other|ID[&s=25]
                    string v, ty, es;
                    var mach = Cannon.Machine.Cannon;
                    if (q.TryGetValue("type", out ty)) mach = ty == "he" ? Cannon.Machine.He : ty == "kaz" ? Cannon.Machine.Kaz : Cannon.Machine.Cannon;
                    if (q.TryGetValue("next", out v))
                    {
                        string who = v;
                        var m = mach;
                        OnMain(() =>
                        {
                            if (who == "all") { Cannon.GiveAll("(API)", m, true); return; }
                            var g = ResolveSlot(who);
                            if (g != null) Cannon.Give(GameSlotId(g), 1, m);
                        });
                    }
                    if (q.TryGetValue("emp", out v))
                    {
                        string who = v;
                        float sec = 0f;
                        if (!q.TryGetValue("s", out es) || !float.TryParse(es, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out sec)) sec = 0f;
                        OnMain(() =>
                        {
                            var g = ResolveSlot(who);
                            if (g != null) Cannon.Jam(GameSlotId(g), sec > 0f ? sec : Cannon.EmpSeconds.Value);
                        });
                    }
                    var jc = new Json();
                    Cannon.Write(jc);
                    return jc.ToString();
                }
                case "/luck":
                {
                    // /luck?slot=pur|other|ID&v=1.5
                    string v, sv;
                    float lv;
                    if (q.TryGetValue("slot", out sv) && q.TryGetValue("v", out v) && float.TryParse(v, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out lv))
                    {
                        string who = sv; float val = lv;
                        OnMain(() => { var g = ResolveSlot(who); if (g != null) Luck.Set(GameSlotId(g), val); });
                    }
                    var jl = new Json();
                    Luck.Write(jl);
                    return jl.ToString();
                }
                case "/barrel":
                {
                    // /barrel?next=SLOT|pur|other|all  /barrel?boom=1  /barrel?on=1|0  /barrel?chance=0.06
                    string v;
                    if (q.TryGetValue("on", out v)) { bool on = v == "1" || v == "true"; OnMain(() => Barrel.Enabled.Value = on); }
                    float fc;
                    if (q.TryGetValue("chance", out v) && float.TryParse(v, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out fc))
                    { float c2 = Mathf.Clamp01(fc); OnMain(() => Barrel.Chance.Value = c2); }
                    if (q.TryGetValue("next", out v))
                    {
                        string who = v;
                        OnMain(() =>
                        {
                            if (who == "all") { Barrel.Force(null); return; }
                            var g = ResolveSlot(who);
                            Barrel.Force(g != null ? GameSlotId(g) : null);
                        });
                    }
                    if (q.TryGetValue("boom", out v)) OnMain(() => Barrel.DetonateAll());
                    var jb2 = new Json();
                    Barrel.Write(jb2);
                    return jb2.ToString();
                }
                case "/online":
                {
                    string v;
                    if (q.TryGetValue("join", out v) && (v == "off" || v == "private" || v == "any")) { string jm = v; OnMain(() => OnlineJoin.Value = jm); }
                    return "{\"join\":\"" + (q.ContainsKey("join") ? q["join"] : OnlineJoin.Value) + "\"}";
                }
                case "/say":
                {
                    string text;
                    if (!q.TryGetValue("text", out text) || string.IsNullOrEmpty(text)) return "{\"error\":\"no text\"}";
                    float sec = GetMs(q, "ms", 4200f) / 1000f;
                    string shown = text.Length > 140 ? text.Substring(0, 137) + "..." : text;
                    OnMain(() => Toast.Show("Пур: " + shown, new Color(0.5f, 0.82f, 0.73f), sec));
                    return "{\"ok\":true}";
                }
                default:
                    return "{\"error\":\"unknown path\",\"paths\":[\"/\",\"/state\",\"/events\",\"/say\",\"/bot\",\"/spell\",\"/ult\",\"/cannon\",\"/luck\",\"/barrel\",\"/online\",\"/topple\",\"/replay\",\"/replays\",\"/info\",\"/press\",\"/seq\",\"/hold\",\"/release\"]}";
            }
        }

        // delays are relative; the main thread converts them to absolute time when it picks them up
        private void Enqueue(Cmd c, float delay)
        {
            c.At = -delay; // negative marks "relative"
            lock (_incoming) _incoming.Enqueue(c);
        }

        private static bool TryButton(Dictionary<string, string> q, out InputControlType btn)
        {
            btn = InputControlType.None;
            string name;
            return q.TryGetValue("b", out name) && ParseButton(name, out btn);
        }

        private static bool ParseButton(string name, out InputControlType btn)
        {
            btn = InputControlType.None;
            foreach (var b in PurDevice.Buttons)
                if (string.Equals(b.ToString(), name, StringComparison.OrdinalIgnoreCase)) { btn = b; return true; }
            return false;
        }

        private static float GetMs(Dictionary<string, string> q, string key, float def)
        {
            string v;
            float f;
            if (q.TryGetValue(key, out v) && float.TryParse(v, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out f))
                return Mathf.Clamp(f, 10f, 5000f);
            return def;
        }
    }
}
