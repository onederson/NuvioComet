"""Registra episódios prontos (em D:) na biblioteca offline do Comet do A71 como "No PC".

Cada item ganha `remote_url` apontando para serve_lan.py no PC. O Comet só mostra o item
quando o PC responde, e repassa o vídeo para a TV (rota /offline).

Uso: python register.py            -> registra todos os episódios "ok" do state.json
     (o batch.py chama register_one() a cada episódio aprovado)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
A71_PS1 = os.path.join(os.path.dirname(HERE), "a71.ps1")
DEVICE = "192.168.3.44:5555"
PC_BASE = "http://192.168.3.37:8790"
SERIES_ROOT = r"D:\Series"
IMDB, TITLE = "tt0410975", "Desperate Housewives"

MERGE_PY = r'''
import json, os
p = "/opt/comet/data/offline_library.json"
new = json.load(open("/tmp/_dh_register.json", encoding="utf-8"))
d = json.load(open(p, encoding="utf-8")) if os.path.isfile(p) else {"items": {}}
for k, v in new.items():
    old = d["items"].get(k) or {}
    # copia local antiga no A71 continua valendo como preferida se existir
    if old.get("path") and not old.get("remote_url") and os.path.isfile("/opt/comet/" + old["path"]):
        continue
    d["items"][k] = v
t = p + ".tmp"
json.dump(d, open(t, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
os.replace(t, p)
os.remove("/tmp/_dh_register.json")
print("REGISTRADOS", len(new))
'''


def entry(s: int, e: int, path: str) -> dict:
    rel = os.path.relpath(path, SERIES_ROOT).replace(os.sep, "/")
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout.strip()
    return {
        "media_id": f"{IMDB}:{s}:{e}", "media_type": "series", "imdb": IMDB, "title": TITLE,
        "season": s, "episode": e,
        "remote_url": f"{PC_BASE}/{urllib.parse.quote(rel)}",
        "path": "", "filename": f"Desperate.Housewives.S{s:02d}E{e:02d}.1080p.Dublado.PT-BR.mkv",
        "size": os.path.getsize(path), "width": 1920, "height": 1080,
        "duration_s": float(dur or 0), "dubbed": True,
        "source": "dub_merge (PC D:)", "downloaded_at": int(time.time()),
    }


def push(entries: dict) -> bool:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False)
        tmp = f.name
    try:
        subprocess.run(["adb", "-s", DEVICE, "push", tmp, "/data/local/tmp/_dh_register.json"],
                       capture_output=True, check=True)
        subprocess.run(["pwsh", "-NoProfile", "-File", A71_PS1,
                        "mv /data/local/tmp/_dh_register.json /data/debian/tmp/_dh_register.json"],
                       capture_output=True, check=True)
        r = subprocess.run(["pwsh", "-NoProfile", "-File", A71_PS1, "-Chroot",
                            "python3 - <<'EOF'\n" + MERGE_PY + "\nEOF"], capture_output=True, text=True)
        return "REGISTRADOS" in r.stdout
    finally:
        os.unlink(tmp)


def register_one(s: int, e: int, path: str) -> bool:
    return push({f"{IMDB}:{s}:{e}": entry(s, e, path)})


def main() -> int:
    st = json.load(open(os.path.join(SERIES_ROOT, "DesperateHousewives", "_work", "state.json"), encoding="utf-8"))
    entries = {}
    for k, v in st.items():
        if v.get("status") == "ok" and os.path.isfile(v.get("file", "")):
            s, e = int(k[1:3]), int(k[4:6])
            entries[f"{IMDB}:{s}:{e}"] = entry(s, e, v["file"])
    ok = push(entries) if entries else True
    print(f"{len(entries)} episódios enviados ao A71: {'ok' if ok else 'FALHOU'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
