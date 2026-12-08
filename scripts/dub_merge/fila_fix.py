"""Fila T7: monta cada episodio com o encaixe pela fala, um por vez. Aprovado -> Season 07 + registro."""
import json, os, subprocess, sys, glob
sys.path.insert(0, r"C:\Users\Vendel\Desktop\Projetos\a71\NUVIO\scripts\dub_merge")
import register
W = r"D:\Series\DesperateHousewives\_work"; D = os.path.join(W, "diag")
MERGE = r"C:\Users\Vendel\Desktop\Projetos\a71\NUVIO\scripts\dub_merge\merge.py"
for tag in sys.argv[1:]:
    f = os.path.join(W, "failed", tag)
    al = os.path.join(D, f"{tag}_fix2_align.json")
    if not os.path.isfile(al): al = os.path.join(D, f"{tag}_fix_align.json")
    if not os.path.isfile(al): al = os.path.join(D, f"{tag}_sp_align.json")
    a = json.load(open(al))
    hd = os.path.join(f, f"{tag}_hd.mkv")
    dubs = sorted(glob.glob(os.path.join(f, f"{tag}_pt*.mp4")))
    out = os.path.join(D, f"{tag}.mkv")
    r = subprocess.run([sys.executable, MERGE, dubs[0], hd, out, "--align", al, "--force",
                        "--hd-audio", str(a.get("hd_idx", 0))], capture_output=True, text=True)
    open(os.path.join(D, f"{tag}.json"), "w").write(r.stdout)
    open(os.path.join(D, f"{tag}.err"), "w").write(r.stderr[-5000:])
    try:
        j = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        j = {"status": "erro"}
    bad = [w for w in j.get("speech", {}).get("windows", []) if not w["ok"]]
    bad += [s for s in j.get("speech", {}).get("splices", []) if not s["ok"]]
    print(tag, j.get("status"), "| cortes", j.get("cuts"), "| som ruim", j.get("verify", {}).get("bad"), "| fala ruim", bad, flush=True)
    if j.get("status") == "ok":
        s, e = int(tag[1:3]), int(tag[4:6])
        dst = rf"D:\Series\DesperateHousewives\Season {s:02d}\Desperate Housewives {tag}.mkv"
        os.replace(out, dst)
        p = os.path.join(W, "state.json"); st = json.load(open(p, encoding="utf-8"))
        st.setdefault(tag, {}).update(status="ok", file=dst)
        json.dump(st, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(tag, "OK registrado", register.register_one(s, e, dst), flush=True)
