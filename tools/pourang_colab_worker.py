# -*- coding: utf-8 -*-
"""
Google Colab Gigabit Downloader, Optimizer & GitHub Publisher for «آرشیو کامل آهنگ‌های عمو پورنگ»
- Auto-probes all source hosts in 6 seconds so geo-blocked hosts are skipped instantly (zero wasted timeout!)
- Streams live progress line-by-line
- Transcodes every MP3 cleanly via ffmpeg to crisp 96 kbps / 44.1 kHz MP3 with clean Persian ID3 tags
- Audio-fingerprint deduplication across hosts/titles
- Builds Unity-ready catalog.json + .txt lyrics & pushes directly to AftabStudio/amoo-pourang-assets
"""
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

REPO_OWNER = "AftabStudio"
REPO_NAME = "amoo-pourang-assets"
TOKEN = os.environ.get("GH_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("Missing GH_TOKEN environment variable!")

WORK = Path("/content/amoo_pourang_work")
REPO_DIR = WORK / REPO_NAME
TMP_DIR = WORK / "tmp_dl"

GENRE_META = [
    ("classic",     "ترانه‌های خاطره‌انگیز عمو پورنگ"),
    ("bache_mahal", "بچه محل"),
    ("kolbeh",      "کلبه عمو پورنگ"),
    ("mahale",      "محله گل و بلبل"),
    ("occasion",    "تولد، عید، ورزش و مناسبتی"),
]

ctx = ssl._create_unverified_context()
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "*/*",
}

def safe_url(url: str) -> str:
    p = urllib.parse.urlsplit(url.strip())
    enc_path = urllib.parse.quote(urllib.parse.unquote(p.path), safe="/:@!$&'()*+,;=-._~")
    enc_query = urllib.parse.quote(urllib.parse.unquote(p.query), safe="=&/:@!$'()*+,;-._~")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, enc_path, enc_query, ""))

def ensure_ffmpeg():
    if shutil.which("ffmpeg") is None:
        print("[SETUP] Installing ffmpeg...", flush=True)
        subprocess.run(["apt-get", "-qq", "update"], check=True)
        subprocess.run(["apt-get", "-qq", "install", "-y", "ffmpeg"], check=True)

def probe_host(host: str, sample_url: str) -> tuple[str, bool, str]:
    try:
        req = urllib.request.Request(safe_url(sample_url), headers={**HEADERS, "Range": "bytes=0-4095"})
        with urllib.request.urlopen(req, timeout=7, context=ctx) as r:
            chunk = r.read(2048)
            if len(chunk) > 200 and not chunk.lstrip().lower().startswith((b"<!doctype", b"<html")):
                return host, True, f"HTTP {r.status}"
            return host, False, "HTML/empty"
    except Exception as e:
        return host, False, str(e)[:60]

def download_bytes(url: str, timeout: int = 16) -> bytes:
    su = safe_url(url)
    req = urllib.request.Request(su, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        data = r.read()
    if len(data) < 25000:
        raise ValueError(f"Too small ({len(data)} bytes)")
    head = data[:256].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html", b"<head")):
        raise ValueError("Returned HTML instead of MP3")
    return data

def probe_duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0

def transcode_clean_mp3(src: Path, dst: Path, title: str) -> tuple[bool, float, str]:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(src),
        "-vn", "-map_metadata", "-1",
        "-c:a", "libmp3lame", "-b:a", "96k", "-ar", "44100", "-ac", "2",
        "-metadata", f"title={title}",
        "-metadata", "artist=عمو پورنگ",
        "-metadata", "album=آرشیو کامل عمو پورنگ",
        str(dst),
    ]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 15000:
        return False, 0.0, ""
    dur = probe_duration(dst)
    if dur < 8.0 or dur > 1800.0:
        dst.unlink(missing_ok=True)
        return False, 0.0, ""
    pcm = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{min(10.0, dur * 0.25):.1f}", "-t", "4", "-i", str(dst),
         "-f", "s16le", "-ac", "1", "-ar", "4000", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ).stdout
    ahash = hashlib.md5(pcm).hexdigest()[:16] if len(pcm) > 1000 else hashlib.md5(dst.read_bytes()[:65536]).hexdigest()[:16]
    return True, dur, ahash

def main():
    t0 = time.time()
    ensure_ffmpeg()
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    TMP_DIR.mkdir(parents=True)

    push_url = f"https://{REPO_OWNER}:{TOKEN}@github.com/{REPO_OWNER}/{REPO_NAME}.git"
    print(f"=== 1. Cloning {REPO_OWNER}/{REPO_NAME} ===", flush=True)
    subprocess.run(["git", "clone", "--depth", "1", push_url, str(REPO_DIR)], check=True)
    subprocess.run(["git", "config", "user.name", "Aftab Studio"], cwd=REPO_DIR, check=True)
    subprocess.run(["git", "config", "user.email", "aftabstudio02@gmail.com"], cwd=REPO_DIR, check=True)
    subprocess.run(["git", "config", "http.postBuffer", "524288000"], cwd=REPO_DIR, check=True)

    plan_path = REPO_DIR / "tools" / "pourang_plan_final.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    print(f"=== 2. Fast-probing all source hosts from Colab ({len(plan)} songs) ===", flush=True)

    sample_by_host = {}
    for it in plan:
        for m in it["mirrors"]:
            h = urllib.parse.urlparse(m).netloc
            if h not in sample_by_host:
                sample_by_host[h] = m

    live_hosts = set()
    dead_hosts = {}
    with ThreadPoolExecutor(max_workers=14) as ex:
        futs = [ex.submit(probe_host, h, u) for h, u in sample_by_host.items()]
        for fu in as_completed(futs):
            h, ok, msg = fu.result()
            if ok:
                live_hosts.add(h)
                print(f"  [HOST OK]   {h:30s} ({msg})", flush=True)
            else:
                dead_hosts[h] = msg
                print(f"  [HOST DEAD] {h:30s} ({msg})", flush=True)

    for gid, _ in GENRE_META:
        (REPO_DIR / gid).mkdir(parents=True, exist_ok=True)

    host_ok = defaultdict(int)
    host_fail = defaultdict(int)
    lock = threading.Lock()
    done_cnt = 0
    ok_cnt = 0
    failed_items = []
    results = []

    def process_track(item):
        nonlocal done_cnt, ok_cnt
        tid = item["id"]
        gid = item["genre"]
        title = item["title"]
        raw_p = TMP_DIR / f"{tid}_raw.mp3"
        out_p = REPO_DIR / gid / f"{tid}.mp3"

        # Prioritize live hosts first!
        ordered_mirrors = [m for m in item["mirrors"] if urllib.parse.urlparse(m).netloc in live_hosts]
        chosen_host = ""
        last_err = "all mirrors geo-blocked from Colab"
        downloaded = False
        dur = 0.0
        ahash = ""

        for m_url in ordered_mirrors:
            host = urllib.parse.urlparse(m_url).netloc
            try:
                data = download_bytes(m_url, timeout=16)
                raw_p.write_bytes(data)
                ok, dur, ahash = transcode_clean_mp3(raw_p, out_p, title)
                raw_p.unlink(missing_ok=True)
                if ok:
                    with lock:
                        host_ok[host] += 1
                    chosen_host = host
                    downloaded = True
                    break
                else:
                    last_err = f"transcode/dur ({host})"
                    with lock:
                        host_fail[host] += 1
            except Exception as e:
                last_err = f"{host}: {str(e)[:60]}"
                with lock:
                    host_fail[host] += 1

        with lock:
            done_cnt += 1
            if downloaded:
                ok_cnt += 1
            else:
                failed_items.append({"id": tid, "title": title, "genre": gid, "mirrors": item["mirrors"], "lyrics": item.get("lyrics", ""), "err": last_err})
            if done_cnt % 20 == 0 or done_cnt == len(plan):
                print(f"  [{done_cnt:3d}/{len(plan)}] OK={ok_cnt} | SKIP/FAIL={len(failed_items)} | latest={title[:32]}", flush=True)

        if not downloaded:
            return None

        txt_rel = ""
        lyr = item.get("lyrics", "").strip()
        if lyr:
            txt_p = REPO_DIR / gid / f"{tid}.txt"
            txt_p.write_text(f"{title}\n\n{lyr}\n", encoding="utf-8")
            txt_rel = f"{gid}/{tid}.txt"

        return {
            "id": tid,
            "title": title,
            "genre": gid,
            "audio": f"{gid}/{tid}.mp3",
            "text": txt_rel,
            "size_kb": max(1, out_p.stat().st_size // 1024),
            "duration_sec": int(round(dur)),
            "_ahash": ahash,
        }

    print(f"=== 3. Downloading & optimizing MP3s (16 parallel workers) ===", flush=True)
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(process_track, it) for it in plan]
        for fu in as_completed(futs):
            res = fu.result()
            if res is not None:
                results.append(res)

    seen_hash = set()
    final_tracks = []
    dupes_removed = 0
    for tr in sorted(results, key=lambda x: (x["genre"], x["title"])):
        ah = tr.pop("_ahash")
        if ah in seen_hash:
            dupes_removed += 1
            (REPO_DIR / tr["audio"]).unlink(missing_ok=True)
            if tr["text"]:
                (REPO_DIR / tr["text"]).unlink(missing_ok=True)
            continue
        seen_hash.add(ah)
        final_tracks.append(tr)

    g_counts = defaultdict(int)
    total_kb = 0
    for tr in final_tracks:
        g_counts[tr["genre"]] += 1
        total_kb += tr["size_kb"]

    catalog = {
        "version": 1,
        "artist": "عمو پورنگ",
        "total_tracks": len(final_tracks),
        "total_mb": round(total_kb / 1024.0, 2),
        "genres": [
            {"id": gid, "title": gtitle, "count": g_counts[gid]}
            for gid, gtitle in GENRE_META if g_counts[gid] > 0
        ],
        "tracks": final_tracks,
    }
    (REPO_DIR / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")

    # Save failed report temporarily if any tracks were geo-blocked, otherwise clean tools/
    if failed_items:
        (REPO_DIR / "tools" / "colab_remaining.json").write_text(
            json.dumps(failed_items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    else:
        tools_dir = REPO_DIR / "tools"
        if tools_dir.exists():
            shutil.rmtree(tools_dir)

    print(f"\n=== SUMMARY: {len(final_tracks)} CLEAN UNIQUE TRACKS ({total_kb/1024:.1f} MB) | dupes={dupes_removed} | remaining={len(failed_items)} ===", flush=True)
    print("By genre:", dict(g_counts), flush=True)
    print("Host OK:", dict(host_ok), flush=True)
    print("Host DEAD:", dead_hosts, flush=True)

    subprocess.run(["git", "add", "-A"], cwd=REPO_DIR, check=True)
    subprocess.run(["git", "commit", "-m", f"Add {len(final_tracks)} Amoo Pourang Persian songs via Colab"], cwd=REPO_DIR, check=True)
    print("=== 4. Pushing to GitHub (AftabStudio/amoo-pourang-assets)... ===", flush=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=REPO_DIR, check=True)
    print(f"=== ALL DONE IN {time.time() - t0:.1f}s! ===", flush=True)

if __name__ == "__main__":
    main()
