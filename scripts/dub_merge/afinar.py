"""Para cada episodio: encaixe pela fala (speech_align) -> afina o atraso de cada trecho pelo som
(janelas de 20 s com pico forte) -> grava <tag>_fix_align.json. Uso: afinar.py S08E01 ..."""
import json, os, subprocess, sys, statistics
import numpy as np
from scipy.signal import fftconvolve
sys.path.insert(0, r"C:\Users\Vendel\Desktop\Projetos\a71\NUVIO\scripts\dub_merge")
import align as al
W = r"D:\Series\DesperateHousewives\_work"; D = os.path.join(W, "diag")
SA = r"C:\Users\Vendel\Desktop\Projetos\a71\NUVIO\scripts\dub_merge\speech_align.py"
F = al.FPS
def scan(fd, fo, t0, t1, base, win=20, R=F):
    res = []; t = t0
    while t + win <= t1:
        s0 = int(t*F); x = fd[s0:s0+int(win*F)]; o0 = s0 + int(round(base*F)) - R
        y = fo[o0:o0+len(x)+2*R] if o0 >= 0 else np.zeros(0)
        if len(y) == len(x)+2*R and np.linalg.norm(x) > 0:
            c = fftconvolve(y, x[::-1], mode="valid")
            c = c/(np.sqrt(np.maximum(fftconvolve(y*y, np.ones(len(x)), mode="valid"),0))*np.linalg.norm(x)+1e-9)
            k = int(np.argmax(c)); res.append((t, round((o0+k-s0)/F, 2), float(c[k])))
        t += win/2
    return res
for tag in sys.argv[1:]:
    f = os.path.join(W, "failed", tag); hd = os.path.join(f, f"{tag}_hd.mkv"); dub = os.path.join(f, f"{tag}_pt0.mp4")
    sp = os.path.join(D, f"{tag}_sp_align.json")
    if not os.path.isfile(sp):
        subprocess.run([sys.executable, SA, dub, hd, sp, "--hd-audio", "0"], capture_output=True)
    if not os.path.isfile(sp):
        print(tag, "speech_align falhou", flush=True); continue
    a = json.load(open(sp)); a["hd_idx"] = 0
    fd, fo = al.flux(al.load_audio(dub, 0)), al.flux(al.load_audio(hd, 0))
    rep = []
    for s in a["segments"]:
        r = scan(fd, fo, s["t0"] + 5, s["t1"] - 5, s["off"])
        strong = [o for _, o, p in r if p >= 0.2]
        if len(strong) >= 2:
            m = statistics.median(strong); near = [o for o in strong if abs(o - m) <= 0.03]
            if len(near) >= max(2, 0.6*len(strong)):
                rep.append(f"{s['t0']:.0f}-{s['t1']:.0f}: {s['off']}->{m} ({len(near)}/{len(strong)})"); s["off"] = m; continue
        rep.append(f"{s['t0']:.0f}-{s['t1']:.0f}: {s['off']} sem prova ({len(strong)} fortes: {strong[:6]})")
    json.dump(a, open(os.path.join(D, f"{tag}_fix_align.json"), "w"), indent=1)
    print(tag, "|", " ; ".join(rep), flush=True)
