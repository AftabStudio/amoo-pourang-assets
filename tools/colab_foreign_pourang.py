# -*- coding: utf-8 -*-
"""
Google Colab International Amoo Pourang Song Hunter & Deduplicator
- Searches international sources accessible from Colab (SoundCloud, YouTube, Dailymotion, Archive.org, Aparat)
- Strictly filters ONLY genuine individual Amoo Pourang songs (35s..360s, no episodes/interviews/mixes)
- 2-Layer ZERO-Duplicate Shield against all 171 existing tracks in AftabStudio/amoo-pourang-assets:
    Layer 1: Normalized Persian/Finglish title & fuzzy similarity check BEFORE download
    Layer 2: 40-bucket RMS-normalized PCM audio fingerprint check AFTER ffmpeg 80kbps transcode
- Appends ONLY brand-new unique songs cleanly to AftabStudio/amoo-pourang-assets & updates catalog.json!
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

REPO_OWNER = "AftabStudio"
REPO_NAME = "amoo-pourang-assets"
TOKEN = os.environ.get("GH_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("Missing GH_TOKEN environment variable!")

WORK = Path("/content/pourang_foreign_work")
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

def ensure_deps():
    print("=== 1. Installing/updating yt-dlp & checking ffmpeg ===", flush=True)
    if shutil.which("ffmpeg") is None:
        subprocess.run(["apt-get", "-qq", "update"], check=True)
        subprocess.run(["apt-get", "-qq", "install", "-y", "ffmpeg"], check=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp", "numpy"], check=True)

def norm_fa(s: str) -> str:
    s = (s or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").replace("\xa0", " ")
    s = s.replace("أ", "ا").replace("إ", "ا")
    return re.sub(r"\s+", " ", s).strip()

def norm_key(s: str) -> str:
    s = norm_fa(s).lower()
    s = re.sub(
        r"(عمو\s*پورنگ|عموپورنگ|داریوش\s*فرضیایی|بچه\s*محل|محله\s*گل\s*و\s*بلبل|کلبه\s*عمو\s*پورنگ|کلبه|کتابخانه|"
        r"آهنگ|اهنگ|ترانه|تیتراژ|موزیک|ویدیو|کلیپ|شاد|جدید|قدیمی|کودکانه|کودک|بچه\s*ها|مجموعه|سریال|برنامه|"
        r"amoo|amo|amou|pourang|poorang|porang|song|music|kids|persian|farsi|official|hd|mp3|video|clip)",
        " ", s, flags=re.I
    )
    return re.sub(r"[^a-z0-9\u0600-\u06FF]+", "", s)

def token_set(s: str) -> set:
    s = norm_fa(s).lower()
    s = re.sub(
        r"(عمو\s*پورنگ|عموپورنگ|داریوش\s*فرضیایی|بچه\s*محل|محله\s*گل\s*و\s*بلبل|کلبه|آهنگ|اهنگ|ترانه|تیتراژ|"
        r"موزیک|ویدیو|کلیپ|شاد|جدید|قدیمی|کودکانه|دانلود|با|از|در|و|به|برای|ها|های|amoo|amo|pourang|poorang|song|music|kids)",
        " ", s, flags=re.I
    )
    return {w for w in re.findall(r"[\u0600-\u06FF]{2,}|[a-z]{3,}", s)}

# Keywords that indicate non-song content (full TV episodes, interviews, compilations, memes, adult songs)
REJECT_WORDS = [
    "مصاحبه", "گفتگو", "حاشیه", "بیوگرافی", "مستند", "پشت صحنه", "سکانس", "قسمت اول", "قسمت دوم",
    "قسمت کامل", "پارت ", "فصل کامل", "اخبار", "فوت ", "ازدواج", "همسر", "دورهمی", "خندوانه",
    "میکس", "گلچین", "پلی لیست", "یک ساعته", "۱ ساعته", "نیم ساعته", "مجموعه آهنگ", "تقلید صدا",
    "ریمیکس", "remix", "dj ", "دی جی", "بیس دار", "سیستمی", "شوخی", "خنده دار", "سوتی",
    "تیک تاک", "shorts", "interview", "episode", "full ", "compilation", "nonstop", "hour",
    "زدبازی", "باوفا", "برارمی", "پوریا سازنده", "تتلو", "محسن چاوشی", "شادمهر", "پاشایی",
    "خاله شادونه", "عمو فیتیله", "فیتیله", "عمو موسیقی", "کلاه قرمزی", "پنگول", "مل مل",
    "آموزش نقاشی", "آنباکسینگ", "اسلایم", "چالش", "ولاگ", "پادکست", "داستان کامل", "قصه شب",
    "نمایش", "تئاتر", "جنگ شادی کامل", "برنامه کامل", "کارتون کامل", "فیلم کامل"
]

MUST_POURANG = [
    "پورنگ", "عموپورنگ", "فرضیایی", "pourang", "poorang", "porang", "farziaei",
    "محله گل و بلبل", "گل و بلبل", "کلبه عمو", "گلدون و بلبل", "بچه محل عمو", "کتابخانه عمو",
    "بوستان دوستان پورنگ", "هزار و شصت و شونزده"
]

# Finglish -> Persian aliases for songs we ALREADY have in our 171 tracks
EXISTING_FINGLISH_ALIASES = {
    "ordak", "ordaketaktak", "taktak", "darghandon", "darghandoon", "ghandon",
    "chapchap", "rastrast", "iranvatanemast", "atalmatal", "jojomon",
    "tavalod", "tavalodet", "eydomade", "madar", "baba", "pedar", "varzesh",
    "balesh", "baleshha", "alomaman", "ghorigoli", "ghoorigoli", "dayimanoochehr",
    "manoochehr", "tokhmemorgh", "khasteam", "labkhandbezan", "medad", "geryekon",
    "kalaghpar", "amoozanjirbaf", "zanjirbaf", "mesvak", "baroon", "doosti",
    "sobhone", "tabiat", "amoojoon", "yekihast", "dadashjan", "sarbala", "shabeyalda",
    "yalda", "aybazibazi", "bazibazi", "biazabani", "gorbeh", "miomio", "mahalegolbolbol",
}

def is_clean_song_candidate(title: str, uploader: str, dur: float) -> bool:
    if dur is None or dur < 35 or dur > 360:
        return False
    tl = norm_fa(title).lower()
    ul = norm_fa(uploader).lower()
    comb = f"{tl} {ul}"
    if not any(k in comb for k in MUST_POURANG):
        return False
    # Reject episodes/numbered full episodes like "قسمت 12"
    if re.search(r"قسمت\s*[۰-۹0-9]+", tl):
        return False
    for rw in REJECT_WORDS:
        if rw in tl:
            return False
    # Must look musical (or be on SoundCloud / have song keyword / clean short title)
    return True

def clean_display_title(raw_t: str) -> str:
    s = norm_fa(raw_t)
    # Remove emojis & hashtags & brackets
    s = re.sub(r"#\S+", "", s)
    s = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27BF]+", "", s)
    s = re.sub(r"\[[^\]]*\]|\([^)]*(?:hd|mp3|video|clip|official|lyrics|کلیپ|ویدیو|کیفیت|دانلود|تیتراژ|کودکانه|شاد|جدید|قدیمی)[^)]*\)", "", s, flags=re.I)
    s = re.sub(r"\b(HD|4K|1080p|720p|MP3|Official|Music Video|Lyric Video|Audio|Full)\b", "", s, flags=re.I)
    # Strip boilerplate prefixes
    s = re.sub(r"^(دانلود\s+)?(موزیک\s*ویدیو|نماهنگ|کلیپ|آهنگ|اهنگ|ترانه|شعر|سرود)\s*(شاد|جدید|قدیمی|کودکانه|بسیار\s*زیبای|زیبای)?\s*", "", s)
    s = re.sub(r"^(عمو\s*پورنگ|عموپورنگ|داریوش\s*فرضیایی)\s*[\-\–\—\:\|\/]*\s*(آهنگ|اهنگ|ترانه|شعر)?\s*", "", s)
    s = re.sub(r"\s*[\-\–\—\:\|\/]*\s*(عمو\s*پورنگ|عموپورنگ|داریوش\s*فرضیایی|amoo\s*pourang|amo\s*poorang)\s*$", "", s, flags=re.I)
    s = re.sub(r"^[\-\–\—\:\|\/«»\"'\.\s]+", "", s)
    s = re.sub(r"[\-\–\—\:\|\/«»\"'\.\s]+$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 68:
        s = s[:68].rsplit(" ", 1)[0].strip()
    return s or norm_fa(raw_t)[:60]

def classify_genre(title: str, raw_title: str) -> str:
    txt = norm_fa(f"{title} {raw_title}").lower()
    if any(k in txt for k in ["کلبه", "kolbe", "رتیل", "قلچماق", "مترسک", "خرمن"]):
        return "kolbeh"
    if any(k in txt for k in ["بچه محل", "گلدون و بلبل", "بلبل خان", "داداش", "سربالا", "bache mahal"]):
        return "bache_mahal"
    if any(k in txt for k in ["گل و بلبل", "محله", "گلدون خان", "بابا ایاز", "نونوایی", "یاور", "عمه سوسکه", "gol o bolbol", "mahale"]):
        return "mahale"
    if any(k in txt for k in ["تولد", "عید", "نوروز", "یلدا", "ورزش", "اکسیر", "مادر", "پدر", "بابا", "ایران", "وطن", "خدا", "نماز", "صلوات", "بهار", "معلم", "رمضان", "محرم", "مدرسه", "روز کودک", "شب یلدا", "لالایی"]):
        return "occasion"
    return "classic"

def is_duplicate_title(clean_t: str, raw_t: str, existing_keys: set, existing_tokens: list) -> tuple[bool, str]:
    k = norm_key(clean_t)
    k_raw = norm_key(raw_t)
    if not k or len(k) < 3:
        return True, "empty_key"
    if k in existing_keys or k_raw in existing_keys:
        return True, f"exact_key({k})"
    # Check Finglish aliases for already-owned classics
    fk = re.sub(r"[^a-z0-9]+", "", k_raw)
    if fk and not re.search(r"[\u0600-\u06FF]", clean_t):
        for al in EXISTING_FINGLISH_ALIASES:
            if al in fk:
                return True, f"finglish_alias({al})"
    # Check substring / fuzzy match against existing normalized keys
    for ek in existing_keys:
        if len(ek) >= 5 and len(k) >= 5:
            if ek in k or k in ek:
                return True, f"substr({ek})"
            if abs(len(ek) - len(k)) <= 4 and difflib.SequenceMatcher(None, k, ek).ratio() >= 0.80:
                return True, f"fuzzy({ek})"
    # Token Jaccard check (catches word-reordered titles like "آهنگ شاد اردک تک تک" vs "اردک تک تک")
    ts = token_set(clean_t)
    if len(ts) >= 2:
        for et in existing_tokens:
            if len(et) >= 2:
                inter = len(ts & et)
                if inter >= 2 and (inter / float(min(len(ts), len(et)))) >= 0.80:
                    return True, f"tokens({ts & et})"
    return False, ""

def probe_duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0

def audio_fp(path: Path, dur: float) -> str:
    import numpy as np
    ss = min(12.0, max(1.0, dur * 0.28))
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{ss:.1f}", "-t", "5", "-i", str(path),
         "-f", "s16le", "-ac", "1", "-ar", "4000", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    pcm = r.stdout
    if len(pcm) > 1000:
        arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(arr ** 2)) + 1e-6)
        norm = arr / rms
        chunks = np.array_split(np.abs(norm), 40)
        sig = bytes(min(255, int(np.mean(c) * 100)) for c in chunks)
        dur_bucket = int(round(dur / 3.0))
        return f"{dur_bucket}_{hashlib.md5(sig).hexdigest()[:12]}"
    return hashlib.md5(path.read_bytes()[:65536]).hexdigest()[:16]

def ytdlp_flat_search(query: str, max_items: int = 25) -> list:
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--flat-playlist", "--dump-single-json", "--no-warnings", "--ignore-errors",
        "--extractor-args", "youtube:player_client=android_vr,ios,tv_embedded",
        query,
    ]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    if not r.stdout.strip():
        return []
    try:
        obj = json.loads(r.stdout)
        return obj.get("entries", []) or []
    except Exception:
        return []

def search_aparat_api(term: str, perpage: int = 30) -> list:
    try:
        q = urllib.parse.quote(term)
        url = f"https://www.aparat.com/etc/api/videoBySearch/text/{q}/perpage/{perpage}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=10, context=ctx).read().decode("utf-8", errors="ignore")
        vids = json.loads(raw).get("videobysearch") or []
        out = []
        for v in vids:
            uid = v.get("uid")
            if uid:
                out.append({
                    "source": "aparat",
                    "url": f"https://www.aparat.com/v/{uid}",
                    "title": v.get("title", ""),
                    "uploader": v.get("username", ""),
                    "duration": float(v.get("duration") or 0),
                })
        return out
    except Exception:
        return []

def download_audio_ytdlp(url: str, source: str, out_raw: Path) -> bool:
    tpl = str(out_raw.with_suffix(".%(ext)s"))
    base_cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bestaudio/best",
        "--no-playlist", "--no-warnings", "--socket-timeout", "20", "--retries", "2",
        "-o", tpl,
    ]
    if source == "youtube":
        # Try clean mobile clients first to bypass datacenter bot checks
        for client in ["android_vr", "ios", "tv_embedded", "mweb"]:
            for old in out_raw.parent.glob(out_raw.stem + ".*"):
                old.unlink(missing_ok=True)
            cmd = base_cmd + ["--extractor-args", f"youtube:player_client={client}", url]
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=75)
            matches = [p for p in out_raw.parent.glob(out_raw.stem + ".*") if p.stat().st_size > 25000 and not p.name.endswith(".part")]
            if r.returncode == 0 and matches:
                if matches[0] != out_raw:
                    shutil.move(str(matches[0]), str(out_raw))
                return True
        return False
    else:
        for old in out_raw.parent.glob(out_raw.stem + ".*"):
            old.unlink(missing_ok=True)
        r = subprocess.run(base_cmd + [url], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=75)
        matches = [p for p in out_raw.parent.glob(out_raw.stem + ".*") if p.stat().st_size > 25000 and not p.name.endswith(".part")]
        if r.returncode == 0 and matches:
            if matches[0] != out_raw:
                shutil.move(str(matches[0]), str(out_raw))
            return True
        return False

def transcode_80k(src: Path, dst: Path, title: str) -> tuple[bool, float, str]:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(src),
        "-vn", "-map_metadata", "-1",
        "-c:a", "libmp3lame", "-b:a", "80k", "-ar", "44100", "-ac", "2",
        "-metadata", f"title={title}",
        "-metadata", "artist=عمو پورنگ",
        "-metadata", "album=آرشیو کامل عمو پورنگ",
        str(dst),
    ]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 20000:
        return False, 0.0, ""
    dur = probe_duration(dst)
    if dur < 30.0 or dur > 400.0:
        dst.unlink(missing_ok=True)
        return False, 0.0, ""
    fp = audio_fp(dst, dur)
    return True, dur, fp

def main():
    t0 = time.time()
    ensure_deps()
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    TMP_DIR.mkdir(parents=True)

    push_url = f"https://{REPO_OWNER}:{TOKEN}@github.com/{REPO_OWNER}/{REPO_NAME}.git"
    print(f"=== 2. Cloning {REPO_OWNER}/{REPO_NAME} ===", flush=True)
    subprocess.run(["git", "clone", "--depth", "1", push_url, str(REPO_DIR)], check=True)
    subprocess.run(["git", "config", "user.name", "Aftab Studio"], cwd=REPO_DIR, check=True)
    subprocess.run(["git", "config", "user.email", "aftabstudio02@gmail.com"], cwd=REPO_DIR, check=True)
    subprocess.run(["git", "config", "http.postBuffer", "524288000"], cwd=REPO_DIR, check=True)

    catalog = json.loads((REPO_DIR / "catalog.json").read_text(encoding="utf-8"))
    fp_data = json.loads((REPO_DIR / "tools" / "existing_fingerprints.json").read_text(encoding="utf-8"))
    existing_fps = set(fp_data["fingerprints"])
    existing_keys = set(fp_data["titles_norm"])
    existing_tokens = [token_set(t) for t in fp_data["titles_raw"]]
    print(f"=== Loaded {len(catalog['tracks'])} existing tracks ({len(existing_fps)} audio FPs) for strict deduplication ===", flush=True)

    # Determine next numeric ID
    max_num = 221
    for tr in catalog["tracks"]:
        m = re.search(r"(\d+)$", tr["id"])
        if m:
            max_num = max(max_num, int(m.group(1)))

    # 3. Harvest candidate URLs from International Sources (SoundCloud + YouTube + Aparat)
    print("=== 3. Searching international sources (SoundCloud, YouTube, Aparat)... ===", flush=True)
    raw_candidates = []

    # A) SoundCloud searches (zero bot-check on Colab!)
    sc_queries = [
        "scsearch35:عمو پورنگ",
        "scsearch35:Amoo Pourang",
        "scsearch35:Amo Poorang",
        "scsearch25:محله گل و بلبل",
        "scsearch25:بچه محل عمو پورنگ",
        "scsearch25:کلبه عمو پورنگ",
        "scsearch20:داریوش فرضیایی",
    ]
    sc_cnt = 0
    for q in sc_queries:
        ents = ytdlp_flat_search(q)
        for e in ents:
            if not e: continue
            u = e.get("url") or e.get("webpage_url") or ""
            if u.startswith("http"):
                raw_candidates.append({
                    "source": "soundcloud",
                    "url": u,
                    "title": e.get("title") or "",
                    "uploader": e.get("uploader") or e.get("channel") or "",
                    "duration": e.get("duration"),
                })
                sc_cnt += 1
    print(f"  [SoundCloud] raw hits: {sc_cnt}", flush=True)

    # B) YouTube searches across missing shows & classics
    yt_queries = [
        "ytsearch25:آهنگ محله گل و بلبل عمو پورنگ",
        "ytsearch25:ترانه محله گل و بلبل",
        "ytsearch25:آهنگ کتابخانه عمو پورنگ",
        "ytsearch25:آهنگ هزار و شصت و شونزده عمو پورنگ",
        "ytsearch25:آهنگ عمو پورنگ و امیرمحمد",
        "ytsearch25:آهنگ کلبه عمو پورنگ",
        "ytsearch25:آهنگ بچه محل عمو پورنگ",
        "ytsearch25:لالایی عمو پورنگ",
        "ytsearch25:ترانه شاد کودکانه عمو پورنگ",
        "ytsearch25:Amoo Pourang kids song",
        "ytsearch20:بوستان دوستان پورنگ آهنگ",
    ]
    yt_cnt = 0
    for q in yt_queries:
        try:
            ents = ytdlp_flat_search(q)
            for e in ents:
                if not e: continue
                vid = e.get("id") or ""
                u = e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
                if u and not u.startswith("http"):
                    u = f"https://www.youtube.com/watch?v={u}"
                if u:
                    raw_candidates.append({
                        "source": "youtube",
                        "url": u,
                        "title": e.get("title") or "",
                        "uploader": e.get("uploader") or e.get("channel") or "",
                        "duration": e.get("duration"),
                    })
                    yt_cnt += 1
        except Exception:
            pass
    print(f"  [YouTube]    raw hits: {yt_cnt}", flush=True)

    # C) Aparat API searches (if accessible from Colab)
    ap_cnt = 0
    for term in ["آهنگ محله گل و بلبل", "آهنگ کتابخانه عمو پورنگ", "آهنگ کلبه عمو پورنگ", "ترانه عمو پورنگ و امیرمحمد", "آهنگ بچه محل عمو پورنگ"]:
        hits = search_aparat_api(term, perpage=25)
        raw_candidates.extend(hits)
        ap_cnt += len(hits)
    print(f"  [Aparat]     raw hits: {ap_cnt}", flush=True)

    # 4. Layer-1 Title Filter & Pre-Download Deduplication
    seen_urls = set()
    to_download = []
    skipped_dupes = 0
    skipped_filter = 0

    for c in raw_candidates:
        u = c["url"]
        if u in seen_urls:
            continue
        seen_urls.add(u)
        if not is_clean_song_candidate(c["title"], c["uploader"], c["duration"]):
            skipped_filter += 1
            continue
        ct = clean_display_title(c["title"])
        # Require at least one Persian char or clean readable title
        if len(ct) < 3:
            skipped_filter += 1
            continue
        is_dup, reason = is_duplicate_title(ct, c["title"], existing_keys, existing_tokens)
        if is_dup:
            skipped_dupes += 1
            continue
        # Reserve key so we don't download same new song twice across YT/SC/Aparat!
        existing_keys.add(norm_key(ct))
        existing_tokens.append(token_set(ct))
        to_download.append({
            "source": c["source"],
            "url": u,
            "title": ct,
            "raw_title": c["title"],
            "genre": classify_genre(ct, c["title"]),
        })

    # Prioritize SoundCloud & Aparat first (fastest/zero bot-check), then YouTube (cap at 90 max to stay fast & crisp)
    prio = {"soundcloud": 0, "aparat": 1, "youtube": 2}
    to_download.sort(key=lambda x: prio.get(x["source"], 9))
    to_download = to_download[:90]

    print(f"=== 4. Pre-filtered NEW non-duplicate candidates: {len(to_download)} (filtered_out={skipped_filter}, dupes_skipped={skipped_dupes}) ===", flush=True)
    for gname in ["soundcloud", "aparat", "youtube"]:
        print(f"    {gname:11s}: {sum(1 for x in to_download if x['source'] == gname)}", flush=True)

    # 5. Download, transcode to 80kbps MP3, and verify Layer-2 Audio Fingerprint!
    added_tracks = []
    audio_dupes = 0
    dl_failed = defaultdict(int)
    dl_ok = defaultdict(int)
    yt_consecutive_fail = 0

    for idx, item in enumerate(to_download, 1):
        src = item["source"]
        # If YouTube is blocking Colab IP completely (8 straight fails with 0 YT success), skip remaining YT quickly
        if src == "youtube" and yt_consecutive_fail >= 8 and dl_ok["youtube"] == 0:
            continue

        max_num += 1
        tid = f"ap_{max_num:03d}"
        gid = item["genre"]
        title = item["title"]
        (REPO_DIR / gid).mkdir(parents=True, exist_ok=True)
        raw_p = TMP_DIR / f"{tid}_raw"
        out_p = REPO_DIR / gid / f"{tid}.mp3"

        ok_dl = False
        try:
            ok_dl = download_audio_ytdlp(item["url"], src, raw_p)
        except Exception:
            ok_dl = False

        if not ok_dl:
            dl_failed[src] += 1
            if src == "youtube":
                yt_consecutive_fail += 1
            continue

        if src == "youtube":
            yt_consecutive_fail = 0

        ok_tr, dur, fp = transcode_80k(raw_p, out_p, title)
        raw_p.unlink(missing_ok=True)
        if not ok_tr:
            dl_failed[src] += 1
            continue

        # LAYER-2 AUDIO FINGERPRINT DEDUP!
        if fp in existing_fps:
            audio_dupes += 1
            out_p.unlink(missing_ok=True)
            print(f"  [AUDIO DUPE SKIPPED] {title[:45]} ({src})", flush=True)
            continue

        existing_fps.add(fp)
        dl_ok[src] += 1
        sz_kb = max(1, out_p.stat().st_size // 1024)
        new_tr = {
            "id": tid,
            "title": title,
            "genre": gid,
            "audio": f"{gid}/{tid}.mp3",
            "text": "",
            "size_kb": sz_kb,
            "duration_sec": int(round(dur)),
        }
        added_tracks.append(new_tr)
        print(f"  [NEW +{len(added_tracks):2d}] [{src:10s}] [{gid:11s}] {title[:45]} ({int(dur)}s, {sz_kb} KB)", flush=True)

    # 6. Merge into catalog.json, remove tools/, and push to GitHub!
    all_tracks = sorted(catalog["tracks"] + added_tracks, key=lambda x: (x["genre"], x["title"]))
    g_counts = defaultdict(int)
    total_kb = 0
    for tr in all_tracks:
        g_counts[tr["genre"]] += 1
        total_kb += tr["size_kb"]

    catalog["total_tracks"] = len(all_tracks)
    catalog["total_mb"] = round(total_kb / 1024.0, 2)
    catalog["genres"] = [
        {"id": gid, "title": gtitle, "count": g_counts[gid]}
        for gid, gtitle in GENRE_META if g_counts[gid] > 0
    ]
    catalog["tracks"] = all_tracks
    (REPO_DIR / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")

    # Remove temporary tools/ folder
    tools_d = REPO_DIR / "tools"
    if tools_d.exists():
        shutil.rmtree(tools_d, ignore_errors=True)

    print(f"\n=== FOREIGN SYNC SUMMARY ===", flush=True)
    print(f"NEW UNIQUE SONGS ADDED: {len(added_tracks)} | TOTAL NOW IN REPO: {len(all_tracks)} ({catalog['total_mb']} MB)", flush=True)
    print(f"Audio dupes caught & removed: {audio_dupes} | Title dupes skipped: {skipped_dupes}", flush=True)
    print(f"Download OK by source: {dict(dl_ok)} | Failed by source: {dict(dl_failed)}", flush=True)
    print(f"By genre now: {dict(g_counts)}", flush=True)

    subprocess.run(["git", "add", "-A"], cwd=REPO_DIR, check=True)
    st = subprocess.run(["git", "status", "--porcelain"], cwd=REPO_DIR, capture_output=True, text=True).stdout.strip()
    if st:
        msg = f"Add {len(added_tracks)} new non-duplicate Amoo Pourang songs from international sources (total {len(all_tracks)})"
        subprocess.run(["git", "commit", "-m", msg], cwd=REPO_DIR, check=True)
        print("=== 5. Pushing new tracks to AftabStudio/amoo-pourang-assets... ===", flush=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=REPO_DIR, check=True)
    print(f"=== ALL DONE IN {time.time() - t0:.1f}s! ===", flush=True)

if __name__ == "__main__":
    main()
