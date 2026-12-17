"""Secret Santa 'Instant' auto-poster (v2: human-style templates, live-feed data).

Env:  SS_USER, SS_PASS   login (GitHub secrets)
      SS_SELF            display name on the site (default Sapareshan)
      DRY_RUN=1          build the image, never submit
      PW_CHANNEL=chrome  use installed Chrome instead of bundled Chromium (local testing)
      FORCE_STYLE=...    testing only: event|bigtext|bubbles|scene|wall|vs|mass
      CF_ACCOUNT_ID, CF_API_TOKEN   Cloudflare Workers AI (free) for scene backdrops
Flags: --demo  no login; public feed + stand-in photos from ./study (dry run only)
"""
import base64, datetime as dt, glob, io, json, os, random, re, sys, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup

BASE = "https://ss2026.dsignzmedia.com"
HERE = Path(__file__).parent
OUT = HERE / "out"
STATE = HERE / "state.json"
SELF = os.environ.get("SS_SELF", "Sapareshan")
DEMO = "--demo" in sys.argv
DRY = DEMO or os.environ.get("DRY_RUN") == "1"
MAX_WAIT = 25 * 60
LEADERS = ("dinesh", "selva", "veera")          # respectful hero posts only
PILLARS = ("mari", "mani", "madhu", "ashwin")   # hero / data cards only, no roasts
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
WEIGHTS = {"event": 4, "bigtext": 3, "bubbles": 3, "scene": 2.5, "mass": 1.5, "wall": 1.5, "vs": 1, "reply": 3, "star": 1.5}
RAW_ONLY = True   # Dinesh notice: only original, unedited photos. No AI, no overlays, no memes.
SKIP = set()   # families that failed in this run; plan() avoids them on retry
COOLDOWN = {"wall": 6, "vs": 8, "scene": 2, "star": 8}                  # min posts between repeats


def log(*a):
    print(*a, flush=True)


def tier(name):
    n = name.lower()
    return "leader" if n.startswith(LEADERS) else "pillar" if n.startswith(PILLARS) else "other"


def slot_now():
    h = dt.datetime.now(IST)
    t = h.hour + h.minute / 60
    return ("morning" if t < 11 else "tea" if t < 12.5 else "lunch" if t < 14.5
            else "any" if t < 16 else "tea" if t < 17.5 else "evening")


# ---------- site access ----------
def login(s):
    r = s.get(BASE + "/login.php", timeout=30)
    tok = BeautifulSoup(r.text, "html.parser").find("input", {"name": "_csrf"})["value"]
    r = s.post(BASE + "/login.php", timeout=30, data={
        "_csrf": tok, "emp_code": os.environ["SS_USER"], "pin": os.environ["SS_PASS"]})
    if "login.php" in s.get(BASE + "/home.php", timeout=30).url:
        msg = BeautifulSoup(r.text, "html.parser").select_one(".alert,.error,.err,[role=alert]")
        raise SystemExit("LOGIN FAILED: " + (msg.get_text(" ", strip=True) if msg else "unknown"))


def get_home(s):
    r = s.get(BASE + "/home.php", timeout=30)
    return BeautifulSoup(r.text, "html.parser"), r.url


def slot_open(s):
    soup, _ = get_home(s)
    card = soup.select_one("#instantCard")
    until = int(card["data-instant-until"]) if card and card.get("data-instant-until") else 0
    locked = "unlocks in" in (card.get_text(" ") if card else "")
    return bool(soup.select_one("form#instantForm")) and not locked and until <= time.time()


def gate():
    """Cheap check used by the 5-minute schedule: is the posting slot open right now?"""
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (ss-poster)"
    login(s)
    import datetime as _d
    ist = _d.datetime.utcnow() + _d.timedelta(hours=5, minutes=30)
    office = True  # 24-hour posting
    manual = os.environ.get("EVENT_NAME") == "workflow_dispatch"
    ready = (office or manual) and slot_open(s) or os.environ.get("DRY_RUN") == "1"
    log("slot open:", ready)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write(f"ready={'true' if ready else 'false'}\n")


def wait_for_slot(s):
    while True:
        soup, _ = get_home(s)
        card = soup.select_one("#instantCard")
        until = int(card["data-instant-until"]) if card and card.get("data-instant-until") else 0
        locked = "unlocks in" in (card.get_text(" ") if card else "")
        if not locked and until <= time.time():
            return
        wait = until - time.time() + 20
        if wait > MAX_WAIT:
            log(f"Slot locked for {int(wait // 60)} more min - skipping quietly.")
            sys.exit(0)
        log(f"Slot locked; sleeping {int(wait)}s")
        time.sleep(max(wait, 5))


def age_minutes(txt):
    m = re.search(r"(\d+)\s*(min|h|d)", txt)
    if not m:
        return 0 if "now" in txt else 99999
    return int(m.group(1)) * {"min": 1, "h": 60, "d": 1440}[m.group(2)]


def read_feed(s):
    soup = BeautifulSoup(s.get(BASE + "/index.php", timeout=30).text, "html.parser")
    posts, avatars = [], {}
    for f in soup.select("figure.instant"):
        by = f.select_one(".instant-by")
        name = by.select_one("b").get_text(strip=True)
        capel = f.select_one(".instant-cap")
        im = f.select_one("img")
        votes = sum(int(v.get_text(strip=True)) for v in f.select(".vote-n") if v.get_text(strip=True).isdigit())
        posts.append({"name": name, "caption": capel.get_text(strip=True) if capel else "",
                      "age": age_minutes(by.select("span")[-1].get_text(" ", strip=True)),
                      "id": f.get("data-instant-id"), "img": im.get("src") if im else None, "votes": votes})
        av = by.select_one(".avatar")
        m = re.search(r"url\(['\"]?([^'\")]+)", av.get("style", "")) if av else None
        if m and name not in avatars:
            avatars[name] = m.group(1).replace("&amp;", "&")
    return posts, avatars


def fetch_post_image(s, url):
    r = s.get(url, timeout=30)
    r.raise_for_status()
    mime = r.headers.get("content-type", "image/jpeg").split(";")[0]
    if not mime.startswith("image/"):
        raise RuntimeError("post image not an image")
    return f"data:{mime};base64,{base64.b64encode(r.content).decode()}"


BAD = re.compile(r"(?i)(idiot|stupid|fool|ugly|fat|die|kill|sex|http|www\.|@|பைத்தியம்|முட்டாள்|லூசு|குண்டு|கருப்பு)")


def ai_line(tg, tier_name):
    """Optional free AI one-liner about the post (Cloudflare Workers AI). Off unless AI_REPLY=1 and CF creds exist."""
    if os.environ.get("AI_REPLY") != "1" or not have_cf() or tier_name == "respect":
        return None
    try:
        hdr = {"Authorization": "Bearer " + os.environ["CF_API_TOKEN"]}
        base = f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT_ID']}/ai/run/"
        prompt = (f"Colleague {tg['name']} posted a photo with caption '{tg['caption']}' on an office feed. "
                  "Write ONE short, warm, funny reaction in Tamil (Tamil script, max 8 words, one emoji). "
                  "Never mock looks, family, health or private life. Output only the line.")
        r = requests.post(base + "@cf/meta/llama-3.1-8b-instruct", headers=hdr, timeout=40,
                          json={"messages": [{"role": "user", "content": prompt}], "max_tokens": 40})
        txt = " ".join(r.json()["result"]["response"].strip().strip('"').split())
        if 6 <= len(txt) <= 60 and not BAD.search(txt) and re.search(r"[\u0B80-\u0BFF]", txt):
            return txt
    except Exception as e:
        log("ai_line skipped:", type(e).__name__)
    return None


def fetch_avatar(s, ref):
    if DEMO:
        data, mime = Path(ref).read_bytes(), "image/jpeg"
    else:
        r = s.get(requests.compat.urljoin(BASE + "/", ref), timeout=30)
        r.raise_for_status()
        data, mime = r.content, r.headers.get("content-type", "image/jpeg").split(";")[0]
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


# ---------- event album (tagged photos of site people) ----------
LEADERS_FULL = ("dinesh chid", "selvakumar d", "veera")
PILLARS_FULL = ("marimuthu", "manikandan", "madhusudhan", "ashwin")


def tier_full(name):
    n = name.lower()
    return "leader" if n.startswith(LEADERS_FULL) else "pillar" if n.startswith(PILLARS_FULL) else "other"


def event_photos():
    """Album photos that YOU tagged (album_tags.json) with exactly one site person."""
    tf, uf = HERE / "album_tags.json", HERE / "album_url.txt"
    if not (tf.exists() and uf.exists()):
        return []
    tags = json.loads(tf.read_text(encoding="utf-8")).get("tags", {})
    if not tags and not (RAW_ONLY and json.loads(tf.read_text(encoding="utf-8")).get("extra")):
        return []
    html = ""
    for link in [l.strip() for l in uf.read_text().splitlines() if l.strip()]:
        try:
            html += requests.get(link, headers={"User-Agent": "Mozilla/5.0"}, timeout=60).text
        except Exception as e:
            log("album fetch failed:", type(e).__name__)
    if not html:
        return []
    urls = {}
    for u, w, h in re.findall(r'\["(https://lh3\.googleusercontent\.com/pw/[^"]+)",(\d+),(\d+)', html):
        urls.setdefault(u.rsplit("/", 1)[-1][-32:], u)
    cats = json.loads(tf.read_text(encoding="utf-8")).get("cat", {})
    out = [{"id": i, "url": urls[i], "person": t[0], "cat": cats.get(i)} for i, t in tags.items() if i in urls and len(t) == 1]
    if RAW_ONLY:   # untagged photos you approved: posted with generic captions, no names
        extra = json.loads(tf.read_text(encoding="utf-8")).get("extra", [])
        out += [{"id": i, "url": urls[i], "person": None, "cat": cats.get(i)} for i in extra if i in urls]
        # encrypted personal photos shipped in the repo (key lives only in the PHOTO_KEY secret)
        pdir = HERE / "private_photos"
        if os.environ.get("PHOTO_KEY") and (pdir / "index.json").exists():
            idx = json.loads((pdir / "index.json").read_text(encoding="utf-8"))
            out += [{"id": i, "url": None, "local": str(pdir / f"{i}.enc"), "person": None, "cat": c} for i, c in idx.items()]
    return out


def fetch_album_photo(url):
    r = requests.get(url + "=w1200", timeout=60)
    r.raise_for_status()
    return "data:image/jpeg;base64," + base64.b64encode(r.content).decode()


# ---------- AI scene helpers ----------
def have_cf():
    return bool(os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN"))


def backdrop(prompt):
    """Free text-to-image backdrop (Cloudflare Workers AI, FLUX schnell). Returns data URL or None."""
    if DEMO and os.environ.get("DEMO_BACKDROP"):
        return "data:image/jpeg;base64," + base64.b64encode(Path(os.environ["DEMO_BACKDROP"]).read_bytes()).decode()
    if not have_cf():
        return None
    acc, tok = os.environ["CF_ACCOUNT_ID"], os.environ["CF_API_TOKEN"]
    try:
        r = requests.post(
            f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/@cf/black-forest-labs/flux-1-schnell",
            headers={"Authorization": f"Bearer {tok}"}, json={"prompt": prompt, "steps": 6}, timeout=120)
        r.raise_for_status()
        return "data:image/jpeg;base64," + r.json()["result"]["image"]
    except Exception as e:
        log("backdrop failed:", type(e).__name__, str(e)[:120])
        return None


def cutout(data_url):
    """Remove the photo background with rembg (people segmentation). None -> caller falls back to a soft oval."""
    try:
        from rembg import remove, new_session
        from PIL import Image
        raw = base64.b64decode(data_url.split(",", 1)[1])
        out = remove(raw, session=new_session("u2net_human_seg"))
        im = Image.open(io.BytesIO(out)).convert("RGBA")
        box = im.getchannel("A").point(lambda a: 255 if a > 24 else 0).getbbox()
        if not box or (box[2] - box[0]) * (box[3] - box[1]) < 0.15 * im.width * im.height:
            return None
        buf = io.BytesIO()
        im.crop(box).save(buf, "PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception as e:
        log("cutout unavailable:", type(e).__name__)
        return None


# ---------- state (recent families / people) ----------
def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"recent": []}


def save_state(st, family, people, caption, photo=None):
    st["recent"] = ([{"family": family, "people": people, "caption": caption, "photo": photo}] + st["recent"])[:400]
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- planning ----------
def leaderboard(posts, avatars):
    recent = [p for p in posts if p["age"] <= 1440]
    pool, label = (recent, "TODAY") if len({p["name"] for p in recent}) >= 3 else (posts, "RECENT")
    counts = {}
    for p in pool:
        counts[p["name"]] = counts.get(p["name"], 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    return [{"name": n, "count": c} for n, c in ranked if n in avatars], label


def when_ok(item, slot):
    w = item.get("when", ["any"])
    return "any" in w or slot in w


def plan(posts, avatars, data, state, ev=()):
    own = [p["caption"] for p in posts if p["name"].lower() == SELF.lower()]
    fs = os.environ.get("FORCE_STYLE")
    if not fs and "speech" not in SKIP and not RAW_ONLY:
        for q in data["queue"]:
            if q["caption"] not in own and q["person"] in avatars:
                return {"family": "speech", "people": [q["person"]], "tpl": q, "caption": q["caption"]}
    recent = state["recent"]
    if RAW_ONLY:
        # never repeat a photo until every photo in the pool has been used once
        used = {r.get("photo") for r in recent}
        lp = {p for r in recent[:4] for p in r["people"]}
        cands = [x for x in ev if x["id"] not in used]
        if not cands:   # whole pool used: start a new round, skipping the most recent half
            used = {r.get("photo") for r in recent[:max(1, len(ev) // 2)]}
            cands = [x for x in ev if x["id"] not in used]
        cands = [x for x in cands if x["person"] not in lp] or cands
        if not cands:
            return None
        ph = random.choice(cands)
        short = ph["person"].split()[0] if ph["person"] else ""
        if ph.get("cat") and data.get("cat", {}).get(ph["cat"]):
            pool = data["cat"][ph["cat"]]   # caption written to match what the photo shows
        elif ph["person"]:
            pool = data["raw"][{"other": "fun", "pillar": "hero", "leader": "respect"}[tier_full(ph["person"])]]
        else:
            pool = data["raw"]["group"]
        cap = random.choice([x for x in pool if x.replace("{n}", short) not in own] or pool).replace("{n}", short)
        return {"family": "event", "people": [ph["person"]] if ph["person"] else [], "tpl": {"kind": "raw"},
                "photo": ph, "caption": cap, "raw": True}
    last_fams = [r["family"] for r in recent[:3]]
    last_people = {p for r in recent[:5] for p in r["people"]}
    since = {f: next((i for i, r in enumerate(recent) if r["family"] == f), 99) for f in WEIGHTS}
    board, label = leaderboard(posts, avatars)
    slot = slot_now()
    pool = [n for n in avatars if n.lower() != SELF.lower()]
    others = [n for n in pool if tier(n) == "other"]

    used_ids = {r.get("photo") for r in recent[:40]}
    fresh_posts = [p for p in posts if p.get("id") and p.get("img") and p["name"].lower() != SELF.lower()
                   and f"i{p['id']}" not in used_ids and p["name"] in avatars]
    replies = [p for p in fresh_posts if p["age"] <= 120]
    stars = sorted([p for p in fresh_posts if p["age"] <= 360 and p["votes"] >= 3], key=lambda p: -p["votes"])
    if DEMO:   # demo feed is old; relax freshness so the styles can be previewed
        replies = fresh_posts
        stars = sorted(fresh_posts, key=lambda p: -p["votes"])
    fams = {}
    for f, w in WEIGHTS.items():
        if f in SKIP:
            continue
        if f == "reply" and not replies:
            continue
        if f == "star" and not stars:
            continue
        if f in last_fams or since[f] < COOLDOWN.get(f, 0):
            continue
        if f == "wall" and len(board) < 3:
            continue
        if f == "vs" and len(board) < 2:
            continue
        if f in ("bigtext", "bubbles") and not others:
            continue
        if f == "event" and not [x for x in ev if x["id"] not in {r.get("photo") for r in recent[:30]}]:
            continue
        if f == "scene" and not (have_cf() or (DEMO and os.environ.get("DEMO_BACKDROP"))):
            continue
        fams[f] = w
    if fs:
        fams = {fs: 1}
    if not fams:
        fams = {"bigtext": 1}
    fam = random.choices(list(fams), weights=list(fams.values()))[0]

    if fam == "reply":
        tg = replies[0]
        pool_name = {"other": "fun", "pillar": "hero", "leader": "respect"}[tier(tg["name"])]
        t = random.choice(data["reply"][pool_name])
        short = tg["name"].split()[0]
        line = t["line"].replace("{n}", short)
        ai = ai_line(tg, pool_name)
        return {"family": "reply", "people": [tg["name"]], "tpl": t, "target": tg, "photo": {"id": f"i{tg['id']}"},
                "caption": t["caption"].replace("{n}", short), "line": ai or line,
                "badge": f"↩ Reply to {short}", "stamp": "THUG LIFE 😎" if pool_name != "respect" else "RESPECT 🙏"}
    if fam == "star":
        tg = stars[0]
        t = random.choice(data["star"])
        short = tg["name"].split()[0]
        return {"family": "star", "people": [tg["name"]], "tpl": t, "target": tg, "photo": {"id": f"i{tg['id']}"},
                "caption": t["caption"].replace("{n}", short),
                "line": t["line"].replace("{n}", short).replace("{v}", str(tg["votes"])),
                "badge": "INSTANT OF THE HOUR 🏆", "stamp": f"{tg['votes']} ❤️"}
    cnt = {}
    for q in posts:
        cnt[q["name"]] = cnt.get(q["name"], 0) + 1

    def claims(t):   # lines that talk about posting Instants must only go on people who actually post them
        return bool(re.search(r"instant|leaderboard", json.dumps({k: v for k, v in t.items() if k != "when"},
                                                                  ensure_ascii=False), re.I))

    if fam in ("bigtext", "bubbles"):
        fresh = [n for n in others if n not in last_people] or others
        p = random.choice(fresh)
        tpls = [t for t in data[fam] if when_ok(t, slot) and t["caption"] not in own] or data[fam]
        if cnt.get(p, 0) < 1:
            tpls = [t for t in tpls if not claims(t)] or [t for t in data[fam] if not claims(t)]
        spec_t = [t for t in tpls if slot in t.get("when", [])]   # prefer time-of-day fits
        t = random.choice(spec_t if spec_t and random.random() < 0.7 else tpls)
        return {"family": fam, "people": [p], "tpl": t, "caption": t["caption"].replace("{n}", p)}
    if fam == "event":
        used = {r.get("photo") for r in recent[:30]}
        cands = [x for x in ev if x["id"] not in used]
        recent_p = {p for r in recent[:5] for p in r["people"]}
        cands = [x for x in cands if x["person"] not in recent_p] or cands
        ph = random.choice(cands)
        pool_name = {"other": "fun", "pillar": "hero", "leader": "respect"}[tier_full(ph["person"])]
        t = random.choice(data["event"][pool_name])
        short = ph["person"].split()[0]
        return {"family": "event", "people": [ph["person"]], "tpl": t, "photo": ph,
                "caption": t["caption"].replace("{n}", short)}
    if fam == "scene":
        fresh = [n for n in pool if n not in last_people] or pool
        p = random.choice(fresh)
        tpls = [t for t in data["scene"] if when_ok(t, slot) and t["caption"] not in own] or data["scene"]
        spec_t = [t for t in tpls if slot in t.get("when", [])]
        t = random.choice(spec_t if spec_t and random.random() < 0.6 else tpls)
        return {"family": fam, "people": [p], "tpl": t, "caption": t["caption"]}
    if fam == "mass":
        fresh = [n for n in pool if n not in last_people] or pool
        p = random.choice(fresh)
        ok = [t for t in data["mass"] if cnt.get(p, 0) >= 2 or not t.get("needs_posts")]
        t = random.choice(ok)
        return {"family": fam, "people": [p], "tpl": t, "caption": t["caption"].format(n=p)}
    if fam == "wall":
        t = random.choice(data["wall"])
        a = board[0]["name"]
        return {"family": fam, "people": [x["name"] for x in board[:6]], "tpl": t, "board": board[:6],
                "label": label, "caption": t["caption"].format(a=a), "note": t["note"].format(a=a)}
    # vs: prefer the running Kali vs Mari fight
    by = {x["name"].lower(): x for x in board}
    k = next((x for n, x in by.items() if n.startswith("kali")), None)
    m = next((x for n, x in by.items() if n.startswith("mari")), None)
    pair = [k, m] if k and m else board[:2]
    t = random.choice(data["vs"])
    note = "சம பலம்! Tie ஆயிடுச்சு 😂🔥" if pair[0]["count"] == pair[1]["count"] else t["note"]
    return {"family": "vs", "people": [pair[0]["name"], pair[1]["name"]], "tpl": t, "pair": pair,
            "caption": t["caption"].format(a=pair[0]["name"], b=pair[1]["name"]), "note": note}


def build_spec(c, imgs):
    fam, t = c["family"], c["tpl"]
    spec = {"style": fam, "name": c["people"][0], "imgs": imgs, "seed": random.randint(1, 10**6)}
    if fam == "event":
        # Overlays that float over the picture could cover faces, so event photos only get a bottom subtitle.
        k = t["kind"]
        spec["name"] = c["people"][0].split()[0]
        if k == "plain":
            spec["style"] = "plain"
        else:
            if k == "subtitle":
                txt = t["text"]
            elif k == "bubbles":
                txt = (t["b1"] + " " + (t.get("b2") or "")).replace("\n", " ")
            else:
                txt = " ".join(t["lines"]).replace("*", "")
            spec.update(style="subtitle", text=" ".join(txt.split()))
    elif fam in ("reply", "star"):
        spec.update(style="subtitle", text=c["line"], tag=c["badge"], stamp=c["stamp"], name=c["people"][0])
    elif fam == "speech":
        spec.update(b1=t["b1"], b2=t["b2"], bar1=t["bar1"], bar2=t["bar2"])
    elif fam == "scene":
        spec.update(title=t["title"], sub=t["sub"], pos=random.choice(["left", "center", "right"]),
                    back=c.get("back"), person=c.get("person"))
    elif fam == "bigtext":
        spec.update(lines=t["lines"])
    elif fam == "bubbles":
        spec.update(b1=t["b1"], b2=t.get("b2"))
    elif fam == "mass":
        spec.update(sub=t["sub"], punch=t["punch"])
    elif fam == "wall":
        today = c["label"] == "TODAY"
        spec.update(title=("TODAY'S " if today else "") + t["title"],
                    sub="Top posters " + ("today" if today else "lately"),
                    items=c["board"], note=c["note"])
    else:
        spec.update(a=c["pair"][0], b=c["pair"][1], note=c["note"])
    return spec


def render(spec):
    from playwright.sync_api import sync_playwright
    html = (HERE / "render.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        ch = os.environ.get("PW_CHANNEL")
        b = pw.chromium.launch(channel=ch) if ch else pw.chromium.launch()
        page = b.new_page(viewport={"width": 1080, "height": 1080})
        page.set_content(html)
        page.evaluate("document.fonts.ready")
        url = page.evaluate("s => render(s)", spec)
        b.close()
    return base64.b64decode(url.split(",", 1)[1])


# ---------- submit ----------
def submit(s, jpg, caption):
    soup, url = get_home(s)
    form = soup.select_one("form#instantForm")
    if not form:
        raise SystemExit("instantForm not found (slot locked or layout changed).")
    action = requests.compat.urljoin(url, form.get("action") or url)
    data = {i["name"]: i.get("value", "") for i in form.select("input[type=hidden][name]")}
    data["caption"] = caption
    for attempt in range(3):
        try:
            r = s.post(action, data=data, files={"photo": ("instant.jpg", jpg, "image/jpeg")}, timeout=90)
            break
        except requests.RequestException as e:
            log("upload attempt failed:", type(e).__name__)
            if attempt == 2:
                raise
            time.sleep(10)
    if "Please upload a JPG" in r.text:
        raise SystemExit("Server rejected the upload (format message).")
    posts, _ = read_feed(s)
    first = next((p for p in posts if p["name"].lower() == SELF.lower()), None)
    if not first or first["caption"] != caption:
        raise SystemExit("Could not confirm the new post in the feed!")
    log("POSTED OK:", caption)


def demo_avatars(posts):
    files = sorted(glob.glob(str(HERE / "study" / "*_*.jpg")))
    names = []
    for p in posts:
        if p["name"] not in names:
            names.append(p["name"])
    return {n: files[(i * 5) % len(files)] for i, n in enumerate(names)}


def main():
    data = json.loads((HERE / "captions.json").read_text(encoding="utf-8"))
    state = load_state()
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (ss-poster)"
    if DEMO:
        posts, _ = read_feed(s)
        avatars = demo_avatars(posts)
    else:
        login(s)
        if not DRY:
            wait_for_slot(s)
        posts, avatars = read_feed(s)
    jpg = c = None
    for attempt in range(4):
        try:
            ev = event_photos()
            c = plan(posts, avatars, data, state, ev)
            if c is None:
                log("No unused original photos available - skipping this slot (never posting edited images).")
                return
            log("Family:", c["family"], "| People:", c["people"], "| Slot:", slot_now(), "\nCaption:", c["caption"])
            if c.get("raw"):
                imgs = []   # raw mode uploads the original bytes below; nothing to pre-fetch
            elif c["family"] == "event":
                imgs = [fetch_album_photo(c["photo"]["url"])]
            elif c["family"] in ("reply", "star"):
                imgs = [fetch_post_image(s, c["target"]["img"])]
            else:
                imgs = [fetch_avatar(s, avatars[p]) for p in c["people"][:3 if c["family"] == "wall" else 2]]
            if c["family"] == "scene":
                c["back"] = backdrop(c["tpl"]["prompt"])
                c["person"] = cutout(imgs[0])
                log("scene: backdrop", "ok" if c["back"] else "MISSING", "| cutout", "ok" if c["person"] else "fallback oval")
                if not c["back"] and not DEMO:
                    raise RuntimeError("backdrop generation failed")
            if c.get("raw"):
                if c["photo"].get("local"):
                    from cryptography.fernet import Fernet
                    raw = Fernet(os.environ["PHOTO_KEY"].encode()).decrypt(Path(c["photo"]["local"]).read_bytes())
                else:
                    raw = requests.get(c["photo"]["url"] + "=w1600", timeout=60).content
                if raw[:2] != b"\xff\xd8":
                    raise RuntimeError("original photo is not a JPEG")
                jpg = raw
            else:
                jpg = render(build_spec(c, imgs))
            break
        except Exception as e:
            log(f"attempt {attempt + 1} failed ({type(e).__name__}: {str(e)[:100]}) - trying another style")
            if c:
                SKIP.add(c["family"])
            c = jpg = None
    if not jpg:
        raise SystemExit("All attempts to build an image failed.")
    OUT.mkdir(exist_ok=True)
    (OUT / "post.jpg").write_bytes(jpg)
    (OUT / "caption.txt").write_text(c["caption"], encoding="utf-8")
    log("Image saved:", OUT / "post.jpg", f"({len(jpg) // 1024} KB)")
    if DRY:
        log("DRY RUN - nothing submitted.")
        return
    submit(s, jpg, c["caption"])
    save_state(state, c["family"], c["people"][:2], c["caption"], (c.get("photo") or {}).get("id"))


if __name__ == "__main__":
    gate() if "--check" in sys.argv else main()
