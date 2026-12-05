using System;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Поведение Пур на победном экране (с 0.17): если её волшебник — победитель (AbstractWizard.winner),
    /// она хохочет, радуется, бьёт молниями вокруг своей башни и прохаживается влево-вправо на облаке.
    /// Если проиграла — вздрагивает, потом злорадно-обиженно смеётся. Один раз за матч.
    /// </summary>
    internal static class VictoryShow
    {
        private static AbstractWizard _wiz;
        private static AbstractGameController _game;
        private static float _start = -1f, _nextBolt, _boltOff;
        private static bool _won, _done;
        private static Transform _move;
        private static Vector3 _home;
        private static int _step;

        public static void Update()
        {
            if (Plugin.SeenGames.Count == 0) { Reset(); return; }
            if (_done && _start < 0f) return;
            string pur = Plugin.I != null ? Plugin.I.PurSlot : null;
            if (pur == null) return;
            float now = Time.time;
            if (_start < 0f)
            {
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    if (Bot.PurBot.FindGame(new System.Collections.Generic.List<AbstractGameController> { g }, pur) == null) continue;
                    var w = StateReader.F(g, "_wizard") as AbstractWizard;
                    if (w == null) return;
                    bool allDone = true;
                    foreach (var o in Plugin.SeenGames.Keys) if (!o.finished) { allDone = false; break; }
                    if (!w.winner && !allDone) return;
                    _wiz = w; _game = g; _won = w.winner; _start = now; _step = 0; _nextBolt = now + 1.6f;
                    var c = StateReader.F(w, "_wizardContainer") as GameObject;
                    _move = c != null ? c.transform : null;
                    if (_move != null) _home = _move.localPosition;
                    Events.Add("victory_show", Events.PurSlot, _won ? "won" : "lost");
                    return;
                }
                return;
            }
            float t = now - _start;
            try
            {
                var anim = _wiz.animationController;
                if (_won)
                {
                    if (_step == 0) { anim.LaughHard(true); _step = 1; }
                    else if (_step == 1 && t > 1.4f) { anim.Cheer(); _step = 2; }
                    else if (_step == 2 && t > 3.6f) { anim.Laugh(true); _step = 3; }
                    else if (_step == 3 && t > 5.5f) { anim.Cheer(); _step = 4; }
                    // молнии вокруг башни
                    if (t < 6f && now >= _nextBolt)
                    {
                        var lc = _wiz.lightningController;
                        if (_boltOff > 0f) { lc.Hide(); _boltOff = 0f; _nextBolt = now + 0.5f; }
                        else
                        {
                            float cx = Topple.CenterX(_game);
                            var tw = StateReader.F(_game, "_tower") as Tower; float top = tw != null ? Topple.TopY(tw, null) : 0f; if (top < -1000f) top = 0f;
                            lc.Show(new Vector3(cx + UnityEngine.Random.Range(-3f, 3f), top + UnityEngine.Random.Range(0.5f, 3f), 0f));
                            _boltOff = 1f; _nextBolt = now + 0.35f;
                        }
                    }
                    // прохаживается на облаке
                    if (_move != null && t < 6.5f)
                        _move.localPosition = _home + new Vector3(Mathf.Sin(t * 2.2f) * 0.7f * Mathf.Clamp01(t) * Mathf.Clamp01(6.5f - t), 0f, 0f);
                }
                else
                {
                    if (_step == 0) { anim.Startle(true); _step = 1; }
                    else if (_step == 1 && t > 1.2f) { anim.LaughEvil(true); _step = 2; }
                }
            }
            catch (Exception e) { Plugin.Log.LogWarning("[victory] " + e.Message); _step = 99; }
            if (t > 7f) Finish();
        }

        private static void Finish()
        {
            try { if (_move != null) _move.localPosition = _home; } catch { }
            try { if (_won && _wiz != null && _boltOff > 0f) _wiz.lightningController.Hide(); } catch { }
            _start = -1f; _done = true;
        }

        private static void Reset()
        {
            if (_start >= 0f) Finish();
            _done = false; _start = -1f; _wiz = null; _game = null; _move = null; _boltOff = 0f;
        }
    }
}
