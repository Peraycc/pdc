using System.Collections.Generic;
using UnityEngine;

namespace PurBridge
{
    /// <summary>Ring buffer of match events for the PUR core (/events?since=N).</summary>
    public static class Events
    {
        private struct Ev
        {
            public int Seq;
            public float T;
            public string Type;
            public string Who;
            public bool Pur;
            public string Detail;
        }

        private static readonly object Lock = new object();
        private static readonly List<Ev> Buffer = new List<Ev>();
        private static int _seq;
        private const int Max = 400;

        /// <summary>Controller slot of Pur's gamepad, set by the plugin every tick.</summary>
        public static volatile string PurSlot;

        public static void Add(string type, string who, string detail)
        {
            lock (Lock)
            {
                Buffer.Add(new Ev
                {
                    Seq = ++_seq,
                    T = Time.realtimeSinceStartup,
                    Type = type,
                    Who = who,
                    Pur = who != null && who == PurSlot,
                    Detail = detail
                });
                if (Buffer.Count > Max) Buffer.RemoveRange(0, Buffer.Count - Max);
            }
        }

        public static int Count { get { lock (Lock) return _seq; } }

        /// <summary>Each new event as its own JSON object (for the replay file); last = the newest sequence number.</summary>
        public static List<string> Since(int since, out int last)
        {
            var res = new List<string>();
            lock (Lock)
            {
                last = _seq;
                foreach (var e in Buffer)
                {
                    if (e.Seq <= since) continue;
                    res.Add(new Json().Obj().P("type", e.Type).P("who", e.Who).P("pur", e.Pur).P("detail", e.Detail).EndObj().ToString());
                }
            }
            return res;
        }

        public static string Since(int since, int limit = 100)
        {
            var j = new Json().Obj();
            lock (Lock)
            {
                j.P("last", _seq);
                j.Key("events").Arr();
                int n = 0;
                foreach (var e in Buffer)
                {
                    if (e.Seq <= since) continue;
                    if (n++ >= limit) break;
                    j.Obj().P("seq", e.Seq).P("t", e.T).P("type", e.Type).P("who", e.Who).P("pur", e.Pur).P("detail", e.Detail).EndObj();
                }
                j.EndArr();
            }
            return j.EndObj().ToString();
        }
    }
}
