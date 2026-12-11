"""Secret Santa 'Instant' auto-poster.

Env: SS_USER, SS_PASS (login), SS_SELF (display name, default Sapareshan)
     DRY_RUN=1  -> build the image, never submit the form
Flags: --demo  -> no login; uses the public feed with placeholder avatars (dry run only)
"""
import base64, json, os, random, re, sys, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE = "https://ss2026.dsignzmedia.com"
HERE = Path(__file__).parent
OUT = HERE / "out"
SELF = os.environ.get("SS_SELF", "Sapareshan")
DEMO = "--demo" in sys.argv
DRY = DEMO or os.environ.get("DRY_RUN") == "1"
MAX_WAIT = 25 * 60
STYLES = ["speech", "mass", "combo"]
LEADERS = ("dinesh", "selva", "veera")            # respectful mass posts only
PILLARS = ("mari", "mani", "madhu", "ashwin")      # hero / mass only


def log(*a):
    print(*a, flush=True)


def tier(name):
    n = name.lower()
    if n.startswith(LEADERS):
        return "leader"
    if n.startswith(PILLARS):
        return "pillar"
    return "other"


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
            raise SystemExit(f"Slot locked for {int(wait // 60)} more min - skipping quietly.")
        log(f"Slot locked; sleeping {int(wait)}s")
        time.sleep(max(wait, 5))


def read_feed(s):
    soup = BeautifulSoup(s.get(BASE + "/index.php", timeout=30).text, "html.parser")
    posts, avatars = [], {}
    for f in soup.select("figure.instant"):
        by = f.select_one(".instant-by")
        name = by.select_one("b").get_text(strip=True)
        cap = (f.select_one(".instant-cap") or by).get_text(strip=True) if f.select_one(".instant-cap") else ""
        posts.append({"name": name, "caption": cap})
        av = by.select_one(".avatar")
        m = re.search(r"url\(['\"]?([^'\")]+)", av.get("style", "")) if av else None
        if m and name not in avatars:
            avatars[name] = m.group(1).replace("&amp;", "&")
    return posts, avatars


def fetch_avatar(s, url):
    r = s.get(requests.compat.urljoin(BASE + "/", url), timeout=30)
    r.raise_for_status()
    mime = r.headers.get("content-type", "image/jpeg").split(";")[0]
    return f"data:{mime};base64,{base64.b64encode(r.content).decode()}"


# ---------- choosing what to post ----------
def pattern(tpl):
    return re.compile("^" + re.escape(tpl).replace(r"\{n\}", "(.+?)").replace(r"\{m\}", "(.+?)") + "$")


def identify(caption, data):
    for style in STYLES:
        for t in data[style]:
            m = pattern(t["caption"]).match(caption)
            if m:
                return style, list(m.groups())
    return None, []


def choose(posts, avatars, data):
    own = [p["caption"] for p in posts if p["name"].lower() == SELF.lower()]
    # 1) queue first
    fs = os.environ.get("FORCE_STYLE")
    for q in ([] if fs else data["queue"]):
        if q["caption"] not in own and q["person"] in avatars:
            return {"style": q["style"], "people": [q["person"]], "spec": q, "caption": q["caption"]}
    # 2) rotate style, avoid recently used people
    recent_styles, recent_people = [], set()
    for c in own[:6]:
        st, who = identify(c, data)
        if st:
            recent_styles.append(st)
            recent_people.update(who)
    last = recent_styles[0] if recent_styles else None
    style = fs or (STYLES[(STYLES.index(last) + 1) % 3] if last else "speech")
    pool = [n for n in avatars if n.lower() != SELF.lower()]
    fresh = [n for n in pool if n not in recent_people] or pool
    if style == "mass":
        cands = fresh
    else:
        cands = [n for n in fresh if tier(n) == "other"] or [n for n in pool if tier(n) == "other"]
    if not cands:
        raise SystemExit("No eligible people with profile photos.")
    p1 = random.choice(cands)
    tpls = [t for t in data[style] if t["caption"].format(n=p1, m="X") not in own]
    t = random.choice(tpls or data[style])
    people = [p1]
    if style == "combo":
        others = [n for n in pool if tier(n) == "other" and n != p1] or [n for n in pool if n != p1]
        people.append(random.choice(others))
    return {"style": style, "people": people, "spec": t,
            "caption": t["caption"].format(n=p1, m=people[-1])}


def build_spec(c, imgs):
    sp, st, ppl = c["spec"], c["style"], c["people"]
    spec = {"style": st, "name": ppl[0], "imgA": imgs[0], "seed": random.randint(1, 10**6)}
    if st == "speech":
        spec.update(b1=sp["b1"], b2=sp["b2"], bar1=sp["bar1"], bar2=sp["bar2"])
    elif st == "mass":
        spec.update(sub=sp["sub"], punch=sp["punch"])
    else:
        spec.update(a=sp["a"], b=sp["b"], pa=ppl[0], pb=ppl[1], imgB=imgs[1])
    return spec


def render(spec):
    html = (HERE / "render.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        ch = os.environ.get("PW_CHANNEL"); b = pw.chromium.launch(channel=ch) if ch else pw.chromium.launch()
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
    r = s.post(action, data=data, files={"photo": ("instant.jpg", jpg, "image/jpeg")}, timeout=90)
    if "Please upload a JPG" in r.text:
        raise SystemExit("Server rejected the upload (format message).")
    posts, _ = read_feed(s)
    first = next((p for p in posts if p["name"].lower() == SELF.lower()), None)
    if not first or first["caption"] != caption:
        raise SystemExit("Could not confirm the new post in the feed!")
    log("POSTED OK:", caption)


def main():
    data = json.loads((HERE / "captions.json").read_text(encoding="utf-8"))
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (ss-poster)"
    if DEMO:
        posts, avatars = read_feed(s)
        avatars = {p["name"]: None for p in posts if p["name"].lower() != SELF.lower()}
    else:
        login(s)
        if not DRY:
            wait_for_slot(s)
        posts, avatars = read_feed(s)
    c = choose(posts, avatars, data)
    log("Style:", c["style"], "| People:", c["people"], "\nCaption:", c["caption"])
    imgs = [None if DEMO else fetch_avatar(s, avatars[p]) for p in c["people"]]
    while len(imgs) < 2:
        imgs.append(None)
    jpg = render(build_spec(c, imgs))
    OUT.mkdir(exist_ok=True)
    (OUT / "post.jpg").write_bytes(jpg)
    (OUT / "caption.txt").write_text(c["caption"], encoding="utf-8")
    log("Image saved:", OUT / "post.jpg", f"({len(jpg) // 1024} KB)")
    if DRY:
        log("DRY RUN - nothing submitted.")
        return
    submit(s, jpg, c["caption"])


if __name__ == "__main__":
    main()
