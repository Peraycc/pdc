using System;
using System.Reflection;
using HarmonyLib;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Minimal hooks: which controllers are live, which game mode is current, and key events for the log.
    /// Each patch is applied separately so one failure does not disable the rest.
    /// </summary>
    internal static class Patches
    {
        public static void Apply(Harmony h)
        {
            Try(h, AccessTools.Method(typeof(AbstractGameController), "FixedUpdate"), "GameFixedUpdate");
            foreach (var ctor in AccessTools.GetDeclaredConstructors(typeof(AbstractGameMode)))
                Try(h, ctor, "ModeCtor");
            Try(h, AccessTools.Method(typeof(AbstractGamePlayController), "_OnPlaceBrick"), "PlaceBrick");
            Try(h, AccessTools.Method(typeof(AbstractGamePlayController), "_OnLoseBrick"), "LoseBrick");
            Try(h, AccessTools.Method(typeof(AbstractGamePlayController), "_OnSpellCast"), "SpellCast");
            Try(h, AccessTools.Method(typeof(AbstractGameController), "FinishGame"), "FinishGame");
            TryPrefix(h, AccessTools.Method(typeof(OnlineLobbyStateController), "_OnStateLoaded"), "OnlineLobbyLoaded");
            Try(h, AccessTools.Method(typeof(PlayerSlotComponent), "_OnPlayerJoined"), "PlayerJoined");
            Try(h, AccessTools.Method(typeof(PlayerSlotComponent), "_OnPlayerLeft"), "PlayerLeft");
            Try(h, AccessTools.Method(typeof(RemoteGamePlayController), "SetBrickPlaced"), "RemotePlaced");
            Try(h, AccessTools.Method(typeof(RemoteGamePlayController), "SetBrickLost"), "RemoteLost");
            foreach (var ctor in AccessTools.GetDeclaredConstructors(typeof(FloatingSpellOrb)))
                Try(h, ctor, "OrbCtor");
            foreach (var ctor in AccessTools.GetDeclaredConstructors(typeof(HomingBalloonOrb)))
                Try(h, ctor, "BalloonCtor");
        }

        /// <summary>The balloon of the dark SLOW spell: rises from above the tower and homes in on the falling brick.</summary>
        public static readonly System.Collections.Generic.List<HomingBalloonOrb> Balloons = new System.Collections.Generic.List<HomingBalloonOrb>();

        private static void BalloonCtor(HomingBalloonOrb __instance)
        {
            lock (Balloons)
            {
                if (Balloons.Count > 20) Balloons.RemoveAt(0);
                Balloons.Add(__instance);
            }
        }

        /// <summary>Floating spell orbs (the extra life): only the falling brick catches them.</summary>
        public static readonly System.Collections.Generic.List<FloatingSpellOrb> Orbs = new System.Collections.Generic.List<FloatingSpellOrb>();

        private static void OrbCtor(FloatingSpellOrb __instance)
        {
            lock (Orbs)
            {
                if (Orbs.Count > 20) Orbs.RemoveAt(0);
                Orbs.Add(__instance);
            }
            Events.Add("orb", null, "spawned");
        }

        private static MethodInfo _getControllerId;

        private static string SlotController(object slot)
        {
            try
            {
                if (_getControllerId == null) _getControllerId = AccessTools.Method(typeof(PlayerSlotComponent), "_GetControllerId");
                return _getControllerId.Invoke(slot, null) as string;
            }
            catch { return "?"; }
        }

        private static void PlayerJoined(object __instance)
        {
            var id = SlotController(__instance);
            Plugin.Log.LogInfo("[lobby] joined: " + id);
            Events.Add("lobby_join", id, null);
        }

        private static void PlayerLeft(object __instance)
        {
            var id = SlotController(__instance);
            Plugin.Log.LogInfo("[lobby] left: " + id);
            Events.Add("lobby_leave", id, null);
        }

        private static void Try(Harmony h, MethodBase target, string postfix)
        {
            if (target == null)
            {
                Plugin.Log.LogWarning("Hook target not found for " + postfix);
                return;
            }
            try
            {
                h.Patch(target, postfix: new HarmonyMethod(typeof(Patches), postfix));
            }
            catch (Exception e)
            {
                Plugin.Log.LogWarning("Hook " + postfix + " failed: " + e.Message);
            }
        }

        private static void TryPrefix(Harmony h, MethodBase target, string prefix)
        {
            if (target == null)
            {
                Plugin.Log.LogWarning("Hook target not found for " + prefix);
                return;
            }
            try
            {
                h.Patch(target, prefix: new HarmonyMethod(typeof(Patches), prefix));
            }
            catch (Exception e)
            {
                Plugin.Log.LogWarning("Hook " + prefix + " failed: " + e.Message);
            }
        }

        /// <summary>
        /// Before the online lobby is built: add Pur's controller as a second local player of this PC.
        /// The game's network code already supports several local players per connection
        /// (NetManager adds GameSetupData.inputs.Length players); the menus just never offer it.
        /// </summary>
        private static void OnlineLobbyLoaded(object __instance)
        {
            try
            {
                var p = Plugin.I;
                if (p == null) return;
                string join = p.OnlineJoin.Value;
                string slot = p.PurSlot;
                if (join == "off" || slot == null) return;
                var setup = StateReader.F(__instance, "_gameSetup") as GameSetupData;
                if (setup == null || setup.inputs == null || setup.inputs.Length == 0) return;
                if (Array.IndexOf(setup.inputs, slot) >= 0 || setup.inputs.Length >= 4) return;
                bool isPrivate = setup.privateGame || (int)setup.inviteMode != 0;
                if (join == "private" && !isPrivate)
                {
                    Plugin.Log.LogInfo("[online] public matchmaking: Pur stays out (Online.Join = private)");
                    return;
                }
                var inputs = new System.Collections.Generic.List<string>(setup.inputs);
                inputs.Add(slot);
                setup.inputs = inputs.ToArray();
                int idx = inputs.Count - 1;
                if (setup.selectedWizardIds == null) setup.selectedWizardIds = new System.Collections.Generic.Dictionary<int, int>();
                int userWizard = setup.selectedWizardIds.ContainsKey(0) ? setup.selectedWizardIds[0] : 0;
                int wizard = p.OnlineWizard.Value >= 0 ? p.OnlineWizard.Value : (userWizard + 1) % 8;
                setup.selectedWizardIds[idx] = wizard;
                Plugin.Log.LogInfo("[online] Pur added as local player " + idx + " (" + slot + "), wizard " + wizard + ", invite mode " + setup.inviteMode + ", private " + setup.privateGame);
                Events.Add("online_lobby", slot, "added as local player " + idx);
            }
            catch (Exception e)
            {
                Plugin.Log.LogWarning("[online] could not add Pur: " + e.Message);
            }
        }

        private static void GameFixedUpdate(AbstractGameController __instance)
        {
            Plugin.SeenGames[__instance] = Time.realtimeSinceStartup;
        }

        private static void ModeCtor(object __instance)
        {
            Plugin.CurrentMode = __instance;
            Plugin.Log.LogInfo("Game mode: " + __instance.GetType().Name);
            Events.Add("mode", null, __instance.GetType().Name);
        }

        private static string Who(object gamePlayController)
        {
            var id = StateReader.F(gamePlayController, "_gameControllerId") as string;
            if (id != null) return id;
            // a player over the network: find the game it belongs to
            foreach (var g in Plugin.SeenGames.Keys)
                if (ReferenceEquals(StateReader.F(g, "_remoteGamePlayController"), gamePlayController) ||
                    ReferenceEquals(StateReader.F(g, "_remoteRoofController"), gamePlayController) ||
                    ReferenceEquals(StateReader.F(g, "_roofController"), gamePlayController))
                    return g.id;
            return gamePlayController.GetType().Name;
        }

        private static void RemotePlaced(object __instance, Brick brick) { PlaceBrick(__instance, brick); }

        private static void RemoteLost(object __instance, Brick brick, bool countBrickLost) { if (countBrickLost) LoseBrick(__instance, brick); }

        private static void PlaceBrick(object __instance, Brick brick)
        {
            Plugin.Log.LogInfo("[event] place " + Who(__instance) + " " + (brick != null ? brick.resourceId : "?"));
            Events.Add("place", Who(__instance), brick != null ? brick.resourceId : null);
        }

        private static void LoseBrick(object __instance, Brick brick)
        {
            Plugin.Log.LogInfo("[event] lose " + Who(__instance) + " " + (brick != null ? brick.resourceId : "?"));
            Events.Add("lose", Who(__instance), brick != null ? brick.resourceId : null);
        }

        private static void SpellCast(object __instance, string spellName)
        {
            Plugin.Log.LogInfo("[event] spell " + Who(__instance) + " " + spellName);
            Events.Add("spell", Who(__instance), spellName);
        }

        private static void FinishGame(AbstractGameController __instance)
        {
            Plugin.Log.LogInfo("[event] finish " + __instance.id);
            Events.Add("finish", __instance.id, null);
        }
    }
}
