"""Prende cada corte do <tag>_fix_align.json na faixa que o SOM prova (mapa de atraso a cada 5 s).
Grava <tag>_fix2_align.json. Uso: apertar.py S08E01 ..."""
import json, os, sys
import numpy as np
from scipy.signal import fftconvolve
sys.path.insert(0, r"C:\Users\Vendel\Desktop\Projetos\a71\NUVIO\scripts\dub_merge")
import align as al
W = r"D:\Series\DesperateHousewives\_work"; D = os.path.join(W, "diag"); F = al.FPS
WIN, STEP, STRONG, TOL = 10.0, 5.0, 0.2, 0.06
def mapa(fd, fo, lo_off, hi_off):
    R0, R1 = int((lo_off - 1) * F), int((hi_off + 1) * F); out = []; t = 0.0
    n = int(WIN * F); ones = np.ones(n)
    while (t + WIN) * F < len(fd):
        s0 = int(t * F); x = fd[s0:s0 + n]; o0 = s0 + R0
        if o0 >= 0 and o0 + n + (R1 - R0) <= len(fo) and np.linalg.norm(x) > 0:
            y = fo[o0:o0 + n + (R1 - R0)]
            c = fftconvolve(y, x[::-1], mode="valid")
            c = c / (np.sqrt(np.maximum(fftconvolve(y * y, ones, mode="valid"), 0)) * np.linalg.norm(x) + 1e-9)
            k = int(np.argmax(c)); out.append((t, round((o0 + k - s0) / F, 2), float(c[k])))
        t += STEP
    return out
for tag in sys.argv[1:]:
    f = os.path.join(W, "failed", tag)
    a = json.load(open(os.path.join(D, f"{tag}_fix_align.json")))
    S = a["segments"]
    fd = al.flux(al.load_audio(os.path.join(f, f"{tag}_pt0.mp4"), 0))
    fo = al.flux(al.load_audio(os.path.join(f, f"{tag}_hd.mkv"), a.get("hd_idx", 0)))
    m = mapa(fd, fo, min(s["off"] for s in S), max(s["off"] for s in S))
    strong = [(t, o) for t, o, p in m if p >= STRONG]
    rep = []
    for i in range(1, len(S)):
        p, n = S[i - 1], S[i]
        A = [t + WIN for t, o in strong if abs(o - p["off"]) <= TOL and p["t0"] - 5 <= t and t + WIN <= n["t1"] + 5]
        B = [t for t, o in strong if abs(o - n["off"]) <= TOL and p["t0"] - 5 <= t and t + WIN <= n["t1"] + 5]
        lastA = max([x for x in A if not B or x <= max(B) + WIN], default=None)
        firstB = min([x for x in B if lastA is None or x >= lastA - WIN], default=None)
        lo, hi = n.get("cut_lo", n["t0"] - 30), n.get("cut_hi", n["t0"] + 30)
        if lastA is not None: lo = max(lo, lastA - WIN / 2)
        if firstB is not None: hi = min(hi, firstB + WIN / 2)
        if lo >= hi:  # faixa da fala nao bate com o som: confia no som
            lo = (lastA - WIN / 2) if lastA is not None else hi - 10
            hi = (firstB + WIN / 2) if firstB is not None else lo + 10
        lo, hi = round(lo, 1), round(hi, 1)
        mid = round((lo + hi) / 2, 2)
        p["t1"] = n["t0"] = mid; n["cut_lo"], n["cut_hi"] = lo, hi
        rep.append(f"{p['off']}->{n['off']} corte {lo}-{hi} (somA {lastA} somB {firstB})")
    json.dump(a, open(os.path.join(D, f"{tag}_fix2_align.json"), "w"), indent=1)
    json.dump(m, open(os.path.join(D, f"{tag}_mapa.json"), "w"))
    print(tag, "|", " ; ".join(rep), flush=True)
