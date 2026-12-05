using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using InControl;
using UnityEngine;

namespace PurBridge.Bot
{
    /// <summary>
    /// Pur's hands: when a new brick appears for her slot, plans a placement and plays it
    /// through her virtual gamepad like a person would: reaction, rotations, nudges for whole cells,
    /// taps for half cells, a fast drop released before touching, and nudges into notches.
    /// </summary>
    public class PurBot
    {
        public enum Phase { Off, Waiting, Thinking, Rotating, Settling, Moving, Checking, Dropping, Tucking, Landing, Catching }

        // settings (changed by config, panel and the PUR core)
        public bool Enabled;
        public float Skill = 0.6f;
        public bool Adaptive = true;
        public string SpellMode = "auto"; // auto | manual | off
        public string JournalPath;        // JSONL with every decision and its outcome, for tuning
        public string HumansPath;         // JSONL with human players' bricks: what they saw and where they put it
        public static Weights CurrentWeights = Weights.Default;
        /// <summary>The latest decision (JSON) and a counter, for the replay recorder.</summary>
        public static string LastDecision;
        public static int DecisionSeq;

        // runtime
        public Phase State = Phase.Off;
        public string Note = "";
        public float EffectiveSkill;
        public Candidate Plan;
        public float PlanPivotX, PlanPivotY;
        public string GameId;

        private readonly System.Random _rng = new System.Random();
        private Brick _brick;
        private float _nextAt;
        private int _pendingRotations;
        private InputControlType _rotateButton;
        private int _plannedQuarterTurns;
        private int _quarterAtStart;
        private int _rotationRetries;
        private float _zBeforeRotate;
        private int _pendingSteps = int.MinValue;
        private int _pendingNudges;
        private int _corrections;
        private float _dropStarted;
        private bool _fastDrop;
        private float _thinkStarted;
        private bool _holdingDown;
        private int _tuckLeft;
        private float _lastY;
        private float _stuckSince;
        // learned: quarter turns (CCW) produced by one press of "rotate right" (DPadUp); -1 = clockwise
        private int _rightTurn = -1;
        private bool _rightTurnLearned;

        // the game this tick (for re-planning while the brick falls)
        private AbstractGameController _game;
        private object _lgpc, _mode;
        private BrickControl _control;
        private float _moveStep = 0.5f;
        private float _gap = 0.15f;
        private int _replans;
        private float _nextCheckAt;
        private float _fallSpeed = 2.3f;
        private float _fallY = float.NaN, _fallT;
        private FloatingSpellOrb _orb;
        private bool _orbTried;
        private float _catchGiveUpAt;


        // journal: the decision for the brick in hand, written with its outcome when the next brick comes
        private Brick _journalBrick;
        private string _journalDecision;
        private string _journalMode;

        public void Tick(float now, List<AbstractGameController> games, object mode, PurDevice device, string slot)
        {
            if (!Enabled || device == null || slot == null)
            {
                if (State != Phase.Off) { Release(device); State = Phase.Off; Note = Enabled ? "нет геймпада" : "выключена"; }
                return;
            }

            var game = FindGame(games, slot);
            if (game == null)
            {
                if (State != Phase.Waiting) { Release(device); State = Phase.Waiting; Note = "жду матч"; }
                FlushJournal(null);
                _brick = null;
                Plan = null;
                return;
            }
            GameId = game.id;
            var lgpc = StateReader.F(game, "_localGamePlayController");
            var brick = StateReader.F(lgpc, "_currentBrick") as Brick;
            _game = game;
            _lgpc = lgpc;
            _mode = mode;

            HandleSpells(now, lgpc, device, games, game);

            // she won: the roof is hers to play with before it lands (it freezes on contact, the round ends)
            var roofCtl = StateReader.F(game, "_roofController");
            var roof = roofCtl != null ? StateReader.F(roofCtl, "_currentBrick") as Brick : null;
            if (roof != null && !(roofCtl is PuzzleRoofController))
            {
                RoofTick(now, game, roofCtl, roof, device);
                return;
            }
            if (_roof != null) { Release(device); _roof = null; }

            if (!ReferenceEquals(game, _sacrificeGame)) { _sacrificeGame = game; _sacrificed = false; _collapseSince = -1; }

            if (game.finished)
            {
                if (State != Phase.Waiting) { Release(device); State = Phase.Waiting; Note = "финиш"; }
                FlushJournal(game);
                _brick = null;
                Plan = null;
                return;
            }

            // a new brick (or the old one is gone): start over
            if (!ReferenceEquals(brick, _brick))
            {
                Release(device);
                FlushJournal(game);
                _brick = brick;
                Plan = null;
                if (brick == null) { State = Phase.Waiting; return; }
                EffectiveSkill = ComputeSkill(games, game, mode);
                State = Phase.Thinking;
                _thinkStarted = now;
                _job = null;
                _replans = 0;
                _dodging = false;
                _dodgePassing = false;
                _balloonSeen = false;
                _orb = null;
                _orbTried = false;
                _fallY = float.NaN;
                // human reaction: 0.25 s for a strong player, up to ~1 s for a weak one
                _nextAt = now + Mathf.Lerp(1.0f, 0.25f, EffectiveSkill) + (float)_rng.NextDouble() * 0.25f;
                Note = "смотрю на блок";
                return;
            }
            if (brick == null) return;

            float gap = Mathf.Lerp(0.22f, 0.11f, EffectiveSkill);
            var control = StateReader.F(lgpc, "_brickControl") as BrickControl;
            float moveStep = control != null && control.brickMoveStep > 0.01f ? control.brickMoveStep : 0.5f;
            _control = control;
            _moveStep = moveStep;
            _gap = gap;
            TrackFall(now, brick);

            // multiplayer puzzle: part of the tower is going over and cannot be saved — end it with the laser
            // (a brick across the line stops the game; after the countdown the tower freezes as it is)
            if (!_sacrificed && mode != null && mode.GetType().Name == "PuzzleGameMode" && State != Phase.Thinking && Collapsing(now, game, brick))
            {
                _sacrificed = true;
                if (Sacrifice(now, brick, device)) return;
            }

            // an extra life floats by: catch it with the falling brick, then go back to the plan
            if ((State == Phase.Moving || State == Phase.Checking || State == Phase.Dropping) && Plan != null && !Plan.Tuck && !_orbTried)
            {
                var orb = FindOrb(game);
                if (orb != null && CanCatch(brick, orb))
                {
                    Release(device);
                    _orb = orb;
                    _orbTried = true;
                    _catchGiveUpAt = now + 6f;
                    State = Phase.Catching;
                    Note = "ловлю жизнь";
                    Events.Add("orb", Events.PurSlot, "catching");
                }
            }
            if (State == Phase.Catching) { Catch(now, brick, device); return; }

            // the balloon of a SLOW spell homes in on the falling brick: step aside, then drop past it
            if (Dodge(now, brick, device)) return;

            // think while "reacting": the plan is computed on a worker thread, the game does not stutter
            if (State == Phase.Thinking && _job == null)
            {
                // the brick placed a moment ago may still be sliding or rocking: a plan made on that picture goes stale
                // as soon as the brick starts falling (0.10: a third of race replans came from this, each costing seconds)
                if (now < _thinkStarted + 1.2f && TowerMoving(game, brick)) { Note = "жду, пока башня успокоится"; return; }
                var job = Capture(brick, false, true);
                if (job != null)
                {
                    _job = job;
                    System.Threading.ThreadPool.QueueUserWorkItem(_ => Compute(job));
                }
            }

            // these phases watch the falling brick every frame
            if (State == Phase.Dropping || State == Phase.Tucking || State == Phase.Landing)
            {
                Fall(now, brick, device);
                return;
            }
            if (now < _nextAt) return;

            switch (State)
            {
                case Phase.Thinking:
                {
                    if (_job == null) { Note = "не вижу башню"; _nextAt = now + 0.2f; return; }
                    if (!_job.Done) { Note = "думаю…"; return; }
                    var job = _job;
                    if (!ReferenceEquals(job.Brick, brick)) { _job = null; return; }
                    if (!Apply(now, job, device))
                    {
                        Note = job.Error != null ? "ошибка плана" : "некуда ставить";
                        if (job.Error != null && now >= _nextErrLog) { _nextErrLog = now + 5f; Plugin.Log.LogWarning("Plan: " + job.Error); }
                        StartDrop(now, false);
                    }
                    break;
                }
                case Phase.Rotating:
                    device.Press(_rotateButton, 0.05f);
                    _pendingRotations--;
                    _nextAt = now + gap + 0.05f;
                    if (_pendingRotations <= 0) { State = Phase.Settling; _nextAt = now + 0.3f; }
                    break;

                case Phase.Settling:
                {
                    if (!_rightTurnLearned && (_plannedQuarterTurns == 1 || _plannedQuarterTurns == 3))
                    {
                        float d = Mathf.DeltaAngle(_zBeforeRotate, brick.zRotation);
                        if (Mathf.Abs(Mathf.Abs(d) - 90f) < 20f)
                        {
                            bool pressedRight = _rotateButton == InputControlType.DPadUp;
                            int observed = d > 0 ? 1 : -1;
                            _rightTurn = pressedRight ? observed : -observed;
                            _rightTurnLearned = true;
                        }
                    }
                    // the press may get lost (e.g. while the brick is still appearing): check and try again
                    int want = (((_quarterAtStart + _plannedQuarterTurns) % 4) + 4) % 4;
                    int have = (((Mathf.RoundToInt(brick.zRotation / 90f)) % 4) + 4) % 4;
                    if (have != want && _rotationRetries < 2)
                    {
                        _rotationRetries++;
                        SetupRotation(want - have);
                        if (_pendingRotations > 0) { State = Phase.Rotating; break; }
                    }
                    State = Phase.Moving;
                    _pendingSteps = int.MinValue;
                    break;
                }
                case Phase.Moving:
                {
                    if (_pendingSteps == int.MinValue)
                    {
                        // the rotation did not come out as planned: plan again for the brick as it is
                        int wantQ = (((_quarterAtStart + _plannedQuarterTurns) % 4) + 4) % 4;
                        int haveQ = (((Mathf.RoundToInt(brick.zRotation / 90f)) % 4) + 4) % 4;
                        if (wantQ != haveQ && _replans < 3)
                        {
                            _replans++;
                            if (MakePlan(now, brick, device, true, false)) break;
                        }
                        int steps = Mathf.RoundToInt((Plan.DropX - Pivot(brick).x) / moveStep);
                        // whole cells with nudges (a nudge moves a full cell), the rest with half-cell taps
                        int perNudge = Mathf.Max(1, Mathf.RoundToInt((control != null ? control.brickNudgeStep : 1f) / moveStep));
                        _pendingNudges = Mathf.Abs(steps) >= perNudge ? steps / perNudge : 0;
                        _pendingSteps = steps - _pendingNudges * perNudge;
                    }
                    if (_pendingNudges != 0)
                    {
                        device.Press(_pendingNudges < 0 ? InputControlType.LeftBumper : InputControlType.RightBumper, 0.05f);
                        _pendingNudges += _pendingNudges < 0 ? 1 : -1;
                        _nextAt = now + gap;
                        break;
                    }
                    if (_pendingSteps == 0) { State = Phase.Checking; _nextAt = now + 0.18f; break; }
                    device.Press(_pendingSteps < 0 ? InputControlType.DPadLeft : InputControlType.DPadRight, 0.05f);
                    _pendingSteps += _pendingSteps < 0 ? 1 : -1;
                    _nextAt = now + gap;
                    break;
                }
                case Phase.Checking:
                {
                    int left = Mathf.RoundToInt((Plan.DropX - Pivot(brick).x) / moveStep);
                    if (left != 0 && _corrections < 2)
                    {
                        _corrections++;
                        _pendingSteps = left;
                        _pendingNudges = 0;
                        State = Phase.Moving;
                        break;
                    }
                    Note = left == 0 ? (Plan.Tuck ? "опускаю до паза" : "на месте, опускаю") : "не дошла до места, опускаю как есть";
                    StartDrop(now, Plan.Tuck && left == 0);
                    break;
                }
            }
        }

        private void StartDrop(float now, bool tuck)
        {
            State = tuck ? Phase.Tucking : Phase.Dropping;
            _tuckLeft = Plan != null && tuck ? Plan.TuckNudges : 0;
            _dropStarted = now;
            _stuckSince = -1;
            _lastY = float.MaxValue;
            _nextCheckAt = now + 0.15f;
        }

        /// <summary>
        /// Plans a placement for the brick in hand and sets up rotation and moves.
        /// replan: the brick is already falling (the spot got blocked, the rotation failed) — only what can still be reached.
        /// </summary>
        /// <summary>Everything a plan needs, collected on the game thread; computed anywhere; applied on the game thread.</summary>
        private class PlanJob
        {
            public Brick Brick;
            public PlanContext Ctx;
            public Shape Shape;
            public WorldSnap World;
            public float Px, Py, Skill, Gap, FallV, MoveStep;
            public Shape Next, Next2;
            public bool Replan, AllRotations, WithStructure;
            public string SpellMode, Light;
            public int LightWait;
            public System.Random Rng;
            // машина в руке (Cannon.cs): куда смотрит дуло/тарелка сейчас и в какой стороне соперник
            public int Machine = -1;          // -1 нет, 0 пушка, 1 фугасная, 2 КАЗ
            public Vector2 Up;
            public float OppDir;              // −1 слева, +1 справа, 0 — соперников нет
            // results
            public volatile bool Done;
            public Exception Error;
            public Skyline Sky;
            public List<Candidate> List;
            public Candidate Plan;
            public bool ConsideredSpell, UseSpell, Hopeless;
            public float Millis;
        }

        private PlanJob _job;
        private float _nextErrLog;

        private PlanJob Capture(Brick brick, bool replan, bool allRotations)
        {
            var ctx = BuildContext(_game, _lgpc, brick, _control, _mode, _moveStep);
            var raw = ReadShape(brick);
            if (ctx == null || raw == null) return null;
            var pivot = Pivot(brick);
            ctx.StartY = pivot.y;
            return new PlanJob
            {
                Brick = brick, Ctx = ctx, Shape = raw.Normalized(), Px = pivot.x, Py = pivot.y,
                World = CollectWorld(_game, brick, ctx),
                Skill = EffectiveSkill, Gap = _gap, FallV = Mathf.Max(0.5f, NormalFallSpeed()), MoveStep = _moveStep,
                Next = replan ? null : NextShape(_game),
                Next2 = replan || KindOf(_mode) != GameKind.Puzzle ? null : NextShape2(_game, _lgpc),
                Replan = replan, AllRotations = allRotations, WithStructure = !replan,
                SpellMode = SpellMode, Light = _light, LightWait = _lightWaitBricks,
                Rng = new System.Random(_rng.Next()),
                Machine = MachineOf(brick), Up = UpOf(brick), OppDir = OpponentSide(_game),
            };
        }

        private static int MachineOf(Brick b)
        {
            var t = PurBridge.Cannon.TypeOf(b);
            return t == null ? -1 : (int)t.Value;
        }

        private static Vector2 UpOf(Brick b)
        {
            try { return b.gameObject.transform.up; } catch { return Vector2.up; }
        }

        /// <summary>В какую сторону ближайший соперник (по центрам башен): −1 слева, +1 справа.</summary>
        private static float OpponentSide(AbstractGameController me)
        {
            try
            {
                float cx = PurBridge.Topple.CenterX(me), best = float.MaxValue, side = 0f;
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    if (g == me || g.finished) continue;
                    float d = PurBridge.Topple.CenterX(g) - cx;
                    if (Mathf.Abs(d) > 0.5f && Mathf.Abs(d) < best) { best = Mathf.Abs(d); side = Mathf.Sign(d); }
                }
                return side;
            }
            catch { return 0f; }
        }

        /// <summary>
        /// Машины (с 0.19.4): пушку ставить дулом вбок к сопернику (ядро уйдёт за край экрана к нему, «портал»),
        /// у края башни с той стороны; не дулом вверх (ядро упадёт на свою башню) и тем более не вниз.
        /// КАЗ — тарелкой к соседу (снаряды прилетают сбоку) или вверх, не вниз.
        /// </summary>
        private static List<Candidate> MachineBonus(List<Candidate> list, PlanJob j)
        {
            if (j.Machine < 0 || list == null || list.Count == 0) return list;
            var ctx = j.Ctx;
            foreach (var c in list)
            {
                Vector2 d = j.Up;
                for (int i = 0; i < ((c.QuarterTurns % 4) + 4) % 4; i++) d = new Vector2(-d.y, d.x); // CCW
                float side = Mathf.Abs(d.x) > 0.7f ? Mathf.Sign(d.x) : 0f;
                bool up = d.y > 0.7f, down = d.y < -0.7f;
                float bonus = 0f;
                if (j.Machine == 2)
                {
                    if (down) bonus -= 8f;
                    else if (side != 0f && (j.OppDir == 0f || side == j.OppDir)) bonus += 4f;
                    else if (up) bonus += 2f;
                }
                else
                {
                    if (down) bonus -= 10f;
                    else if (up) bonus -= 4f;
                    else if (side != 0f)
                    {
                        bonus += j.OppDir == 0f || side == j.OppDir ? 6f : 1f;
                        // у края башни с той стороны, куда дуло: ядру ничего не мешает
                        float edge = side > 0 ? ctx.FloorRight : ctx.FloorLeft;
                        float gap = Mathf.Abs(edge - c.PivotX);
                        bonus += Mathf.Clamp01(1f - gap / 4f) * 3f;
                    }
                }
                c.Score += bonus;
            }
            list.Sort((a, b) => b.Score.CompareTo(a.Score));
            return list;
        }

        /// <summary>The heavy part: pure geometry, no Unity — safe on a worker thread.</summary>
        private static void Compute(PlanJob j)
        {
            var sw = System.Diagnostics.Stopwatch.StartNew();
            try
            {
                Skyline sky;
                Occupancy occ;
                FinishWorld(j.World, j.Ctx, j.WithStructure, out sky, out occ);
                j.Sky = sky;
                var ctx = j.Ctx;
                var list = Planner.Evaluate(j.Shape, j.Px, sky, ctx, occ, j.AllRotations);
                list = Reachable(list, j.Py, j.Replan, j.Gap, j.FallV);
                if (list.Count == 0) { j.List = list; return; }
                // one brick ahead: keep room for the next one (the game shows it)
                if (j.Next != null) Planner.Lookahead(list, j.Next, j.Px, sky, ctx, occ, ctx.Kind == GameKind.Puzzle ? 6 : 4, LookaheadGamma(ctx.Kind));
                // головоломка: известен и блок после следующего — держать паз и под него (слабее, без учёта следующего)
                if (j.Next2 != null) Planner.Lookahead(list, j.Next2, j.Px, sky, ctx, occ, 6, LookaheadGamma(ctx.Kind) * 0.5f);
                if (!j.Replan) list = ConsiderLightSpell(j, sky, occ, list);
                list = PreferStable(list, j.Skill);
                list = MachineBonus(list, j);
                if (j.Replan && list[0].Score < -40f) j.Hopeless = true;
                var plan = Planner.Choose(list, j.Skill, j.Rng);
                // weak players sometimes miss by a half cell — sloppy, but not into a spot that obviously falls
                if (!j.Replan && !plan.Tuck && j.Rng.NextDouble() < (1 - j.Skill) * 0.15)
                {
                    var miss = Planner.Place(plan.Shape, plan.PivotX + (j.Rng.NextDouble() < 0.5 ? -j.MoveStep : j.MoveStep), sky, ctx, occ);
                    if (miss.Valid && miss.Score >= plan.Score - 3f && miss.SupportMargin > 0.1f)
                    {
                        miss.QuarterTurns = plan.QuarterTurns;
                        miss.DropX = miss.PivotX;
                        plan = miss;
                    }
                }
                j.List = list;
                j.Plan = plan;
            }
            catch (Exception e) { j.Error = e; }
            finally
            {
                j.Millis = sw.ElapsedMilliseconds;
                j.Done = true;
            }
        }

        /// <summary>Plan now, on this thread (re-plans while falling: small and urgent).</summary>
        private bool MakePlan(float now, Brick brick, PurDevice device, bool replan, bool allRotations = true)
        {
            var j = Capture(brick, replan, allRotations);
            if (j == null) { Note = "не вижу башню"; return false; }
            Compute(j);
            return Apply(now, j, device);
        }

        private bool Apply(float now, PlanJob j, PurDevice device)
        {
            var brick = j.Brick;
            if (j.ConsideredSpell) _lightWaitBricks++;
            if (j.Error != null) { Note = "ошибка плана: " + j.Error.Message; return false; }
            if (j.Plan == null) { if (!j.Replan) Plan = null; return false; }
            if (j.Replan && j.Hopeless && Plan != null) return false; // nothing sensible left: keep falling as planned
            bool replan = j.Replan;
            Plan = j.Plan;
            _pendingSpellOnBrick = j.UseSpell;
            if (Plan.Finisher && !replan)
            {
                // the brick that takes the tower over the finish line: no more dawdling — full speed, sure hands
                EffectiveSkill = 1f;
                _gap = 0.11f;
                Events.Add("finish_brick", Events.PurSlot, brick.resourceId);
            }
            PlanPivotX = Plan.PivotX;
            PlanPivotY = Plan.PivotY;
            _plannedQuarterTurns = Plan.QuarterTurns;
            Note = string.Format("{0}план: поворот {1}°, x {2:0.0}{3}{4}{5}, оценка {6:0.0}", replan ? "новый " : "", Plan.QuarterTurns * 90, Plan.PivotX,
                Plan.Tuck ? " (задвину толчком)" : "", Plan.Finisher ? " — финишный блок!" : "",
                j.UseSpell ? (j.Light == "PETRIFY" ? ", окаменение" : j.Light == "PUR_FORTIFY" ? ", укрепление" : ", лиана") : "", Plan.Score);
            if (!replan || _journalDecision == null)
            {
                _journalBrick = brick;
                _journalMode = _mode != null ? _mode.GetType().Name : null;
            }
            _journalDecision = Decision(brick, j.Shape, j.Px, j.Ctx, j.Sky, j.List, Plan, replan ? _replans : 0, null, j.Millis);
            LastDecision = _journalDecision;
            DecisionSeq++;
            _zBeforeRotate = brick.zRotation;
            _quarterAtStart = Mathf.RoundToInt(brick.zRotation / 90f);
            _rotationRetries = 0;
            SetupRotation(Plan.QuarterTurns);
            _corrections = 0;
            // a steady habit, not a coin toss each brick: a decent player always drops fast and lets go before touching
            // after a replan too: the brick lets go of "down" before it touches anyway (0.10 kept falling at normal
            // speed after a replan — 5–8 s for that brick)
            _fastDrop = EffectiveSkill >= 0.3f || j.Ctx.Kind == GameKind.Puzzle;
            if (PurBridge.Barrel.Is(brick)) { _fastDrop = false; Note = "бочка — опускаю бережно"; }
            else if (PurBridge.Barrel.Live > 0) _fastDrop = false; // быстрый блок по бочке — взрыв
            State = _pendingRotations > 0 ? Phase.Rotating : Phase.Moving;
            _pendingSteps = int.MinValue;
            if (replan) { Release(device); _nextAt = now; }
            if (_pendingSpellOnBrick && !replan)
            {
                // the spell goes on the brick in hand; casting pauses control for a moment
                CastSpell(device, false);
                Events.Add("spell_use", Events.PurSlot, "light " + _light + " on " + brick.resourceId);
                _pendingSpellOnBrick = false;
                _nextAt = Mathf.Max(_nextAt, now + 0.7f);
            }
            return true;
        }

        /// <summary>
        /// По журналу (pur_bot.jsonl, 670 решений): места с запасом опоры &lt; 0.3 падали в ~28% случаев, с касанием
        /// ≤ 0.5 клетки — в 41% (против 5–7% у устойчивых). Такие места штрафуем, если рядом по очкам есть устойчивое.
        /// </summary>
        internal static bool Shaky(Candidate c)
        {
            if (c == null) return false;
            if (c.Anchored || c.Fused || c.Finisher) return false;
            return c.SupportMargin < 0.3f || c.Contact < 0.8f || c.Leaning ||
                   (c.Features != null && (c.Features[Weights.Tip] > 0 || c.Features[Weights.StructTip] > 0.3f));
        }

        private static List<Candidate> PreferStable(List<Candidate> list, float skill)
        {
            if (list == null || list.Count < 2 || !Shaky(list[0])) return list;
            float penalty = 4f + 6f * Mathf.Clamp01(skill);
            bool anyStable = false;
            foreach (var c in list) if (!Shaky(c)) { anyStable = true; break; }
            if (!anyStable) return list;
            foreach (var c in list) if (Shaky(c)) c.Score -= penalty;
            list.Sort((a, b) => b.Score.CompareTo(a.Score));
            return list;
        }

        /// <summary>Уверенное место: можно не тормозить до самого конца.</summary>
        internal static bool Confident(Candidate c)
        {
            return c != null && !c.Tuck && !Shaky(c) && c.SupportMargin >= 0.5f && c.Contact >= 1.5f && c.Holes < 0.3f;
        }

        /// <summary>Головоломка: блок после следующего, если их порядок известен (OrderedBrickPicker).</summary>
        internal static Shape NextShape2(AbstractGameController game, object lgpc)
        {
            try
            {
                if (lgpc == null) return null;
                object picker = null;
                foreach (var f in HarmonyLib.AccessTools.GetDeclaredFields(lgpc.GetType().BaseType).Concat(HarmonyLib.AccessTools.GetDeclaredFields(lgpc.GetType())))
                {
                    var v = f.GetValue(lgpc);
                    if (v is OrderedBrickPicker) { picker = v; break; }
                }
                if (picker == null) return null;
                var names = StateReader.F(picker, "_brickNamesInOrder") as string[];
                var spawnedObj = StateReader.F(picker, "_bricksSpawnedCount");
                if (names == null || !(spawnedObj is int)) return null;
                int spawned = (int)spawnedObj;
                var next = StateReader.ModelValue(game.gameData.nextBrick) as string;
                int idx = -1;
                if (spawned - 1 >= 0 && spawned - 1 < names.Length && names[spawned - 1] == next) idx = spawned;
                else if (spawned < names.Length && names[spawned] == next) idx = spawned + 1;
                if (idx < 0 || idx >= names.Length) return null;
                Box[] canon;
                return Canon.TryGetValue(names[idx], out canon) ? new Shape(canon) : null;
            }
            catch { return null; }
        }

        private static float LookaheadGamma(GameKind kind)
        {
            return kind == GameKind.Puzzle ? 0.6f : kind == GameKind.Survival ? 0.45f : 0.3f;
        }

        /// <summary>The next brick from the game's preview, in its spawn orientation.</summary>
        internal static Shape NextShape(AbstractGameController game)
        {
            try
            {
                var id = StateReader.ModelValue(game.gameData.nextBrick) as string;
                Box[] canon;
                var special = PurBridge.Barrel.PendingForData(game.gameData);
                if (special == PurBridge.Barrel.Kind.None) special = PurBridge.Barrel.PendingFor(game.gameData.nextBrick);
                if (special == PurBridge.Barrel.Kind.Barrel) return new Shape(BarrelBoxes);
                if (special == PurBridge.Barrel.Kind.Kaz) return new Shape(KazBoxes);
                if (special != PurBridge.Barrel.Kind.None) return new Shape(CannonBoxes);
                if (id == null || !Canon.TryGetValue(id, out canon)) return null;
                return new Shape(canon);
            }
            catch { return null; }
        }

        /// <summary>Only places the brick can still get to before it lands (it falls while we turn and move it).</summary>
        private List<Candidate> Reachable(List<Candidate> list, float y, bool strict)
        {
            return Reachable(list, y, strict, _gap, Mathf.Max(0.5f, NormalFallSpeed()));
        }

        private static List<Candidate> Reachable(List<Candidate> list, float y, bool strict, float gap, float v)
        {
            var res = new List<Candidate>();
            foreach (var c in list)
            {
                int rot = c.QuarterTurns == 2 ? 2 : (c.QuarterTurns == 0 ? 0 : 1);
                int steps = Mathf.Abs(c.Steps);
                int presses = steps / 2 + steps % 2 + rot;
                float need = 0.3f + presses * (gap + 0.05f) + (c.Tuck ? 0.4f : 0f);
                float height = (c.Tuck ? c.TuckY : c.PivotY) - 0.5f;
                float have = (y - height) / v;
                if (need < have * (strict ? 0.8f : 1.2f)) res.Add(c);
            }
            // nothing reachable: better the best than nothing
            if (res.Count == 0 && list.Count > 0 && !strict) res.Add(list[0]);
            return res;
        }

        private float NormalFallSpeed()
        {
            var v = StateReader.P(_control, "currentBrickDropSpeed");
            if (v is float && (float)v > 0.1f && (float)v < 30f) return (float)v;
            return 2.3f;
        }

        private void TrackFall(float now, Brick brick)
        {
            float y = Pivot(brick).y;
            if (!float.IsNaN(_fallY) && now - _fallT > 0.03f)
            {
                float v = (_fallY - y) / (now - _fallT);
                if (v > 0.2f && v < 80f) _fallSpeed = Mathf.Lerp(_fallSpeed, v, 0.5f);
                _fallY = y;
                _fallT = now;
            }
            else if (float.IsNaN(_fallY)) { _fallY = y; _fallT = now; }
        }

        // ---------------- the last stand (puzzle) ----------------

        private bool _sacrificed;
        private object _sacrificeGame;
        private float _collapseSince = -1, _nextCollapseCheck;

        /// <summary>Any brick of the tower (other than the one in hand) still moving noticeably.</summary>
        private static bool TowerMoving(AbstractGameController game, Brick current)
        {
            var tower = StateReader.F(game, "_tower") as Tower;
            if (tower == null || tower.towerParts == null) return false;
            foreach (var part in tower.towerParts)
            {
                var b = part as Brick;
                if (b == null || ReferenceEquals(b, current)) continue;
                try { if (b.isInstable || b.isFalling) return true; } catch { }
            }
            return false;
        }

        /// <summary>Several bricks of the tower keep moving (sliding, tipping, falling): past the point of no return.</summary>
        private bool Collapsing(float now, AbstractGameController game, Brick current)
        {
            if (now < _nextCollapseCheck) return false;
            _nextCollapseCheck = now + 0.1f;
            var tower = StateReader.F(game, "_tower") as Tower;
            if (tower == null || tower.towerParts == null) return false;
            int moving = 0, falling = 0;
            foreach (var part in tower.towerParts)
            {
                var b = part as Brick;
                if (b == null || ReferenceEquals(b, current) || ReferenceEquals(b, _journalBrick)) continue; // the brick just placed settles
                try
                {
                    if (b.isFalling) falling++;
                    else if (b.isInstable) moving++;
                }
                catch { }
            }
            bool bad = moving + falling >= 3 || (falling >= 1 && moving >= 1);
            if (!bad) { _collapseSince = -1; return false; }
            if (_collapseSince < 0) _collapseSince = now;
            return now - _collapseSince > 0.6f;
        }

        /// <summary>The fastest place where the brick in hand crosses the laser.</summary>
        private bool Sacrifice(float now, Brick brick, PurDevice device)
        {
            var ctx = BuildContext(_game, _lgpc, brick, _control, _mode, _moveStep);
            var raw = ReadShape(brick);
            if (ctx == null || raw == null || float.IsNaN(ctx.TargetHeight)) return false;
            Skyline sky;
            Occupancy occ;
            BuildWorld(_game, brick, ctx, out sky, out occ);
            var pivot = Pivot(brick);
            ctx.StartY = pivot.y;
            ctx.AllowTucks = false;
            var list = Reachable(Planner.Evaluate(raw.Normalized(), pivot.x, sky, ctx, occ), pivot.y, true);
            Candidate best = null;
            float bestCost = float.MaxValue;
            foreach (var c in list)
            {
                if (c.Features == null || c.Features[Weights.LaserOver] <= 0) continue;
                float cost = Mathf.Abs(c.Steps) * 0.5f + (c.QuarterTurns == 0 ? 0 : c.QuarterTurns == 2 ? 2 : 1) - c.Features[Weights.LaserOver] * 0.3f;
                if (cost < bestCost) { bestCost = cost; best = c; }
            }
            if (best == null) return false;
            Release(device);
            Plan = best;
            PlanPivotX = best.PivotX;
            PlanPivotY = best.PivotY;
            _plannedQuarterTurns = best.QuarterTurns;
            _quarterAtStart = Mathf.RoundToInt(brick.zRotation / 90f);
            _rotationRetries = 0;
            _corrections = 0;
            SetupRotation(best.QuarterTurns);
            _fastDrop = true;
            EffectiveSkill = 1f;
            State = _pendingRotations > 0 ? Phase.Rotating : Phase.Moving;
            _pendingSteps = int.MinValue;
            _nextAt = now;
            Note = "башня рушится — ставлю через лазер, чтобы заморозить её";
            _journalDecision = Decision(brick, raw.Normalized(), pivot.x, ctx, sky, list, best, 0, "sacrifice");
            LastDecision = _journalDecision;
            DecisionSeq++;
            Events.Add("sacrifice", Events.PurSlot, brick.resourceId);
            return true;
        }

        // ---------------- the roof (a won round) ----------------

        private Brick _roof;
        private readonly List<InputControlType> _roofMoves = new List<InputControlType>();
        private float _roofTargetX;
        private int _roofStage;

        /// <summary>
        /// The roof comes after a win: when it touches the tower its physics stops and the camera shows the winner,
        /// so nothing can go wrong any more — time to show off a little: shake it, spin it, sometimes put it on upside down.
        /// </summary>
        private void RoofTick(float now, AbstractGameController game, object roofCtl, Brick roof, PurDevice device)
        {
            if (!ReferenceEquals(roof, _roof))
            {
                Release(device);
                FlushJournal(game);
                _brick = null;
                Plan = null;
                _roof = roof;
                _roofStage = 0;
                _roofMoves.Clear();
                _roofTargetX = TowerTopX(game, Pivot(roof).x);
                // a little show, different every time
                double r = _rng.NextDouble();
                string trick;
                if (r < 0.35)
                {
                    trick = "трясу крышей";
                    int n = 6 + _rng.Next(5);
                    for (int i = 0; i < n; i++) _roofMoves.Add(i % 2 == 0 ? InputControlType.DPadLeft : InputControlType.DPadRight);
                }
                else if (r < 0.6)
                {
                    trick = "кручу крышу";
                    for (int i = 0; i < 4; i++) _roofMoves.Add(InputControlType.DPadUp);
                }
                else if (r < 0.8)
                {
                    trick = "танцую толчками";
                    for (int i = 0; i < 4; i++) { _roofMoves.Add(InputControlType.LeftBumper); _roofMoves.Add(InputControlType.RightBumper); }
                }
                else
                {
                    trick = "кладу крышу вверх ногами";
                    _roofMoves.Add(InputControlType.DPadUp);
                    _roofMoves.Add(InputControlType.DPadUp);
                }
                State = Phase.Moving;
                Note = "победа! " + trick;
                Events.Add("roof", Events.PurSlot, trick);
                _nextAt = now + 0.4f;
                return;
            }
            if (now < _nextAt) return;
            var p = Pivot(roof);
            var tower = StateReader.F(game, "_tower") as Tower;
            float top = tower != null ? tower.height + (p.y - roof.y) : p.y - 10f;
            float above = p.y - top;
            var control = StateReader.F(roofCtl, "_brickControl") as BrickControl;
            float step = control != null && control.brickMoveStep > 0.01f ? control.brickMoveStep : 0.5f;
            if (_roofStage == 0)
            {
                // the show, while there is height to spare
                if (_roofMoves.Count > 0 && above > 4f)
                {
                    device.Press(_roofMoves[0], 0.05f);
                    _roofMoves.RemoveAt(0);
                    _nextAt = now + 0.12f + (float)_rng.NextDouble() * 0.06f;
                    return;
                }
                _roofStage = 1;
            }
            if (_roofStage == 1)
            {
                // over the top of the tower
                var shape = Polygons(roof);
                float l = float.MaxValue, rr = float.MinValue;
                foreach (var poly in shape) foreach (var v in poly) { l = Mathf.Min(l, v[0]); rr = Mathf.Max(rr, v[0]); }
                float centre = l < rr ? (l + rr) * 0.5f : p.x;
                int steps = Mathf.RoundToInt((_roofTargetX - centre) / step);
                if (steps != 0 && above > 1.5f)
                {
                    device.Press(Mathf.Abs(steps) >= 2 ? (steps < 0 ? InputControlType.LeftBumper : InputControlType.RightBumper)
                                                       : (steps < 0 ? InputControlType.DPadLeft : InputControlType.DPadRight), 0.05f);
                    _nextAt = now + 0.12f;
                    return;
                }
                _roofStage = 2;
                Note = "крыша — на место";
            }
            // down with a flourish
            bool hold = above > 1.2f;
            if (hold != _holdingDown) { device.SetHeld(InputControlType.DPadDown, hold); _holdingDown = hold; }
        }

        /// <summary>x of the highest part of the tower (where the roof goes).</summary>
        private static float TowerTopX(AbstractGameController game, float fallback)
        {
            var tower = StateReader.F(game, "_tower") as Tower;
            if (tower == null || tower.towerParts == null) return fallback;
            float best = float.MinValue, x = fallback;
            foreach (var part in tower.towerParts)
            {
                if (!(part is Brick)) continue;
                foreach (var poly in Polygons(part))
                    foreach (var v in poly)
                        if (v[1] > best) { best = v[1]; x = Pivot(part).x; }
            }
            return x;
        }

        // ---------------- extra life ----------------

        private static FloatingSpellOrb FindOrb(AbstractGameController game)
        {
            var tower = StateReader.F(game, "_tower") as Tower;
            if (tower == null || tower.floor == null) return null;
            float cx = Pivot(tower.floor).x;
            lock (PurBridge.Patches.Orbs)
            {
                for (int i = PurBridge.Patches.Orbs.Count - 1; i >= 0; i--)
                {
                    var o = PurBridge.Patches.Orbs[i];
                    GameObject go = null;
                    try { go = o != null && o.hasGameObject ? o.gameObject : null; } catch { }
                    if (go == null || !go.activeInHierarchy) { PurBridge.Patches.Orbs.RemoveAt(i); continue; }
                    var p = go.transform.position;
                    if (Mathf.Abs(p.x - cx) < 9.5f) return o;
                }
            }
            return null;
        }

        private static Vector3 OrbVelocity(FloatingSpellOrb orb)
        {
            try
            {
                var rb = orb.gameObject.GetComponent<Rigidbody2D>();
                if (rb != null) return rb.velocity;
            }
            catch { }
            return Vector3.zero;
        }

        private bool CanCatch(Brick brick, FloatingSpellOrb orb)
        {
            var shape = ReadShape(brick);
            if (shape == null) return false;
            var o = orb.gameObject.transform.position;
            var p = Pivot(brick);
            float bottom = p.y + shape.MinY;
            if (bottom < o.y + 0.3f) return false;          // already level with it or below
            float t = (p.y - o.y) / Mathf.Max(0.5f, NormalFallSpeed());
            float ox = o.x + OrbVelocity(orb).x * t;
            float dx = Mathf.Abs(ox - p.x);
            return dx / _moveStep * (_gap + 0.05f) < t + 0.5f;   // enough time to get under it
        }

        /// <summary>Steer the falling brick through the floating orb, then back to the plan.</summary>
        private void Catch(float now, Brick brick, PurDevice device)
        {
            GameObject go = null;
            try { go = _orb != null && _orb.hasGameObject ? _orb.gameObject : null; } catch { }
            var shape = ReadShape(brick);
            var p = Pivot(brick);
            if (go == null || !go.activeInHierarchy || shape == null || now > _catchGiveUpAt)
            {
                Note = go == null || !go.activeInHierarchy ? "жизнь поймана" : "не догнала жизнь";
                if (go == null || !go.activeInHierarchy) Events.Add("orb", Events.PurSlot, "caught");
                BackToPlan(now);
                return;
            }
            var o = go.transform.position;
            float midY = p.y + (shape.MinY + shape.MaxY) * 0.5f;
            if (p.y + shape.MaxY < o.y - 0.8f) { Note = "жизнь пролетела мимо"; BackToPlan(now); return; }
            if (now < _nextAt) return;
            float t = Mathf.Max(0f, (midY - o.y) / Mathf.Max(0.5f, _fallSpeed));
            float ox = o.x + OrbVelocity(_orb).x * Mathf.Min(t, 2f);
            float want = ox - (shape.MinX + shape.MaxX) * 0.5f;
            int steps = Mathf.RoundToInt((want - p.x) / _moveStep);
            if (steps != 0)
            {
                bool nudge = Mathf.Abs(steps) >= 2;
                device.Press(nudge ? (steps < 0 ? InputControlType.LeftBumper : InputControlType.RightBumper)
                                   : (steps < 0 ? InputControlType.DPadLeft : InputControlType.DPadRight), 0.05f);
                _nextAt = now + _gap;
            }
        }

        private void BackToPlan(float now)
        {
            _orb = null;
            State = Phase.Moving;
            _pendingSteps = int.MinValue;
            _corrections = 0;
            _fastDrop = false;
            _nextAt = now;
        }

        /// <summary>Fast drop while far above, let go before touching; for a tuck nudge at the right height.</summary>
        private void Fall(float now, Brick brick, PurDevice device)
        {
            float y = Pivot(brick).y;
            // the planned spot can change while the brick falls (a brick below slid, fell, got pushed by wind):
            // check where it would land from here and plan again if that is somewhere else
            if (State == Phase.Dropping && Plan != null && now >= _nextCheckAt && _replans < 3)
            {
                _nextCheckAt = now + 0.2f;
                if (SpotChanged(brick, y))
                {
                    _replans++;
                    Events.Add("replan", Events.PurSlot, "spot changed");
                    if (MakePlan(now, brick, device, true)) { Note = "место изменилось — " + Note; return; }
                }
            }
            float target = Plan == null ? float.NegativeInfinity : (State == Phase.Tucking ? Plan.TuckY : PlanPivotY);
            // strong players let go later; a brick hitting the tower at full speed bounces and tilts
            float release = State == Phase.Tucking ? 2.5f : Mathf.Lerp(2.6f, 1.4f, EffectiveSkill);
            // уверена в месте — держит «вниз» дольше (быстрее спуск); сомневается — отпускает раньше
            if (State != Phase.Tucking && Plan != null)
            {
                if (Confident(Plan)) release = Mathf.Max(0.8f, release * 0.6f);
                else if (Shaky(Plan)) release = Mathf.Max(release, 3f);
            }
            if (Ballooned())
            {
                // a balloon on the brick: hold "down" the whole way (the user's note: holding is what pulls it down),
                // let go just above the target so it does not slam
                bool hold = State != Phase.Landing && y > target + 1.2f;
                if (hold != _holdingDown) { device.SetHeld(InputControlType.DPadDown, hold); _holdingDown = hold; }
                if (!_balloonSeen) { _balloonSeen = true; Events.Add("balloon", Events.PurSlot, "hit"); }
            }
            else
            {
                bool hold = _fastDrop && State != Phase.Landing && y > target + release;
                if (hold != _holdingDown) { device.SetHeld(InputControlType.DPadDown, hold); _holdingDown = hold; }
            }

            // press a little early: the press reaches the game a frame or two later
            float lead = Mathf.Clamp(_fallSpeed * 0.035f, 0.02f, 0.2f);
            if (State == Phase.Tucking && y <= Plan.TuckY + lead && now >= _nextAt)
            {
                if (_tuckLeft != 0)
                {
                    device.Press(_tuckLeft < 0 ? InputControlType.LeftBumper : InputControlType.RightBumper, 0.05f);
                    _tuckLeft += _tuckLeft < 0 ? 1 : -1;
                    _nextAt = now + 0.08f;
                }
                if (_tuckLeft == 0) { State = Phase.Landing; Note = "задвинула в паз"; }
            }

            // stopped falling above the nudge height → it landed early; give up the tuck
            if (y < _lastY - 0.002f) { _lastY = y; _stuckSince = -1; }
            else if (_stuckSince < 0) _stuckSince = now;
            else if (now - _stuckSince > 0.6f && State == Phase.Tucking) { State = Phase.Landing; Note = "паз не дался"; }

            if (now - _dropStarted > 12f) Release(device);
        }

        // ---------------- the SLOW balloon ----------------
        private bool _dodging, _balloonSeen, _dodgePassing;
        private float _dodgeNextAt;

        /// <summary>A balloon is tied to the brick: the game caps its drop speed at 3–6 (normally up to 60).</summary>
        private bool Ballooned()
        {
            try { return _control != null && _control.maxBrickDropSpeed < 10f; } catch { return false; }
        }

        private static HomingBalloonOrb FindBalloon(Brick brick)
        {
            lock (PurBridge.Patches.Balloons)
            {
                for (int i = PurBridge.Patches.Balloons.Count - 1; i >= 0; i--)
                {
                    var o = PurBridge.Patches.Balloons[i];
                    GameObject go = null;
                    try { go = o != null && o.hasGameObject ? o.gameObject : null; } catch { }
                    if (go == null || !go.activeInHierarchy) { PurBridge.Patches.Balloons.RemoveAt(i); continue; }
                    if (ReferenceEquals(o.brick, brick)) return o;
                }
            }
            return null;
        }

        /// <summary>
        /// The balloon (HomingBalloonOrb) rises at 2.5 from above the tower and drifts toward the brick's x
        /// (closing a third of the gap... in fact all of it at rate 1/s). It ties itself to the brick on touch.
        /// So: if it is beside the brick with room to spare, drop past it at full speed; if it is under the brick,
        /// stop dropping and nudge away (a nudge is a whole cell, much faster than its drift) until there is room.
        /// Once it is above the brick it can never come back down: return to the plan.
        /// </summary>
        private bool Dodge(float now, Brick brick, PurDevice device)
        {
            bool active = State == Phase.Moving || State == Phase.Checking || State == Phase.Dropping || State == Phase.Tucking;
            HomingBalloonOrb orb = active && Plan != null && !Ballooned() ? FindBalloon(brick) : null;
            Vector3 o = Vector3.zero;
            bool threat = false;
            float hw = 1f, edgeGap = 0f;
            if (orb != null)
            {
                try
                {
                    o = orb.gameObject.transform.position;
                    var raw = ReadShape(brick);
                    var b = Pivot(brick);
                    float left = b.x + (raw != null ? raw.MinX : -1f), right = b.x + (raw != null ? raw.MaxX : 1f);
                    float bottom = b.y + (raw != null ? raw.MinY : -1f), top = b.y + (raw != null ? raw.MaxY : 1f);
                    hw = (right - left) * 0.5f;
                    // above the brick already, or below where it will land: no longer in the way
                    float landY = Plan.Tuck ? Plan.TuckY : PlanPivotY;
                    threat = o.y < top + 0.6f && o.y > landY + (raw != null ? raw.MinY : -1f) - 1.5f;
                    edgeGap = o.x < left ? left - o.x : (o.x > right ? o.x - right : -Mathf.Min(o.x - left, right - o.x));
                }
                catch { threat = false; }
            }
            if (!threat)
            {
                if (_dodging)
                {
                    _dodging = false;
                    _dodgePassing = false;
                    if (_holdingDown) { device.SetHeld(InputControlType.DPadDown, false); _holdingDown = false; }
                    Note = "увернулась от шарика, возвращаюсь к плану";
                    Events.Add("balloon", Events.PurSlot, "dodged");
                    State = Phase.Moving;
                    _pendingSteps = int.MinValue;
                    _corrections = 0;
                    _nextAt = now;
                }
                return false;
            }
            if (!_dodging) { _dodging = true; Events.Add("balloon", Events.PurSlot, "dodging"); }
            const float radius = 0.8f;
            // room enough to pass before it drifts over (it closes ~1/3 of the gap while the brick drops past)
            if (edgeGap > radius + 0.9f || (_dodgePassing && edgeGap > radius + 0.2f))
            {
                _dodgePassing = true;
                Note = "шарик сбоку — проскакиваю";
                if (!_holdingDown) { device.SetHeld(InputControlType.DPadDown, true); _holdingDown = true; }
                return true;
            }
            _dodgePassing = false;
            if (_holdingDown) { device.SetHeld(InputControlType.DPadDown, false); _holdingDown = false; }
            Note = "шарик снизу — ухожу в сторону";
            if (now >= _dodgeNextAt)
            {
                var p = Pivot(brick);
                float dir = o.x <= p.x ? 1f : -1f;
                // the move limit: if that side is closed, go round the other way
                float limit = _control != null ? _control.brickHorizontalMoveLimit : 0f;
                if (limit > 0.5f && Mathf.Abs(brick.x + dir) > limit - 0.1f) dir = -dir;
                device.Press(dir < 0 ? InputControlType.LeftBumper : InputControlType.RightBumper, 0.05f);
                _dodgeNextAt = now + Mathf.Max(0.09f, _gap);
            }
            return true;
        }

        /// <summary>Would the brick, dropped from here, still land where planned?</summary>
        private bool SpotChanged(Brick brick, float y)
        {
            try
            {
                var ctx = BuildContext(_game, _lgpc, brick, _control, _mode, _moveStep);
                var raw = ReadShape(brick);
                if (ctx == null || raw == null) return false;
                var p = Pivot(brick);
                if (Mathf.Abs(p.x - PlanPivotX) > _moveStep * 0.6f) return false; // not over the spot (yet)
                Skyline sky;
                Occupancy occ;
                BuildWorld(_game, brick, ctx, out sky, out occ, false);
                float land = occ.DropFrom(raw.Normalized(), p.x, y, ctx.Margin, 60f);
                if (float.IsNaN(land)) return true;               // would fall past everything
                return Mathf.Abs(land - PlanPivotY) > 0.45f;
            }
            catch { return false; }
        }

        private void SetupRotation(int ccwQuarterTurns)
        {
            int q = ((ccwQuarterTurns % 4) + 4) % 4;
            // one press of DPadUp turns by _rightTurn quarter turns (−1 = clockwise); LeftTrigger turns the other way
            InputControlType ccwButton = _rightTurn == 1 ? InputControlType.DPadUp : InputControlType.LeftTrigger;
            InputControlType cwButton = _rightTurn == 1 ? InputControlType.LeftTrigger : InputControlType.DPadUp;
            switch (q)
            {
                case 0: _pendingRotations = 0; _rotateButton = InputControlType.DPadUp; break;
                case 1: _pendingRotations = 1; _rotateButton = ccwButton; break;
                case 2: _pendingRotations = 2; _rotateButton = InputControlType.DPadUp; break;
                default: _pendingRotations = 1; _rotateButton = cwButton; break;
            }
        }

        private void Release(PurDevice device)
        {
            if (device != null) device.SetHeld(InputControlType.DPadDown, false);
            _holdingDown = false;
        }

        // ---------------- spells ----------------

        public void CastSpell(PurDevice device, bool dark)
        {
            if (device != null) device.Press(dark ? InputControlType.Action2 : InputControlType.Action3, 0.08f);
        }

        // What each spell does (from AbstractInitSpellsCommand): light ones help yourself, dark ones hit the opponents.
        public static readonly Dictionary<string, string> SpellInfo = new Dictionary<string, string>
        {
            { "PETRIFY", "светлое: текущий блок каменеет — не падает и держит то, что на нём" },
            { "IVY", "светлое: текущий блок обрастает лианой и связывает соседей" },
            { "UNDO", "светлое: убирает последний поставленный блок" },
            { "MINIBASE", "светлое: добавляет к башне кусок основания" },
            { "EXTRA_LIFE", "светлое: лишняя жизнь" },
            { "AUTO_BUILD", "светлое: несколько блоков ставятся сами" },
            { "BUBBLE", "тёмное: последний блок соперника улетает в пузыре" },
            { "GHOST", "тёмное: последний блок соперника становится призрачным" },
            { "GRASSY", "тёмное: верх башни соперника зарастает скользкой травой" },
            { "MIST", "тёмное: туман над башней соперника" },
            { "LARGE", "тёмное: текущий блок соперника становится большим" },
            { "MYSTERY", "тёмное: сопернику — блок странной формы" },
            { "SLOW", "тёмное: блок соперника еле ползёт" },
            { "FAST", "тёмное: блок соперника падает быстро" },
            { "ICE", "тёмное: блок соперника ледяной, скользит" },
            { "NO_ROTATE", "тёмное: блок соперника нельзя повернуть" },
            { "AUTO_ROTATE", "тёмное: блок соперника сам вертится" },
            { "PUR_SURVIVE", "светлое: +1 жизнь сверх нормы" },
            { "PUR_SURVIVE_FULL", "светлое: золотой шар — поймаю блоком, и все жизни вернутся" },
            { "PUR_LUCK_UP", "светлое: удача ×1.5 — больше вариантов и сильные заклинания чаще" },
            { "PUR_BARRELS", "тёмное: 5 следующих блоков соперника — взрывоопасные бочки" },
            { "PUR_BARRELS_FAST", "тёмное: 10 бочек сопернику, и падают быстро" },
            { "PUR_CANNON", "светлое: мой следующий блок — пушка 2×4 (с удачей может стать фугасной), раз в 30 с стреляет туда, куда смотрит дуло" },
            { "PUR_LUCK_DOWN", "тёмное: следующее заклинание соперника сгорит" },
            { "PUR_KAZ", "светлое: мой следующий блок — КАЗ 3×2, сбивает вражеские ядра и фугасы в круге вокруг себя" },
            { "PUR_EMP", "тёмное: помехи — пушки и КАЗ соперника не работают 25 с" },
            { "PUR_FORTIFY", "светлое: укрепление — текущий блок оплетает соседей лианой и каменеет вместе с ними" },
        };

        private bool Hurt()
        {
            try
            {
                foreach (var g in Plugin.SeenGames.Keys)
                {
                    if (FindGame(new List<AbstractGameController> { g }, Events.PurSlot ?? "") == null) continue;
                    var h = PurSpells.Health(g);
                    return h != null && PurSpells.StartHealthOf(g) > h.value;
                }
            }
            catch { }
            return false;
        }

        public static string Describe(string spell)
        {
            if (string.IsNullOrEmpty(spell)) return null;
            string d;
            if (SpellInfo.TryGetValue(spell, out d)) return d;
            // compound dark spells: LARGE_ICE, FAST_NO_ROTATE …
            return "тёмное: " + spell.ToLowerInvariant().Replace('_', ' ');
        }

        private static bool TargetsOpponentBrick(string dark)
        {
            return dark != null && dark != "BUBBLE" && dark != "GHOST" && dark != "GRASSY" && dark != "MIST";
        }

        private string _light, _dark;
        private int _lightWaitBricks;
        private float _castLightAt = -1, _castDarkAt = -1;
        private bool _pendingSpellOnBrick;     // light spell chosen for the current brick, cast before moving
        private bool _undoWanted;
        private readonly Dictionary<AbstractGameController, object> _oppBricks = new Dictionary<AbstractGameController, object>();
        private float _oppNewBrickAt = -1;

        private void HandleSpells(float now, object lgpc, PurDevice device, List<AbstractGameController> games, AbstractGameController mine)
        {
            var sc = StateReader.F(lgpc, "_spellControl");
            if (sc == null) return;
            var light = StateReader.ModelValue(StateReader.F(sc, "_spellModel")) as string;
            var dark = StateReader.ModelValue(StateReader.F(sc, "_spellModelDark")) as string;
            // after a cast the slot reads USED_SPELL for a while: that is "nothing", not a spell to press X for
            if (string.IsNullOrEmpty(light) || light.StartsWith("USED")) light = null;
            if (string.IsNullOrEmpty(dark) || dark.StartsWith("USED")) dark = null;
            if (light != null && light != _light) { Events.Add("spell_ready", Events.PurSlot, "light " + light + " — " + Describe(light)); _lightWaitBricks = 0; }
            if (dark != null && dark != _dark) Events.Add("spell_ready", Events.PurSlot, "dark " + dark + " — " + Describe(dark));
            _light = light;
            _dark = dark;

            // opponents' new bricks: the moment for dark spells that spoil the falling brick
            foreach (var g in games)
            {
                if (g == mine) continue;
                var olgpc = StateReader.F(g, "_localGamePlayController") ?? StateReader.F(g, "_remoteGamePlayController");
                var ob = StateReader.F(olgpc, "_currentBrick");
                object prev;
                _oppBricks.TryGetValue(g, out prev);
                if (ob != null && !ReferenceEquals(ob, prev)) _oppNewBrickAt = now;
                _oppBricks[g] = ob;
            }

            try { UltTick(now, games, mine); } catch { }

            if (SpellMode != "auto" || (light == null && dark == null)) { _castLightAt = _castDarkAt = -1; _pendingSpellOnBrick = false; return; }

            // light spells that do not need a particular brick: use them soon
            if (light == "MINIBASE" || light == "AUTO_BUILD" || light == "PUR_SURVIVE" || light == "PUR_LUCK_UP" || light == "PUR_CANNON" || light == "PUR_KAZ")
            {
                if (_castLightAt < 0) _castLightAt = now + 1f + (float)_rng.NextDouble() * 2f;
            }
            else if (light == "EXTRA_LIFE")
            {
                // the life floats past above the tower and has to be caught by the falling brick: cast it while a fresh brick is high up
                if (_castLightAt < 0 && State == Phase.Thinking) _castLightAt = now + 0.05f;
            }
            else if (light == "PUR_SURVIVE_FULL")
            {
                // полное лечение — шар, который надо поймать блоком (как EXTRA_LIFE): когда есть что лечить и свежий блок высоко
                if (_castLightAt < 0 && Hurt() && State == Phase.Thinking) _castLightAt = now + 0.05f;
            }
            else if (light == "UNDO" && _undoWanted)
            {
                if (_castLightAt < 0) _castLightAt = now + 0.4f;
            }
            if (_castLightAt > 0 && now >= _castLightAt)
            {
                CastSpell(device, false);
                Events.Add("spell_use", Events.PurSlot, "light " + light);
                _castLightAt = now + 2.5f;
                _undoWanted = false;
            }

            // dark spells: when the light one has found no use for a few bricks (or there is none)
            int patience = KindOf(_mode) == GameKind.Puzzle && light == "IVY" ? 12 : 4;
            bool lightBusy = light != null && (light == "MINIBASE" || light == "EXTRA_LIFE" || light == "AUTO_BUILD" || (light.StartsWith("PUR_") && light != "PUR_FORTIFY") || (_lightWaitBricks < patience && (light == "PETRIFY" || light == "IVY" || light == "UNDO" || light == "PUR_FORTIFY")));
            if (dark != null && !lightBusy && _castDarkAt < 0)
            {
                if (TargetsOpponentBrick(dark))
                {
                    // right after the opponent's brick appears, with a human delay
                    if (_oppNewBrickAt > 0 && now - _oppNewBrickAt < 0.5f) _castDarkAt = now + 0.3f + (float)_rng.NextDouble() * 0.6f;
                }
                else _castDarkAt = now + 1f + (float)_rng.NextDouble() * 3f;
            }
            if (_castDarkAt > 0 && now >= _castDarkAt)
            {
                if (dark != null)
                {
                    CastSpell(device, true);
                    Events.Add("spell_use", Events.PurSlot, "dark " + dark);
                }
                _castDarkAt = -1;
            }
        }

        /// <summary>For the brick in hand: is PETRIFY or IVY worth it here? Returns the plan list to use.</summary>
        private static List<Candidate> ConsiderLightSpell(PlanJob j, Skyline sky, Occupancy occ, List<Candidate> plain)
        {
            string light = j.Light;
            var ctx = j.Ctx;
            var shape = j.Shape;
            if (j.SpellMode != "auto" || (light != "PETRIFY" && light != "IVY" && light != "PUR_FORTIFY") || plain.Count == 0) return plain;
            // «Укрепление» для планировщика — как окаменение (держит сильнее лианы), и бонусы те же
            if (light == "PUR_FORTIFY") light = "PETRIFY";
            j.ConsideredSpell = true;
            int wait = j.LightWait + 1;
            ctx.Spell = light == "PETRIFY" ? SpellUse.Petrify : SpellUse.Ivy;
            var withSpell = Reachable(Planner.Evaluate(shape, j.Px, sky, ctx, occ), j.Py, false, j.Gap, j.FallV);
            if (j.Next != null) Planner.Lookahead(withSpell, j.Next, j.Px, sky, ctx, occ, ctx.Kind == GameKind.Puzzle ? 6 : 4, LookaheadGamma(ctx.Kind));
            ctx.Spell = SpellUse.None;
            if (withSpell.Count == 0) return plain;
            float gain = withSpell[0].Score - plain[0].Score;
            float area = shape.Area, width = shape.MaxX - shape.MinX, height = shape.MaxY - shape.MinY;
            bool bigOrLong = area >= 5.5f || Math.Max(width, height) >= 4f;
            float bonus = 0;
            // combos: stone under a long or big brick makes a solid floor/bridge; ivy on a brick sitting in a slot ties the tower together
            if (light == "PETRIFY" && bigOrLong) bonus += 4f;
            // выживание: каменная «палка» стоймя у края башни — стенка, о которую безопасно строить
            if (light == "PETRIFY" && ctx.Kind == GameKind.Survival && withSpell.Count > 0)
            {
                var w0 = withSpell[0];
                float ww = w0.Shape.MaxX - w0.Shape.MinX, hh = w0.Shape.MaxY - w0.Shape.MinY;
                bool stick = hh >= 3.5f && ww <= 1.1f;
                bool atEdge = w0.PivotX + w0.Shape.MinX <= ctx.FloorLeft + 1.1f || w0.PivotX + w0.Shape.MaxX >= ctx.FloorRight - 1.1f;
                if (stick && atEdge) bonus += 5f;
            }
            // ivy ties the brick to the bricks it touches (not to the floor). It pays off when the tie makes a place hold that
            // would not hold alone: reaching out from a brick clamped in a notch, or hanging out over a counterweight —
            // the structure model sees exactly that (the group's support and centre of mass), so the gain says it all.
            if (light == "IVY")
            {
                var w0 = withSpell[0];
                if (!w0.Fused) return plain;                              // nothing to grab
                if (ctx.Kind != GameKind.Puzzle)
                {
                    if (w0.Contact >= 2.4f && w0.Holes < 0.1f) bonus += 3f;  // a brick in a slot ties the tower together
                    if (bigOrLong) bonus += 1.5f;
                }
                else
                {
                    // puzzle: ivy widens the building ground — a place that holds only because it is tied to a brick
                    // clamped by the landscape (or held by a counterweight) is exactly what it is for
                    if (j.World.Bricks < 2) return plain;
                    var alone = Planner.Place(w0.Shape, w0.PivotX, sky, ctx, occ, w0.PivotY);
                    if (alone.Valid && alone.Features != null &&
                        (alone.Features[Weights.StructTip] > 0.4f || alone.Features[Weights.Tip] > 0 || alone.SupportMargin < 0.1f))
                        bonus += 2.5f;
                    bool outward = w0.PivotX + w0.Shape.MinX < ctx.FloorLeft - 0.5f || w0.PivotX + w0.Shape.MaxX > ctx.FloorRight + 0.5f;
                    if (outward) bonus += 1f;
                }
            }
            // no good brick for a while → use it on a decent one anyway
            if (wait >= 4 && !(light == "IVY" && ctx.Kind == GameKind.Puzzle)) bonus += 2f;
            if (light == "IVY" && withSpell[0].Fused && withSpell[0].Features != null && withSpell[0].Features[Weights.Counterweight] > 0) bonus += 1f;
            float need = ctx.Kind == GameKind.Puzzle && light == "IVY" ? 2f : 4f;
            if (gain + bonus < need) return plain;
            j.UseSpell = true;
            return withSpell;
        }

        // ---------------- reading the game ----------------

        public static AbstractGameController FindGame(List<AbstractGameController> games, string slot)
        {
            foreach (var g in games)
            {
                var lgpc = StateReader.F(g, "_localGamePlayController");
                if (lgpc == null) continue;
                var id = StateReader.F(lgpc, "_gameControllerId") as string;
                if (id == slot || g.id == slot) return g;
            }
            return null;
        }

        private float ComputeSkill(List<AbstractGameController> games, AbstractGameController mine, object mode)
        {
            float s = Mathf.Clamp01(Skill);
            var kind = KindOf(mode);
            if (!Adaptive || kind == GameKind.Puzzle || kind == GameKind.Survival) return s;
            float myH = Height(mine);
            float best = float.NegativeInfinity;
            foreach (var g in games)
                if (g != mine) best = Mathf.Max(best, Height(g));
            if (float.IsNegativeInfinity(best)) return s;
            float diff = best - myH;
            return Mathf.Clamp(s + Mathf.Clamp(diff / 4f, -1f, 1f) * 0.25f, 0.05f, 1f);
        }

        private float _ultCheckAt;

        /// <summary>
        /// Ульта Пур: при «обвале на соседа» и сильном отставании от лидера (в гонке/высоте; в выживании и
        /// головоломке — нет) толкает свою башню к нему — блоки улетят на его башню. Иначе бережёт.
        /// </summary>
        private void UltTick(float now, List<AbstractGameController> games, AbstractGameController mine)
        {
            if (now < _ultCheckAt || mine == null || SpellMode != "auto") return;
            _ultCheckAt = now + 1f;
            if (PurBridge.Ult.Enabled == null || !PurBridge.Ult.Enabled.Value || PurBridge.Ult.Charge(mine) < 1f) return;
            if (PurBridge.Topple.Enabled == null || !PurBridge.Topple.Enabled.Value) return;
            var kind = KindOf(_mode);
            if (kind == GameKind.Survival || kind == GameKind.Puzzle) return;
            AbstractGameController leader = null;
            float best = float.NegativeInfinity, myH = Height(mine);
            foreach (var g in games) if (g != mine && Height(g) > best) { best = Height(g); leader = g; }
            if (leader == null || best - myH < 6f || myH < 4f) return;
            int dir = PurBridge.Topple.CenterX(leader) < PurBridge.Topple.CenterX(mine) ? -1 : 1;
            var err = PurBridge.Ult.Fire(mine, dir);
            if (err == null) { Note = "ульта: обрушиваю башню на лидера"; Events.Add("ult", Events.PurSlot, "к лидеру " + leader.id); }
        }

        private static float Height(AbstractGameController g)
        {
            var data = g.gameData;
            if (data == null) return 0;
            var v = StateReader.ModelValue(data.towerHeight);
            return v is float ? (float)v : 0f;
        }

        public static GameKind KindOf(object mode)
        {
            if (mode == null) return GameKind.Other;
            string n = mode.GetType().Name;
            if (n.Contains("Puzzle")) return GameKind.Puzzle;
            if (n.Contains("Survival")) return GameKind.Survival;
            if (n.Contains("Race")) return GameKind.Race;
            return GameKind.Other;
        }

        internal static PlanContext BuildContext(AbstractGameController game, object lgpc, Brick brick, BrickControl control, object mode, float moveStep)
        {
            var tower = StateReader.F(game, "_tower") as Tower;
            if (tower == null || tower.floor == null) return null;
            float l = float.MaxValue, r = float.MinValue, top = float.MinValue;
            foreach (var poly in Polygons(tower.floor))
                foreach (var p in poly)
                {
                    l = Mathf.Min(l, p[0]); r = Mathf.Max(r, p[0]); top = Mathf.Max(top, p[1]);
                }
            if (l > r)
            {
                var f = tower.floor;
                var pos = Pivot(f);
                l = pos.x - f.width / 2; r = pos.x + f.width / 2; top = pos.y;
            }
            // the platform: where the floor's top surface is near its highest point (side ledges far below do not count)
            var floorSky = new Skyline(l - 1, r + 1, 0.1f);
            foreach (var poly in Polygons(tower.floor)) floorSky.AddPolygon(poly);
            float pl = float.MaxValue, pr = float.MinValue;
            for (int i = 0; i < floorSky.H.Length; i++)
                if (floorSky.H[i] >= top - 1.6f) { pl = Mathf.Min(pl, floorSky.XAt(i)); pr = Mathf.Max(pr, floorSky.XAt(i)); }
            if (pr - pl >= 1.5f) { l = pl; r = pr; }
            var ctx = new PlanContext { Kind = KindOf(mode), FloorLeft = l, FloorRight = r, FloorTop = top, MoveStep = moveStep, Weights = CurrentWeights };
            ctx.Wind = Wind(lgpc);
            // the brick's local x is limited to ±limit around the tower; turn that into world pivot x
            var pivot = Pivot(brick);
            float offX = pivot.x - brick.x, offY = pivot.y - brick.y;
            ctx.LocalOffsetY = offY;
            float limit = control != null ? control.brickHorizontalMoveLimit : 0f;
            if (limit > 0.5f)
            {
                ctx.RangeLeft = offX - limit + 0.01f;
                ctx.RangeRight = offX + limit - 0.01f;
            }
            if (control != null) ctx.NudgeStep = control.brickNudgeStep > 0.1f ? control.brickNudgeStep : 1f;
            var snap = StateReader.F(control, "_nudgeSnapAllowed");
            ctx.NudgeSnap = snap is bool ? (bool)snap : true;
            var target = StateReader.P(mode, "targetHeight");
            if (target is float) ctx.TargetHeight = (float)target;
            var targetNow = StateReader.ModelValue(StateReader.F(mode, "_targetHeightModel"));
            if (targetNow is float) ctx.TargetHeight = (float)targetNow;
            // puzzle laser: parts whose top rises above (maxY − camera offset) in tower coordinates get zapped
            float laser = LaserWorldY(game, offY);
            if (!float.IsNaN(laser)) ctx.TargetHeight = laser - top;
            else if (ctx.Kind == GameKind.Race && !float.IsNaN(ctx.TargetHeight) && ctx.TargetHeight > 0) ctx.FinishY = ctx.TargetHeight + offY;
            return ctx;
        }

        /// <summary>Wind on this tower (race pro): sign = the way it pushes, 1 = full strength; 0 when calm.</summary>
        public static float Wind(object lgpc)
        {
            try
            {
                var wc = StateReader.F(lgpc, "_windController");
                if (wc == null) return 0f;
                var max = StateReader.F(wc, "_windStrengthMax");
                var min = StateReader.F(wc, "_windStrengthMin");
                float a = max is float ? (float)max : 0f, b = min is float ? (float)min : 0f;
                float strongest = Mathf.Abs(a) > Mathf.Abs(b) ? a : b;
                if (Mathf.Abs(strongest) < 1e-3f) return 0f;
                // the wind blows in gusts between min and max; plan for the strong ones
                return Mathf.Sign(strongest) * Mathf.Clamp01(0.5f + Mathf.Abs(strongest));
            }
            catch { return 0f; }
        }

        /// <summary>World y of the puzzle laser for this player, NaN when there is none.</summary>
        public static float LaserWorldY(AbstractGameController game, float localOffsetY)
        {
            try
            {
                var rule = game.gamePlayRule;
                if (rule == null || !(rule is MaximumHeightGamePlayRule)) return float.NaN;
                var maxY = StateReader.F(rule, "_maxY");
                if (!(maxY is float)) return float.NaN;
                float cam = 0f;
                var camV = StateReader.ModelValue(StateReader.F(rule, "_cameraOffsetModel"));
                if (camV is float) cam = (float)camV;
                return (float)maxY - cam + localOffsetY;
            }
            catch { return float.NaN; }
        }

        /// <summary>The tower as plain data (outlines and bodies), read on the game thread.</summary>
        internal class WorldSnap
        {
            public readonly List<IList<float[]>> Polys = new List<IList<float[]>>();
            public readonly List<Body> Bodies = new List<Body>();
            public bool FloorPolys;
            public int Bricks;
        }

        internal static WorldSnap CollectWorld(AbstractGameController game, Brick current, PlanContext ctx)
        {
            var w = new WorldSnap();
            var tower = StateReader.F(game, "_tower") as Tower;
            var floorBoxes = new List<Box>();
            foreach (var poly in Polygons(tower.floor)) { w.Polys.Add(poly); floorBoxes.Add(Body.BoundsOf(poly)); }
            w.FloorPolys = w.Polys.Count > 0;
            if (tower.towerParts != null)
                foreach (var part in tower.towerParts)
                {
                    if (part == null || ReferenceEquals(part, current)) continue;
                    var ps = Polygons(part);
                    if (part is Floor) { if (!w.FloorPolys) foreach (var poly in ps) { w.Polys.Add(poly); floorBoxes.Add(Body.BoundsOf(poly)); } continue; }
                    if (part is Brick) w.Bricks++;
                    var boxes = new List<Box>();
                    foreach (var poly in ps) { w.Polys.Add(poly); boxes.Add(Body.BoundsOf(poly)); }
                    if (boxes.Count == 0) continue;
                    var brick = part as Brick;
                    bool stone = brick == null, ivy = false;
                    if (brick != null)
                    {
                        try
                        {
                            stone = brick.HasModifier<PetrifyBrickModifier>();
                            ivy = brick.HasModifier<IvyBrickModifier>() || brick.HasModifier<IvyChildBrickModifier>();
                        }
                        catch { }
                    }
                    w.Bodies.Add(Body.FromBoxes(boxes, stone, ivy));
                }
            if (floorBoxes.Count > 0)
            {
                var fb = Body.FromBoxes(floorBoxes, true);
                fb.Floor = true;
                w.Bodies.Add(fb);
            }
            if (!w.FloorPolys)
                w.Polys.Add(new List<float[]> { new[] { ctx.FloorLeft, ctx.FloorTop - 1 }, new[] { ctx.FloorRight, ctx.FloorTop - 1 }, new[] { ctx.FloorRight, ctx.FloorTop }, new[] { ctx.FloorLeft, ctx.FloorTop } });
            return w;
        }

        /// <summary>Height profile, occupancy grid and (optionally) the structure model from the collected outlines. No Unity.</summary>
        internal static void FinishWorld(WorldSnap w, PlanContext ctx, bool withStructure, out Skyline sky, out Occupancy occ)
        {
            sky = new Skyline(ctx.FloorLeft - 8f, ctx.FloorRight + 8f, 0.05f);
            foreach (var p in w.Polys) sky.AddPolygon(p);
            occ = Planner.BuildOccupancy(sky, ctx, w.Polys);
            ctx.Struct = null;
            if (withStructure) { try { ctx.Struct = new Structure(w.Bodies); } catch { ctx.Struct = null; } }
        }

        internal static void BuildWorld(AbstractGameController game, Brick current, PlanContext ctx, out Skyline sky, out Occupancy occ, bool withStructure = true)
        {
            var w = CollectWorld(game, current, ctx);
            FinishWorld(w, ctx, withStructure, out sky, out occ);
            LastTowerBricks = w.Bricks;
        }

        [ThreadStatic] internal static int LastTowerBricks;

        // real brick shapes around the pivot (from the prefabs), spawn orientation
        private static readonly Dictionary<string, Box[]> Canon = new Dictionary<string, Box[]>
        {
            { "BRICK_I", new[] { new Box(-2f, -0.5f, 2f, 0.5f) } },
            { "BRICK_O", new[] { new Box(-1f, -1f, 1f, 1f) } },
            { "BRICK_T", new[] { new Box(-1.5f, 0f, 1.5f, 1f), new Box(-0.5f, -1f, 0.5f, 0f) } },
            { "BRICK_L", new[] { new Box(-1.5f, 0f, 1.5f, 1f), new Box(-1.5f, -1f, -0.5f, 0f) } },
            { "BRICK_J", new[] { new Box(-1.5f, 0f, 1.5f, 1f), new Box(0.5f, -1f, 1.5f, 0f) } },
            { "BRICK_S", new[] { new Box(-1.5f, -1f, 0.5f, 0f), new Box(-0.5f, 0f, 1.5f, 1f) } },
            { "BRICK_Z", new[] { new Box(-0.5f, -1f, 1.5f, 0f), new Box(-1.5f, 0f, 0.5f, 1f) } },
        };

        /// <summary>Prefab boxes of a regular brick around its pivot (unrotated, unscaled); null for others.</summary>
        internal static Box[] CanonBoxes(string resourceId)
        {
            Box[] b;
            return resourceId != null && Canon.TryGetValue(resourceId, out b) ? b : null;
        }

        /// <summary>
        /// The current brick as boxes around its pivot. A falling brick's colliders are shrunk and it grows in
        /// after spawning, so its colliders understate its size: use the real prefab shape, turned like the brick.
        /// </summary>
        // взрывоопасная бочка (Barrel.cs): квадрат O, суженный до 1×2 по центру
        private static readonly Box[] BarrelBoxes = { new Box(-0.5f, -1f, 0.5f, 1f) };
        // пушка (Cannon.cs): квадрат O → брусок 2×4 по центру
        private static readonly Box[] CannonBoxes = { new Box(-1f, -2f, 1f, 2f) };
        // КАЗ (Cannon.cs): квадрат O → 3×2 по центру
        private static readonly Box[] KazBoxes = { new Box(-1.5f, -1f, 1.5f, 1f) };

        public static Shape ReadShape(Brick brick)
        {
            Box[] canon = null;
            if (PurBridge.Barrel.Is(brick)) canon = BarrelBoxes;
            else if (PurBridge.Cannon.Is(brick)) canon = PurBridge.Cannon.TypeOf(brick) == PurBridge.Cannon.Machine.Kaz ? KazBoxes : CannonBoxes;
            if (canon != null || (brick.resourceId != null && Canon.TryGetValue(brick.resourceId, out canon)))
            {
                float scale = 1f;
                try
                {
                    float sx = Mathf.Abs(brick.gameObject.transform.lossyScale.x);
                    if (sx > 1.2f) scale = Mathf.Round(sx * 2f) / 2f; // the LARGE spell
                }
                catch { }
                var shape = new Shape();
                foreach (var b in canon) shape.Boxes.Add(new Box(b.MinX * scale, b.MinY * scale, b.MaxX * scale, b.MaxY * scale));
                int q = Mathf.RoundToInt(brick.zRotation / 90f);
                return shape.RotateCcw(((q % 4) + 4) % 4);
            }
            // unknown bricks (mystery): colliders relative to the pivot, undo the transform scale
            var pivot = Pivot(brick);
            float k = 1f;
            try { k = Mathf.Max(0.3f, Mathf.Abs(brick.gameObject.transform.lossyScale.x)); } catch { }
            var raw = new Shape();
            foreach (var poly in Polygons(brick))
            {
                float x0 = float.MaxValue, y0 = float.MaxValue, x1 = float.MinValue, y1 = float.MinValue;
                foreach (var p in poly)
                {
                    x0 = Mathf.Min(x0, p[0]); y0 = Mathf.Min(y0, p[1]);
                    x1 = Mathf.Max(x1, p[0]); y1 = Mathf.Max(y1, p[1]);
                }
                if (x1 - x0 < 0.05f || y1 - y0 < 0.05f) continue;
                raw.Boxes.Add(new Box((x0 - pivot.x) / k, (y0 - pivot.y) / k, (x1 - pivot.x) / k, (y1 - pivot.y) / k));
            }
            return raw.Boxes.Count > 0 ? raw.Normalized() : null;
        }

        /// <summary>World-space outlines of the solid (non-trigger) colliders of a tower part.</summary>
        public static List<List<float[]>> Polygons(TowerPart part)
        {
            var res = new List<List<float[]>>();
            if (part == null) return res;
            Collider2D[] cols;
            try { cols = part.colliders; } catch { return res; }
            if (cols == null) return res;
            foreach (var c in cols)
            {
                if (c == null || c.isTrigger) continue;
                var tr = c.transform;
                var box = c as BoxCollider2D;
                if (box != null)
                {
                    var o = box.offset;
                    var h = box.size * 0.5f;
                    res.Add(new List<float[]>
                    {
                        P(tr.TransformPoint(new Vector3(o.x - h.x, o.y - h.y, 0))),
                        P(tr.TransformPoint(new Vector3(o.x + h.x, o.y - h.y, 0))),
                        P(tr.TransformPoint(new Vector3(o.x + h.x, o.y + h.y, 0))),
                        P(tr.TransformPoint(new Vector3(o.x - h.x, o.y + h.y, 0))),
                    });
                    continue;
                }
                var pc = c as PolygonCollider2D;
                if (pc != null)
                {
                    for (int k = 0; k < pc.pathCount; k++)
                    {
                        var path = new List<float[]>();
                        foreach (var v in pc.GetPath(k))
                            path.Add(P(tr.TransformPoint(new Vector3(v.x + pc.offset.x, v.y + pc.offset.y, 0))));
                        res.Add(path);
                    }
                    continue;
                }
                var b = c.bounds;
                if (b.size.x < 0.01f) continue;
                res.Add(new List<float[]>
                {
                    new[] { b.min.x, b.min.y }, new[] { b.max.x, b.min.y },
                    new[] { b.max.x, b.max.y }, new[] { b.min.x, b.max.y },
                });
            }
            return res;
        }

        private static float[] P(Vector3 v) { return new[] { v.x, v.y }; }

        /// <summary>Live pivot of a brick (its transform), not the cached position.</summary>
        public static Vector3 Pivot(WorldObject o)
        {
            try
            {
                var go = o.gameObject;
                if (go != null) return go.transform.position;
            }
            catch { }
            return o.globalPosition;
        }

        // ---------------- journal ----------------

        internal static string Decision(Brick brick, Shape shape, float px, PlanContext ctx, Skyline sky, List<Candidate> list, Candidate chosen, int replan = 0, string intent = null, float millis = -1)
        {
            var j = new Json().Obj();
            j.P("r", brick.resourceId).P("px", px).P("py", Pivot(brick).y).P("rot", brick.zRotation);
            if (millis >= 0) j.P("ms", millis);
            if (replan > 0) j.P("replan", replan);
            if (intent != null) j.P("intent", intent);
            j.Key("ctx").Obj().P("kind", ctx.Kind.ToString()).P("floorL", ctx.FloorLeft).P("floorR", ctx.FloorRight).P("floorTop", ctx.FloorTop)
                .P("target", ctx.TargetHeight).P("rangeL", ctx.RangeLeft).P("rangeR", ctx.RangeRight).P("snap", ctx.NudgeSnap).P("offY", ctx.LocalOffsetY)
                .P("wind", ctx.Wind).EndObj();
            j.Key("shape").Arr();
            foreach (var b in shape.Boxes) j.Arr().Num(b.MinX).Num(b.MinY).Num(b.MaxX).Num(b.MaxY).EndArr();
            j.EndArr();
            // skyline every 0.1 over the move range (enough to replay the decision offline)
            float l = float.IsNaN(ctx.RangeLeft) ? ctx.FloorLeft - 5 : ctx.RangeLeft - 3;
            float r = float.IsNaN(ctx.RangeRight) ? ctx.FloorRight + 5 : ctx.RangeRight + 3;
            j.Key("sky").Obj().P("x0", l).P("dx", 0.1f).Key("h").Arr();
            for (float x = l; x <= r + 1e-3f; x += 0.1f)
            {
                float h = sky.At(x);
                if (h <= Skyline.NoSupport / 2) j.Null(); else j.Num(h);
            }
            j.EndArr().EndObj();
            j.Key("top").Arr();
            for (int i = 0; i < Math.Min(6, list.Count); i++) WriteCandidate(j, list[i]);
            j.EndArr();
            j.Key("chosen");
            if (chosen == null) j.Null(); else WriteCandidate(j, chosen);
            j.EndObj();
            return j.ToString();
        }

        private static void WriteCandidate(Json j, Candidate c)
        {
            j.Obj().P("q", c.QuarterTurns).P("x", c.PivotX).P("y", c.PivotY).P("score", c.Score).P("holes", c.Holes).P("wells", c.Wells)
                .P("void", c.Void).P("margin", c.SupportMargin).P("contact", c.Contact).P("top", c.TopAfter).P("tuck", c.Tuck);
            if (c.Tuck) j.P("dropX", c.DropX).P("tuckY", c.TuckY).P("nudges", c.TuckNudges).P("window", c.TuckWindow);
            if (c.Anchored) j.P("anchored", true);
            if (c.Fused) j.P("fused", true);
            if (c.Leaning) j.P("leaning", true);
            if (c.Finisher) j.P("finisher", true);
            if (c.Features != null)
            {
                j.P("structTip", c.Features[Weights.StructTip]).P("counter", c.Features[Weights.Counterweight]).P("offGrid", c.Features[Weights.OffGrid]);
            }
            if (!float.IsNaN(c.NextScore)) j.P("next", c.NextScore);
            j.EndObj();
        }

        /// <summary>Writes the last decision together with where the brick really ended up.</summary>
        private void FlushJournal(AbstractGameController game)
        {
            if (_journalDecision == null) return;
            try
            {
                if (!string.IsNullOrEmpty(JournalPath))
                {
                    var j = new Json().Obj();
                    j.P("t", DateTime.Now.ToString("HH:mm:ss")).P("mode", _journalMode).P("skill", EffectiveSkill);
                    j.Key("decision").Raw(_journalDecision);
                    j.Key("result").Obj();
                    bool inTower = false;
                    var tower = game != null ? StateReader.F(game, "_tower") as Tower : null;
                    if (tower != null && tower.towerParts != null)
                        foreach (var p in tower.towerParts) if (ReferenceEquals(p, _journalBrick)) { inTower = true; break; }
                    j.P("inTower", inTower);
                    if (_journalBrick != null && _journalBrick.hasGameObject && _journalBrick.gameObject != null)
                    {
                        var pv = Pivot(_journalBrick);
                        j.P("x", pv.x).P("y", pv.y).P("rot", _journalBrick.zRotation);
                        // landed tilted or far below the plan: worth an UNDO if we have it
                        float tilt = Mathf.Abs(Mathf.DeltaAngle(_journalBrick.zRotation, Mathf.Round(_journalBrick.zRotation / 90f) * 90f));
                        if (inTower && (tilt > 12f || pv.y < PlanPivotY - 1.2f)) _undoWanted = true;
                    }
                    j.EndObj();
                    j.EndObj();
                    var fi = new FileInfo(JournalPath);
                    if (fi.Exists && fi.Length > 4 * 1024 * 1024) File.Delete(JournalPath);
                    File.AppendAllText(JournalPath, j.ToString() + "\n");
                }
            }
            catch { }
            _journalDecision = null;
            _journalBrick = null;
        }

        // ---------------- for /state and the panel ----------------

        public void Write(Json j)
        {
            j.Obj();
            j.P("enabled", Enabled);
            j.P("skill", Skill);
            j.P("adaptive", Adaptive);
            j.P("effectiveSkill", EffectiveSkill);
            j.P("spells", SpellMode);
            j.P("phase", State.ToString());
            j.P("note", Note);
            j.P("game", GameId);
            j.P("rotateRight", _rightTurnLearned ? (_rightTurn == 1 ? "ccw" : "cw") : "cw?");
            j.Key("plan");
            if (Plan == null || Plan.Shape == null) j.Null();
            else
            {
                j.Obj();
                j.P("x", PlanPivotX).P("y", PlanPivotY).P("score", Plan.Score).P("rot", Plan.QuarterTurns * 90).P("tuck", Plan.Tuck);
                j.P("holes", Plan.Holes).P("wells", Plan.Wells).P("top", Plan.TopAfter).P("margin", Plan.SupportMargin);
                j.Key("boxes").Arr();
                foreach (var b in Plan.Shape.Boxes)
                {
                    j.Arr();
                    j.Arr().Num(PlanPivotX + b.MinX).Num(PlanPivotY + b.MinY).EndArr();
                    j.Arr().Num(PlanPivotX + b.MaxX).Num(PlanPivotY + b.MinY).EndArr();
                    j.Arr().Num(PlanPivotX + b.MaxX).Num(PlanPivotY + b.MaxY).EndArr();
                    j.Arr().Num(PlanPivotX + b.MinX).Num(PlanPivotY + b.MaxY).EndArr();
                    j.EndArr();
                }
                j.EndArr();
                j.EndObj();
            }
            j.EndObj();
        }
    }

    /// <summary>
    /// Records what human players do: the tower and the brick when it appears, and where they put it.
    /// The planner can then be fitted to choose like them (weights per mode → pur_weights.txt).
    /// </summary>
    public class HumanRecorder
    {
        public string Path;

        private class Track
        {
            public Brick Brick;
            public string Snapshot;
            public string Who;
            public string Mode;
        }

        private readonly Dictionary<AbstractGameController, Track> _tracks = new Dictionary<AbstractGameController, Track>();

        public void Tick(List<AbstractGameController> games, object mode, string purSlot)
        {
            if (string.IsNullOrEmpty(Path)) return;
            var seen = new HashSet<AbstractGameController>();
            foreach (var g in games)
            {
                var lgpc = StateReader.F(g, "_localGamePlayController");
                if (lgpc == null) continue;
                var id = StateReader.F(lgpc, "_gameControllerId") as string;
                if (id == purSlot || g.id == purSlot) continue;
                seen.Add(g);
                var brick = StateReader.F(lgpc, "_currentBrick") as Brick;
                Track t;
                _tracks.TryGetValue(g, out t);
                if (t != null && ReferenceEquals(t.Brick, brick)) continue;
                if (t != null && t.Brick != null && t.Snapshot != null) Flush(g, t);
                t = new Track { Brick = brick, Who = id ?? g.id, Mode = mode != null ? mode.GetType().Name : null };
                _tracks[g] = t;
                if (brick == null || g.finished) continue;
                try
                {
                    var control = StateReader.F(lgpc, "_brickControl") as BrickControl;
                    float step = control != null && control.brickMoveStep > 0.01f ? control.brickMoveStep : 0.5f;
                    var ctx = PurBot.BuildContext(g, lgpc, brick, control, mode, step);
                    var shape = PurBot.ReadShape(brick);
                    if (ctx == null || shape == null) continue;
                    Skyline sky;
                    Occupancy occ;
                    PurBot.BuildWorld(g, brick, ctx, out sky, out occ, false);
                    t.Snapshot = PurBot.Decision(brick, shape, PurBot.Pivot(brick).x, ctx, sky, new List<Candidate>(), null);
                }
                catch { t.Snapshot = null; }
            }
            var gone = new List<AbstractGameController>();
            foreach (var kv in _tracks) if (!seen.Contains(kv.Key)) gone.Add(kv.Key);
            foreach (var g in gone)
            {
                var t = _tracks[g];
                if (t.Brick != null && t.Snapshot != null) Flush(g, t);
                _tracks.Remove(g);
            }
        }

        private void Flush(AbstractGameController g, Track t)
        {
            try
            {
                var j = new Json().Obj();
                j.P("t", DateTime.Now.ToString("HH:mm:ss")).P("who", t.Who).P("mode", t.Mode);
                j.Key("decision").Raw(t.Snapshot);
                j.Key("result").Obj();
                bool inTower = false;
                var tower = StateReader.F(g, "_tower") as Tower;
                if (tower != null && tower.towerParts != null)
                    foreach (var p in tower.towerParts) if (ReferenceEquals(p, t.Brick)) { inTower = true; break; }
                j.P("inTower", inTower);
                if (t.Brick.hasGameObject && t.Brick.gameObject != null)
                {
                    var pv = PurBot.Pivot(t.Brick);
                    j.P("x", pv.x).P("y", pv.y).P("rot", t.Brick.zRotation);
                }
                j.EndObj().EndObj();
                var fi = new FileInfo(Path);
                if (fi.Exists && fi.Length > 8 * 1024 * 1024) File.Delete(Path);
                File.AppendAllText(Path, j.ToString() + "\n");
            }
            catch { }
            t.Snapshot = null;
        }
    }
}
