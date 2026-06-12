#!/usr/bin/env python3
"""
InfluFind backend — pulls REAL Instagram data via the official Instagram Graph API.

Run:   python server.py        (then open http://localhost:5510)

What this server does
---------------------
  GET  /            -> serves the front-end (index.html)
  GET  /api/health  -> reports whether a live Instagram token is configured
  POST /api/search  -> parse goal -> pull REAL Instagram stats for the candidate
                       @handles (Business Discovery) -> score & rank them

What the official Instagram Graph API can / cannot do (important!)
-----------------------------------------------------------------
  * Business Discovery  (works great): given a PUBLIC Business/Creator @username,
    returns real followers_count, media_count, and recent media with
    like_count / comments_count. We use this to compute live engagement.
  * Hashtag Search      (limited): returns top/recent MEDIA for a hashtag but
    NOT the poster's username (Meta hides it). So you cannot harvest handles
    from it. => Real IG discovery starts from a list of @handles YOU provide.
  * Creator location / audience demographics are NOT available via Business
    Discovery, so region filtering is skipped for live results (documented).

No third-party packages required — Python standard library only (3.8+).
"""

import os, re, json, urllib.request, urllib.parse, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
GRAPH = "https://graph.facebook.com/v19.0"


# ----------------------------------------------------------------------------
# Config — read from environment or a local .env file (see .env.example)
# ----------------------------------------------------------------------------
def load_env():
    path = os.path.join(HERE, ".env")
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


load_env()
IG_TOKEN = os.environ.get("IG_ACCESS_TOKEN", "").strip()
IG_USER_ID = os.environ.get("IG_USER_ID", "").strip()
SERPER_KEY = os.environ.get("SERPER_API_KEY", "").strip()
PORT = int(os.environ.get("PORT", "5510"))
LIVE = bool(IG_TOKEN and IG_USER_ID)        # Instagram Graph API configured?
DISCOVERY_LIVE = bool(SERPER_KEY)           # Web-search discovery (Serper.dev) configured?


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def fmt(n):
    n = int(n or 0)
    if n >= 1_000_000:
        s = f"{n/1_000_000:.1f}"
        return (s[:-2] if s.endswith(".0") else s) + "M"
    if n >= 1000:
        s = f"{n/1000:.0f}" if n >= 10000 else f"{n/1000:.1f}"
        return (s[:-2] if s.endswith(".0") else s) + "K"
    return str(n)


# ----------------------------------------------------------------------------
# Goal parser (heuristic).  UPGRADE PATH: replace parse_goal() with a Claude
# API call that returns this same dict — see README ("Upgrade: smarter parsing").
# ----------------------------------------------------------------------------
STOP = set("a an the i im we our us my me for to of in on with and or who are is be "
           "that this you your want need looking find ideally into about as at it its".split())

NICHES = {
    "Vegan / Plant-based": ["vegan", "plant", "plant-based", "plantbased", "cruelty-free"],
    "Fitness": ["fitness", "fit", "gym", "workout", "exercise", "strength", "training",
                "muscle", "protein", "supplement", "supplements", "wellness", "health"],
    "Food": ["food", "recipe", "recipes", "cooking", "cook", "meal", "meals", "foodie", "nutrition"],
    "Beauty": ["beauty", "skincare", "makeup", "cosmetic", "cosmetics", "glow", "skin"],
    "Fashion": ["fashion", "clothing", "style", "outfit", "apparel", "wardrobe", "clothes"],
    "Finance": ["finance", "money", "invest", "investing", "budget", "budgeting", "crypto", "financial"],
    "Tech / AI": ["tech", "technology", "gadget", "gadgets", "software", "coding", "app", "developer",
                  "phone", "ai", "artificial", "artificialintelligence", "machinelearning", "chatgpt", "genai"],
    "Career & Education": ["career", "careers", "mba", "gmat", "college", "colleges", "university",
                           "education", "placement", "placements", "resume", "mentorship",
                           "admissions", "bschool", "internship", "jobs"],
    "Travel": ["travel", "trip", "tourism", "backpacking", "wanderlust", "vacation"],
    "Parenting": ["parenting", "mom", "mum", "baby", "kids", "toddler", "motherhood", "family"],
    "Gaming": ["gaming", "game", "games", "gamer", "esports", "stream", "streaming", "twitch"],
}

REGIONS = {
    "IN": {"label": "India", "kw": ["india", "indian", "mumbai", "delhi", "bangalore", "bengaluru",
                                    "hyderabad", "pune", "chennai", "kolkata", "gurgaon", "noida"]},
    "UK": {"label": "UK", "kw": ["uk", "united kingdom", "britain", "british", "england", "london", "manchester"]},
    "US": {"label": "USA", "kw": ["usa", "united states", "america", "american", "new york", "nyc",
                                  "los angeles", "miami", "austin", "seattle", "chicago", "denver",
                                  "portland", "san jose", "san francisco"]},
    "DE": {"label": "Germany", "kw": ["germany", "german", "berlin", "munich"]},
    "BR": {"label": "Brazil", "kw": ["brazil", "brazilian", "rio de janeiro", "sao paulo"]},
    "SG": {"label": "Singapore", "kw": ["singapore"]},
    "CA": {"label": "Canada", "kw": ["canada", "toronto", "vancouver"]},
    "AU": {"label": "Australia", "kw": ["australia", "sydney", "melbourne"]},
}

# (label, regex, min, max).  max uses a big int (not infinity) so it stays JSON-safe.
TIERS = [
    ("Nano (1K–10K)", r"\bnano\b", 1000, 10000),
    ("Micro (10K–100K)", r"\bmicro\b|\bsmall\b", 10000, 100000),
    ("Mid-tier (100K–500K)", r"\bmid[- ]?tier\b|\bmedium\b", 100000, 500000),
    ("Macro (500K+)", r"\bmacro\b|\bbig\b|\blarge\b|\bhuge\b", 500000, 100_000_000),
]


def _has_kw(text, k):
    """Match short keywords (<=3 chars, e.g. 'ai') as WHOLE WORDS so 'ai' doesn't hit
    'sustainable'/'hair', 'fit' doesn't hit 'outfit', 'app' doesn't hit 'apparel'.
    Longer keywords still match as substrings (keeps plurals like recipe/recipes)."""
    if len(k) <= 3:
        return re.search(r"\b" + re.escape(k) + r"\b", text) is not None
    return k in text


def parse_goal(goal):
    text = (goal or "").lower()
    words = [w for w in re.split(r"\s+", re.sub(r"[^a-z0-9\s-]", " ", text)) if w and w not in STOP]

    niches, concepts = [], set()
    for niche, kws in NICHES.items():
        if any(_has_kw(text, k) for k in kws):
            niches.append(niche)
            concepts.update(kws)
    for w in words:
        if len(w) > 2:
            concepts.add(w)

    audience = None
    if re.search(r"\b(women|woman|female|girls?|moms?|mums?|ladies)\b", text):
        audience = "women"
    elif re.search(r"\b(men|man|male|guys?|dads?)\b", text):
        audience = "men"

    age = None
    m = re.search(r"(\d{2})\s*[-–to]+\s*(\d{2})", text)
    if m:
        age = m.group(1) + "–" + m.group(2)

    region = None
    for code, info in REGIONS.items():
        if any(re.search(r"\b" + re.sub(r"\s+", r"\\s+", k) + r"\b", text) for k in info["kw"]):
            region = {"code": code, "label": info["label"]}
            break

    tier = None
    for label, pat, lo, hi in TIERS:
        if re.search(pat, text):
            tier = {"label": label, "min": lo, "max": hi}
            break
    m2 = re.search(r"(\d+)\s*k\s*[-–to]+\s*(\d+)\s*k", text)
    if m2:
        tier = {"label": f"{m2.group(1)}K–{m2.group(2)}K",
                "min": int(m2.group(1)) * 1000, "max": int(m2.group(2)) * 1000}

    wants_engagement = bool(re.search(r"\b(high engagement|engaged|engagement|authentic|loyal)\b", text))
    return {"niches": niches, "concepts": sorted(concepts), "audience": audience,
            "age": age, "region": region, "tier": tier, "wantsEngagement": wants_engagement}


# ----------------------------------------------------------------------------
# Ranking (same logic as the front-end prototype)
# ----------------------------------------------------------------------------
def country_of(c):
    return (c.get("location", "").split(",")[-1] or "").strip().upper()


def score_creator(c, crit):
    score, reasons = 0.0, []
    hay = (c.get("category", "") + " " + c.get("bio", "") + " " + " ".join(c.get("hashtags", []))).lower()

    hits, matched = 0, []
    for concept in crit["concepts"]:
        if len(concept) < 3:
            continue
        if concept in hay:
            hits += 1
            if len(matched) < 4 and concept not in matched:
                matched.append(concept)
    topic = min(45, hits * 9)
    score += topic
    if topic >= 27:
        reasons.append('Strong topic fit — content matches "%s"' % '", "'.join(matched))
    elif topic > 0:
        reasons.append('Some topic overlap on "%s"' % '", "'.join(matched))

    er = c.get("engagement", 0) or 0
    if er >= 6:
        e = 22; reasons.append(f"Excellent {er}% engagement rate (very loyal audience)")
    elif er >= 4:
        e = 16; reasons.append(f"Healthy {er}% engagement rate")
    elif er >= 2.5:
        e = 9
    else:
        e = 3
    if crit["wantsEngagement"] and er >= 5:
        e = min(24, e + 4)
    score += e

    if crit["audience"]:
        if c.get("audience") == crit["audience"]:
            score += 18; reasons.append(f"Audience matches your target ({crit['audience']})")
        elif c.get("audience") == "mixed":
            score += 9
    else:
        score += 9

    if crit["tier"]:
        f = c.get("followers", 0) or 0
        t = crit["tier"]
        if t["min"] <= f <= t["max"]:
            score += 15
            reasons.append(f"Fits your size target ({fmt(f)} followers · {t['label']})")
        else:
            dist = t["min"] - f if f < t["min"] else f - t["max"]
            score += max(0, 8 - dist / 40000)
    else:
        score += 8

    if crit["region"] and country_of(c) == crit["region"]["code"]:
        score += 6
        reasons.append(f"Based in your target region — {c.get('location','')}")

    return {"score": round(min(100, score)), "reasons": reasons}


# ----------------------------------------------------------------------------
# Demo data (used when no Instagram token is configured, so the app still runs)
# ----------------------------------------------------------------------------
MOCK = [
    {"handle": "veganmuscleria", "name": "Ria Kapoor", "category": "Vegan Fitness", "location": "London, UK",
     "audience": "women", "followers": 67000, "avg_likes": 3900, "avg_comments": 210, "engagement": 6.1,
     "bio": "Plant-based gains. Vegan protein recipes & home workouts for busy women.",
     "hashtags": ["veganfitness", "plantbasedprotein", "womensfitness", "veganrecipes", "fitfam"]},
    {"handle": "plantpoweredkate", "name": "Kate Müller", "category": "Vegan Food", "location": "Berlin, DE",
     "audience": "women", "followers": 121000, "avg_likes": 5400, "avg_comments": 280, "engagement": 4.7,
     "bio": "Easy vegan recipes. Plant-based meals that actually taste good.",
     "hashtags": ["veganrecipes", "plantbased", "veganfood", "healthyeating", "vegan"]},
    {"handle": "mba.unlocked", "name": "Neha Sharma", "category": "MBA & Careers", "location": "Delhi, IN",
     "audience": "mixed", "followers": 128000, "avg_likes": 5600, "avg_comments": 640, "engagement": 4.9,
     "bio": "MBA prep & career strategy. GMAT tips, B-school admits & honest, no-sponsor advice.",
     "hashtags": ["mba", "gmat", "careeradvice", "bschool", "mbaprep"]},
    {"handle": "ai.with.arjun", "name": "Arjun Mehta", "category": "AI & Tech", "location": "Bangalore, IN",
     "audience": "mixed", "followers": 96000, "avg_likes": 4200, "avg_comments": 380, "engagement": 4.8,
     "bio": "AI explained simply. Machine learning, ChatGPT & the future of work for students & pros.",
     "hashtags": ["ai", "artificialintelligence", "machinelearning", "techcareers", "futureofwork"]},
    {"handle": "careerwithkabir", "name": "Kabir Singh", "category": "Career & College", "location": "Bangalore, IN",
     "audience": "mixed", "followers": 84000, "avg_likes": 4300, "avg_comments": 470, "engagement": 5.7,
     "bio": "Cracking tech careers. College picks, placements & resumes. Credible, honest, no fluff.",
     "hashtags": ["careeradvice", "techcareers", "collegeadmissions", "jobs", "mentorship"]},
    {"handle": "glowwithzoe", "name": "Zoe Adams", "category": "Beauty & Skincare", "location": "New York, US",
     "audience": "women", "followers": 240000, "avg_likes": 7400, "avg_comments": 360, "engagement": 3.2,
     "bio": "Skincare obsessed. Routines, GRWM, and the products worth your money.",
     "hashtags": ["skincare", "makeup", "beauty", "grwm", "skintok"]},
    {"handle": "themoneymentor", "name": "Aisha Khan", "category": "Personal Finance", "location": "Chicago, US",
     "audience": "mixed", "followers": 92000, "avg_likes": 4000, "avg_comments": 300, "engagement": 4.4,
     "bio": "Money made simple. Budgeting, investing & side hustles for beginners.",
     "hashtags": ["personalfinance", "investing", "moneytips", "budgeting", "financialfreedom"]},
    {"handle": "pixelqueengg", "name": "Mia Tan", "category": "Gaming", "location": "Singapore, SG",
     "audience": "mixed", "followers": 142000, "avg_likes": 6000, "avg_comments": 520, "engagement": 4.7,
     "bio": "Variety streamer. Cozy games, FPS & honest game reviews.",
     "hashtags": ["gaming", "gamer", "twitch", "gamingsetup", "gamereview"]},
]


# ----------------------------------------------------------------------------
# Instagram Graph API — REAL data via Business Discovery
# ----------------------------------------------------------------------------
def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "InfluFind/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def business_discovery(username):
    """Fetch REAL public stats for a Business/Creator @username. Returns None if unavailable."""
    fields = ("business_discovery.username(%s){username,name,biography,followers_count,"
              "media_count,website,media.limit(12){like_count,comments_count,caption,timestamp}}" % username)
    url = f"{GRAPH}/{IG_USER_ID}?" + urllib.parse.urlencode({"fields": fields, "access_token": IG_TOKEN})
    bd = _get(url).get("business_discovery")
    if not bd:
        return None
    media = (bd.get("media") or {}).get("data", []) or []
    likes = [m.get("like_count", 0) or 0 for m in media]
    comments = [m.get("comments_count", 0) or 0 for m in media]
    followers = bd.get("followers_count", 0) or 0
    avg_likes = sum(likes) / len(likes) if likes else 0
    avg_comments = sum(comments) / len(comments) if comments else 0
    engagement = round((avg_likes + avg_comments) / followers * 100, 1) if followers else 0
    captions = " ".join((m.get("caption") or "") for m in media)
    tags = re.findall(r"#(\w+)", captions.lower())
    return {
        "handle": bd.get("username", username),
        "name": bd.get("name") or bd.get("username", username),
        "category": "",          # not exposed via Business Discovery
        "location": "",          # IG does not expose creator location
        "audience": "mixed",     # audience demographics are not available to 3rd parties
        "followers": followers,
        "media_count": bd.get("media_count", 0),
        "avg_likes": round(avg_likes),
        "avg_comments": round(avg_comments),
        "engagement": engagement,
        "bio": (bd.get("biography") or "").replace("\n", " "),
        "hashtags": tags[:12],
        "website": bd.get("website") or "",
        "permalink": f"https://instagram.com/{bd.get('username', username)}",
        "source": "instagram",
    }


# ----------------------------------------------------------------------------
# Web-search discovery — find candidate Instagram handles BY TOPIC.
# Uses Serper.dev (returns real Google results as JSON; 2,500 free searches),
# restricted to instagram.com via a "site:" operator. This fills the gap the IG
# API leaves: it turns a goal into real, topical @handles, which we then enrich
# with exact stats via Business Discovery.
# (Google closed its own Custom Search JSON API to new users in 2025.)
# ----------------------------------------------------------------------------
SKIP_SEG = {"p", "reel", "reels", "explore", "stories", "tv", "popular",
            "accounts", "directory", "about", "legal", "developer", ""}

# Product/business words to drop from search queries — we want CREATORS, not products.
SKIP_KW = {"app", "apps", "brand", "brands", "launch", "launching", "startup",
           "company", "product", "products", "label", "business", "store", "shop", "agency"}


def looks_like_brand(handle, name):
    """Heuristic: an obvious brand/app/store account rather than a person."""
    h = (handle or "").lower()
    if h.endswith(("app", "store", "shop", "official", "hq")) or ".app" in h:
        return True
    return bool(re.search(r"\b(apps?|official|store|inc|ltd|llc)\b", name or "", re.I))


def parse_count(s):
    """'256K' -> 256000, '6,411' -> 6411, '1.2M' -> 1200000."""
    s = (s or "").strip().replace(",", "")
    m = re.match(r"([\d.]+)\s*([kmb]?)", s, re.I)
    if not m:
        return 0
    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(m.group(2).lower(), 1)
    return int(float(m.group(1)) * mult)


def handle_from_url(url):
    """Pull a clean @handle out of an instagram.com URL (skip posts/reels/etc)."""
    try:
        seg = urllib.parse.urlparse(url).path.strip("/").lower().split("/")[0]
    except Exception:
        return None
    if seg in SKIP_SEG or not re.fullmatch(r"[a-z0-9._]{1,30}", seg):
        return None
    return seg


def _keywords(crit, goal):
    """Pull the most specific topical terms out of the goal to search with."""
    text = (goal or "").lower()
    kws = []
    for niche in crit.get("niches", []):
        for k in NICHES.get(niche, []):
            if len(k) >= 2 and _has_kw(text, k) and k not in SKIP_KW and not any(k.startswith(e) for e in kws):
                kws.append(k)
    if not kws:  # fallback: first few meaningful words from the goal
        for w in re.findall(r"[a-z]{4,}", text):
            if w not in STOP and w not in SKIP_KW and w not in kws:
                kws.append(w)
            if len(kws) >= 3:
                break
    return kws[:3]


def serper_search(query, gl=None):
    """Call Serper.dev (real Google results as JSON). Returns the parsed response."""
    payload = {"q": query, "num": 10}
    if gl:
        payload["gl"] = gl  # country bias, e.g. 'in' for India
    req = urllib.request.Request(
        "https://google.serper.dev/search",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"X-API-KEY": SERPER_KEY, "Content-Type": "application/json", "User-Agent": "InfluFind/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def discover(crit, goal, limit=12):
    """Find candidate Instagram creators by topic via web search (Serper.dev).

    Uses 'instagram' as a keyword (NOT a site: filter, which returns posts not
    profiles), verifies each result is an instagram.com profile URL, and merges a
    few query variants for better coverage.
    """
    base = " ".join(_keywords(crit, goal))
    region = crit["region"]["label"] if crit.get("region") else ""
    gl = crit["region"]["code"].lower() if crit.get("region") else None
    queries = [re.sub(r"\s+", " ", f"{base} {region} {role} instagram").strip()
               for role in ("", "influencer", "creator coach")]
    seen, out = set(), []
    for q in queries:
        try:
            items = serper_search(q, gl).get("organic", []) or []
        except Exception:
            continue
        for it in items:
            link = it.get("link", "")
            if "instagram.com" not in urllib.parse.urlparse(link).netloc.lower():
                continue
            handle = handle_from_url(link)
            if not handle or handle in seen:
                continue
            seen.add(handle)
            title, snippet = it.get("title", ""), (it.get("snippet", "") or "")
            name = re.split(r"\s*[(•|]", title)[0].strip() or handle
            if looks_like_brand(handle, name):
                continue
            fm = re.search(r"([\d.,]+\s*[KMB]?)\s+Followers", title + " " + snippet, re.I)
            out.append({
                "handle": handle, "name": name, "category": "", "location": "",
                "audience": "mixed", "followers": parse_count(fm.group(1)) if fm else 0,
                "avg_likes": 0, "avg_comments": 0, "engagement": 0, "bio": snippet,
                "hashtags": re.findall(r"#(\w+)", snippet.lower())[:12],
                "permalink": f"https://instagram.com/{handle}", "source": "google", "approx": True,
            })
            if len(out) >= limit:
                return out
    return out


# ----------------------------------------------------------------------------
# HTTP server
# ----------------------------------------------------------------------------
CTYPES = {"html": "text/html", "js": "application/javascript", "css": "text/css",
          "json": "application/json", "svg": "image/svg+xml", "ico": "image/x-icon"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass  # keep the console quiet

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/health":
            return self._send(200, {"live": LIVE, "hasToken": bool(IG_TOKEN),
                                    "hasUserId": bool(IG_USER_ID), "discovery": DISCOVERY_LIVE})
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        fp = os.path.normpath(os.path.join(HERE, rel))
        if not fp.startswith(HERE) or not os.path.isfile(fp):
            return self._send(404, b"Not found", "text/plain")
        ext = fp.rsplit(".", 1)[-1].lower()
        with open(fp, "rb") as fh:
            self._send(200, fh.read(), CTYPES.get(ext, "application/octet-stream") + "; charset=utf-8")

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/api/search":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            return self._send(400, {"error": "invalid JSON"})

        goal = payload.get("goal", "")
        handles = [h.strip().lstrip("@") for h in (payload.get("handles") or []) if str(h).strip()]
        min_f = float(payload.get("minFollowers", 0) or 0)
        min_e = float(payload.get("minEngagement", 0) or 0)

        crit = parse_goal(goal)
        notes, creators, source = [], [], "mock"

        def enrich_with_instagram(cands):
            """Replace approximate Google data with exact live Instagram stats where possible."""
            out = []
            for c in cands:
                try:
                    live = business_discovery(c["handle"])
                    out.append(live or c)
                except Exception:
                    out.append(c)  # keep the Google approximation if IG lookup fails
            return out

        if handles:
            if LIVE:
                source = "instagram"
                for u in handles[:25]:
                    try:
                        c = business_discovery(u)
                        if c:
                            creators.append(c)
                        else:
                            notes.append(f"@{u}: not a public Business/Creator account — skipped")
                    except urllib.error.HTTPError as e:
                        notes.append(f"@{u}: Instagram API error {e.code} (token/permissions or private account)")
                    except Exception as ex:
                        notes.append(f"@{u}: lookup failed ({ex.__class__.__name__})")
                if not creators:
                    notes.append("No live data returned. Check the handles are public Business/Creator accounts and your token has instagram_basic + instagram_manage_insights.")
            else:
                notes.append("Pasted handles need an Instagram token for exact stats — showing demo data. (See README.)")
                creators = list(MOCK)
        elif DISCOVERY_LIVE:
            source = "google"
            try:
                creators = discover(crit, goal)
            except urllib.error.HTTPError as e:
                notes.append(f"Search API error {e.code} (check SERPER_API_KEY and remaining quota).")
            except Exception as ex:
                notes.append(f"Discovery failed ({ex.__class__.__name__}).")
            if not creators:
                notes.append("No Instagram profiles found for this goal — try rewording it.")
            elif LIVE:
                source = "google+instagram"
                creators = enrich_with_instagram(creators)
            else:
                notes.append("Follower counts are approximate (read from search results). Add an Instagram token for exact, live engagement.")
        else:
            creators = list(MOCK)
            notes.append("Add a SERPER_API_KEY in .env to auto-discover real creators from your goal, or paste @handles. Showing demo data for now.")

        is_live = source != "mock"
        ranked = []
        for c in creators:
            scored = {**c, **score_creator(c, crit)}
            if scored.get("followers") and scored["followers"] < min_f:
                continue
            if scored.get("engagement") and scored["engagement"] < min_e:
                continue
            if not is_live:
                # demo browsing: region is filterable and we require a real topic match
                if crit["region"] and country_of(scored) != crit["region"]["code"]:
                    continue
                has_topic = any(r.startswith(("Strong topic", "Some topic")) for r in scored["reasons"])
                if not has_topic or scored["score"] < 35:
                    continue
            ranked.append(scored)
        ranked.sort(key=lambda x: x["score"], reverse=True)
        if source.startswith("google"):
            # prefer accounts where we actually have a follower count; hide empty cards if we have enough
            with_followers = [c for c in ranked if c.get("followers")]
            ranked = with_followers if len(with_followers) >= 3 else \
                sorted(ranked, key=lambda x: (bool(x.get("followers")), x["score"]), reverse=True)

        if crit["region"] and is_live:
            notes.append(f"Region '{crit['region']['label']}' was used in the Google query, but Instagram/Google don't expose exact creator location, so it isn't a hard filter on live results.")

        self._send(200, {"criteria": crit, "creators": ranked, "source": source, "notes": notes})


if __name__ == "__main__":
    if DISCOVERY_LIVE and LIVE:
        mode = "LIVE: web-search discovery + Instagram stats"
    elif DISCOVERY_LIVE:
        mode = "LIVE: web-search discovery (approximate followers)"
    elif LIVE:
        mode = "Instagram stats only (paste @handles)"
    else:
        mode = "DEMO mode (no keys — using mock data)"
    print(f"InfluFind backend -> http://localhost:{PORT}   [{mode}]")
    if not (DISCOVERY_LIVE or LIVE):
        print("  (Go live: copy .env.example to .env and add SERPER_API_KEY, and/or Instagram creds)")
    # bind 0.0.0.0 so it works both locally and when hosted (Render, etc.)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
