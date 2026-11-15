using System;
using System.IO;
using System.Text;
using System.Collections.Generic;

public static class Schema {
    static byte[] d;
    static uint rdataVA, rdataRaw, rdataSize;

    public static void Load(string path) {
        d = File.ReadAllBytes(path);
        int pe = BitConverter.ToInt32(d, 0x3C);
        int opt = pe + 24;
        int nsec = BitConverter.ToUInt16(d, pe + 6);
        int secStart = opt + BitConverter.ToUInt16(d, pe + 20);
        for (int i = 0; i < nsec; i++) {
            int o = secStart + i * 40;
            string name = Encoding.ASCII.GetString(d, o, 8).TrimEnd('\0');
            uint vs = BitConverter.ToUInt32(d, o + 8), va = BitConverter.ToUInt32(d, o + 12);
            uint raw = BitConverter.ToUInt32(d, o + 20);
            if (name == ".rdata") { rdataVA = va; rdataRaw = raw; rdataSize = vs; }
        }
    }

    static long FileOfRva(uint rva) { return (long)rdataRaw + (rva - rdataVA); }

    static string StrAtRva(uint rva) {
        long f = FileOfRva(rva);
        if (f < 0 || f >= d.Length) return "?";
        int e = (int)f;
        while (e < d.Length && d[e] != 0 && e - f < 96) e++;
        return Encoding.ASCII.GetString(d, (int)f, e - (int)f);
    }

    public static string Field(string field) {
        byte[] pat = Encoding.ASCII.GetBytes(field + "\0");
        long strFile = -1;
        for (long i = 0; i + pat.Length < d.Length; i++) {
            if (d[i] != pat[0]) continue;
            bool ok = true;
            for (int j = 1; j < pat.Length; j++) if (d[i + j] != pat[j]) { ok = false; break; }
            if (ok) { strFile = i; break; }
        }
        if (strFile < 0) return field.PadRight(22) + " string absent";

        uint strRva = (uint)(strFile - rdataRaw) + rdataVA;
        uint tagged = strRva | 0x80000000u;
        byte[] tp = BitConverter.GetBytes(tagged);

        var hits = new List<long>();
        for (long i = 0; i + 4 < d.Length; i++) {
            if (d[i] != tp[0] || d[i + 1] != tp[1] || d[i + 2] != tp[2] || d[i + 3] != tp[3]) continue;
            hits.Add(i);
            if (hits.Count > 6) break;
        }
        if (hits.Count == 0) return field.PadRight(22) + " no tagged ref";

        var sb = new StringBuilder();
        foreach (long h in hits) {
            uint off = BitConverter.ToUInt32(d, (int)(h - 0x10));
            uint typeTag = BitConverter.ToUInt32(d, (int)(h - 8));
            string type = ((typeTag & 0x80000000u) != 0) ? StrAtRva(typeTag & 0x7FFFFFFFu) : "?";
            sb.AppendLine(field.PadRight(22) + "0x" + off.ToString("X4") + "   type " + type + "   @0x" + h.ToString("X"));
        }
        return sb.ToString().TrimEnd('\n');
    }
}
