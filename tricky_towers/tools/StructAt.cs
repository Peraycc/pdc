using System; using System.Collections.Generic; using System.Globalization; using System.IO; using System.Linq; using PurBridge.Bot;
static class StructAt {
  static float P(string s){return float.Parse(s,CultureInfo.InvariantCulture);}
  static void Main(string[] a){
    // a[0]: file with lines "F/P pid x y x y ..." for one moment
    var parts=new Dictionary<int,List<Box>>(); var floor=new List<Box>(); string label=null;
    Action flush=()=>{ if(label==null)return; var bs=new List<Body>(); var f0=Body.FromBoxes(floor,true); f0.Floor=true; bs.Add(f0);
        foreach(var kv in parts) bs.Add(Body.FromBoxes(kv.Value)); Console.WriteLine(label+" "+new Structure(bs).BaseTip.ToString(CultureInfo.InvariantCulture)); parts.Clear(); floor.Clear(); };
    if (a.Length>1) { foreach(var line in File.ReadAllLines(a[0])){ if(line.StartsWith("=== ")){ flush(); label=line.Substring(4); continue; }
        var t=line.Split(' '); if(t.Length<4)continue; var poly=new List<float[]>(); for(int k=2;k+1<t.Length;k+=2) poly.Add(new[]{P(t[k]),P(t[k+1])});
        var b=Body.BoundsOf(poly); if(t[0]=="F") floor.Add(b); else { int id=int.Parse(t[1]); if(!parts.ContainsKey(id)) parts[id]=new List<Box>(); parts[id].Add(b);} } flush(); return; }
    foreach(var line in File.ReadAllLines(a[0])){ var t=line.Split(' '); if(t.Length<4)continue;
      var poly=new List<float[]>(); for(int k=2;k+1<t.Length;k+=2) poly.Add(new[]{P(t[k]),P(t[k+1])});
      var b=Body.BoundsOf(poly); if(t[0]=="F") floor.Add(b); else { int id=int.Parse(t[1]); if(!parts.ContainsKey(id)) parts[id]=new List<Box>(); parts[id].Add(b);} }
    var bodies=new List<Body>(); var fb=Body.FromBoxes(floor,true); fb.Floor=true; bodies.Add(fb);
    foreach(var kv in parts) bodies.Add(Body.FromBoxes(kv.Value));
    Structure.Debug=new List<string>();
    var st=new Structure(bodies); Console.WriteLine("base tip "+st.BaseTip);
    foreach(var d in Structure.Debug) Console.WriteLine("  "+d);
  }
}
