using InControl;
using UnityEngine;

namespace PurBridge
{
    /// <summary>
    /// Virtual gamepad for Pur. The game sees it as an ordinary InControl controller,
    /// so it gets a controller slot, can join in Player Select and plays like a person.
    /// </summary>
    public class PurDevice : InputDevice
    {
        public static readonly InputControlType[] Buttons =
        {
            InputControlType.DPadUp, InputControlType.DPadDown,
            InputControlType.DPadLeft, InputControlType.DPadRight,
            InputControlType.LeftTrigger, InputControlType.RightTrigger,
            InputControlType.LeftBumper, InputControlType.RightBumper,
            InputControlType.Action1, InputControlType.Action2,
            InputControlType.Action3, InputControlType.Action4,
            InputControlType.Options, InputControlType.Start, InputControlType.Back,
        };

        private readonly float[] _releaseAt = new float[Buttons.Length];
        private readonly bool[] _held = new bool[Buttons.Length];

        public PurDevice(string name) : base(name)
        {
            foreach (var b in Buttons)
                AddControl(b, b.ToString());
        }

        public override bool IsSupportedOnThisPlatform
        {
            get { return true; }
        }

        public static int IndexOf(InputControlType t)
        {
            for (int i = 0; i < Buttons.Length; i++)
                if (Buttons[i] == t) return i;
            return -1;
        }

        /// <summary>Press a button for a given time (a tap is ~0.06 s).</summary>
        public void Press(InputControlType t, float seconds)
        {
            int i = IndexOf(t);
            if (i < 0) return;
            float until = Time.realtimeSinceStartup + seconds;
            if (until > _releaseAt[i]) _releaseAt[i] = until;
        }

        /// <summary>Hold or release a button until told otherwise.</summary>
        public void SetHeld(InputControlType t, bool held)
        {
            int i = IndexOf(t);
            if (i >= 0) _held[i] = held;
        }

        public void ReleaseAll()
        {
            for (int i = 0; i < Buttons.Length; i++)
            {
                _held[i] = false;
                _releaseAt[i] = 0f;
            }
        }

        public bool IsDown(int i)
        {
            return _held[i] || Time.realtimeSinceStartup < _releaseAt[i];
        }

        public override void Update(ulong updateTick, float deltaTime)
        {
            for (int i = 0; i < Buttons.Length; i++)
                UpdateWithState(Buttons[i], IsDown(i), updateTick, deltaTime);
        }
    }
}
