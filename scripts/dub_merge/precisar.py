"""Corte exato pelo som. spec: {tag: [[t0, off], ...]} com t0 aproximado (faixa +-R0 s).
Para cada corte compara, em janelas de 3 s a cada 0,5 s, a correlacao no atraso de antes (a)
e no de depois (b); o corte e o ponto que deixa mais 'a' antes e mais 'b' depois.
Grava <tag>_fix2_align.json com faixa de 2 s (refine_cuts nao mexe; place acha a pausa)."""
import json, os, sys
import numpy as np
sys.path.insert(0, r"C:\Users\Vendel\Desktop\Projetos\a71\NUVIO\scripts\dub_merge")
import align as al
W = r"D:\Series\DesperateHousewives\_work"; D = os.path.join(W, "diag"); F = al.FPS
spec = json.load(open(sys.argv[1]))
def corr(fd, fo, t, off, w=3.0, slack=3):
    s0 = int(t*F); n = int(w*F); x = fd[s0:s0+n]; best = -1
    for d in range(-slack, slack+1):
        o0 = s0 + int(round(off*F)) + d
        if o0 < 0 or o0+n > len(fo): continue
        y = fo[o0:o0+n]; v = float(np.dot(x, y)/(np.linalg.norm(x)*np.linalg.norm(y)+1e-9)); best = max(best, v)
    return best
for tag, segs in spec.items():
    f = os.path.join(W, "failed", tag)
    a = json.load(open(os.path.join(D, f"{tag}_fix_align.json")))
    fd = al.flux(al.load_audio(os.path.join(f, f"{tag}_pt0.mp4"), 0))
    fo = al.flux(al.load_audio(os.path.join(f, f"{tag}_hd.mkv"), a.get("hd_idx", 0)))
    end = len(fd)/F; out = []; rep = []
    for i, (t0, off, R0) in enumerate(segs):
        s = {"t0": 0.0 if i == 0 else t0, "off": off, "score": 0.3}
        if i:
            pa = segs[i-1][1]; ts = np.arange(t0-R0, t0+R0, 0.5)
            d = np.array([corr(fd, fo, t, pa) - corr(fd, fo, t, off) for t in ts])
            # corte em ts[k]: soma de d antes (quer positivo) menos soma depois (quer negativo)
            sc = [d[:k].sum() - d[k:].sum() for k in range(len(ts)+1)]
            k = int(np.argmax(sc)); c = float(ts[min(k, len(ts)-1)]) + 1.5
            s["t0"] = round(c, 2); s["cut_lo"], s["cut_hi"] = round(c-1, 2), round(c+1, 2)
            out[-1]["t1"] = s["t0"]
            rep.append(f"{pa}->{off} corte {c:.1f} (forca {max(sc):.1f})")
        out.append(s)
    out[-1]["t1"] = round(end, 2)
    a["segments"] = out
    json.dump(a, open(os.path.join(D, f"{tag}_fix2_align.json"), "w"), indent=1)
    print(tag, "|", " ; ".join(rep), flush=True)
