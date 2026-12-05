using System.Globalization;
using System.Text;

namespace PurBridge
{
    /// <summary>Tiny JSON writer (the game's .NET 3.5 has no JSON library).</summary>
    public class Json
    {
        private readonly StringBuilder _sb = new StringBuilder(4096);
        private bool _needComma;

        public override string ToString() { return _sb.ToString(); }

        private void Comma()
        {
            if (_needComma) _sb.Append(',');
            _needComma = false;
        }

        public Json Obj() { Comma(); _sb.Append('{'); return this; }
        public Json EndObj() { _sb.Append('}'); _needComma = true; return this; }
        public Json Arr() { Comma(); _sb.Append('['); return this; }
        public Json EndArr() { _sb.Append(']'); _needComma = true; return this; }

        public Json Key(string k)
        {
            Comma();
            Str(k);
            _sb.Append(':');
            _needComma = false;
            return this;
        }

        public Json Str(string s)
        {
            Comma();
            if (s == null) { _sb.Append("null"); _needComma = true; return this; }
            _sb.Append('"');
            foreach (char c in s)
            {
                switch (c)
                {
                    case '"': _sb.Append("\\\""); break;
                    case '\\': _sb.Append("\\\\"); break;
                    case '\n': _sb.Append("\\n"); break;
                    case '\r': _sb.Append("\\r"); break;
                    case '\t': _sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) _sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else _sb.Append(c);
                        break;
                }
            }
            _sb.Append('"');
            _needComma = true;
            return this;
        }

        public Json Num(float f)
        {
            Comma();
            if (float.IsNaN(f) || float.IsInfinity(f)) _sb.Append("null");
            else _sb.Append(f.ToString("0.###", CultureInfo.InvariantCulture));
            _needComma = true;
            return this;
        }

        public Json Num(int i)
        {
            Comma();
            _sb.Append(i.ToString(CultureInfo.InvariantCulture));
            _needComma = true;
            return this;
        }

        public Json Bool(bool b)
        {
            Comma();
            _sb.Append(b ? "true" : "false");
            _needComma = true;
            return this;
        }

        public Json Null()
        {
            Comma();
            _sb.Append("null");
            _needComma = true;
            return this;
        }

        public Json Raw(string raw)
        {
            Comma();
            _sb.Append(raw);
            _needComma = true;
            return this;
        }

        // key + value shortcuts
        public Json P(string k, string v) { return Key(k).Str(v); }
        public Json P(string k, float v) { return Key(k).Num(v); }
        public Json P(string k, int v) { return Key(k).Num(v); }
        public Json P(string k, bool v) { return Key(k).Bool(v); }
    }
}
