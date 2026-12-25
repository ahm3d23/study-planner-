"""Finals planner. Database: Upstash Redis (KV_REST_API_URL, KV_REST_API_TOKEN)."""
import json, os, re, secrets, time
from datetime import date, timedelta
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify, request
from requests_ntlm import HttpNtlmAuth
from scan import MID, scan

BASE = "https://cms.guc.edu.eg/apps/student/"
SKIP = re.compile(r"solution|model answer|announcement|grade", re.I)
URL = os.getenv("KV_REST_API_URL") or os.getenv("UPSTASH_REDIS_REST_URL")
KEY = os.getenv("KV_REST_API_TOKEN") or os.getenv("UPSTASH_REDIS_REST_TOKEN")
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500_000

def db(*cmd):
    r = requests.post(URL, json=cmd, headers={"Authorization": f"Bearer {KEY}"}, timeout=10)
    r.raise_for_status()
    return r.json()["result"]

def load(u):
    return json.loads(db("GET", "u:" + u) or "{}")

def fail(msg, code=400):
    return jsonify(error=msg), code

@app.get("/")
def home():
    return Path(__file__).with_name("planner.html").read_text(encoding="utf-8")

@app.after_request
def headers(r):
    r.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
    return r

def portal_ids(s):
    """Read the GUC ID from the student portal. Logs counts only, never personal data."""
    try:
        r = s.get("https://apps.guc.edu.eg/student_ext/index.aspx", timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        print("portal failed:", getattr(e.response, "status_code", type(e).__name__))
        return set()
    soup = BeautifulSoup(r.text, "html.parser")
    text = " ".join([soup.get_text(" ")] + [str(i.get("value", "")) for i in soup.select("input[type=text]")])
    ids = set(re.findall(r"(?<![\d-])\d{2}-\d{4,5}(?![\d-])", text))
    print("portal status", r.status_code, "possible IDs:", len(ids))
    return ids


@app.post("/import")
def import_courses():
    d = request.get_json()
    user = d["user"].strip().lower().split("@")[0]
    if URL:
        k = "try:" + request.headers.get("x-forwarded-for", "?").split(",")[0]
        n = db("INCR", k)
        if n == 1:
            db("EXPIRE", k, 900)
        if n > 10:
            return fail("Too many tries. Wait 15 minutes.", 429)
    s = requests.Session()
    s.auth = HttpNtlmAuth(user + "@student.guc.edu.eg", d["password"])

    def page(p):
        r = s.get(BASE + p, timeout=30)
        r.raise_for_status()
        return BeautifulSoup(r.text, "html.parser")

    courses, links = [], {}
    try:
        front = page("HomePageStn.aspx")
        ids = set(re.findall(r"(?<![\d-])\d{2}-\d{4,5}(?![\d-])", front.get_text(" ")))
        for row in front.select("tr"):
            c = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(c) < 6 or not (c[4].isdigit() and c[5].isdigit()):
                continue
            items, extra = [], []
            for card in page(f"CourseViewStn.aspx?id={c[4]}&sid={c[5]}").select(".card-body"):
                box = card.select_one("div[id^=content]")
                t = " ".join(box.get_text(" ", strip=True).split()) if box else ""
                # midterm solutions are not tasks, but they show what the midterm covered
                if not t or t in items or (SKIP.search(t) and not MID.search(t)):
                    continue
                (extra if SKIP.search(t) else items).append(t)
                box = card if card.select_one("a[href]") or len(card.parent.select(".card-body")) > 1 else card.parent
                a = box.select_one("a[href*='Uploads'], a[href$='.pdf']")
                if a:
                    links[t] = a["href"]
            if items:
                courses.append({"name": c[1], "items": items[::-1], "extra": extra})
    except requests.RequestException as e:
        wrong = getattr(e.response, "status_code", None) == 401
        return fail("Wrong username or password." if wrong else "Could not reach CMS.", 502)
    scan(courses, links, (user + "@student.guc.edu.eg", d["password"]), BASE, db if URL else None)
    name = " ".join(w.capitalize() for w in user.split("."))
    token = secrets.token_urlsafe(32)
    if len(ids) != 1:
        ids = portal_ids(s)
    found = ids.pop() if len(ids) == 1 else ""
    if URL:
        u = load(user)
        u.pop("gid", None)
        if found:  # only an ID read from CMS counts
            u["gid"] = found
            db("SET", "id:" + found, user)
        u["name"] = name
        db("SET", "u:" + user, json.dumps(u))
        db("SET", "t:" + token, user, "EX", 2592000)
    return jsonify(courses=courses, name=name, token=token, gid=found, user=user)

@app.post("/plan")
def saved_plan():
    if not URL:
        return fail("The database is not set up yet.", 503)
    d = request.get_json()
    user = db("GET", "t:" + str(d.get("token")))
    if not user:
        return fail("Please log in again.", 401)
    stored = json.loads(db("GET", "plan:" + user) or '{"rev": 0, "plan": null}')
    if d.get("plan") is None or d.get("rev") != stored["rev"]:
        return jsonify(stored)  # load, or this device is out of date
    rev = stored["rev"] + 1
    db("SET", "plan:" + user, json.dumps({"rev": rev, "plan": d["plan"]}))
    return jsonify(rev=rev)


@app.post("/api/<action>")
def api(action):
    if not URL:
        return fail("The database is not set up yet.", 503)
    d = request.get_json()
    user = db("GET", "t:" + str(d.get("token")))
    if not user:
        return fail("Please log in again.", 401)
    if action == "logout":
        db("DEL", "t:" + str(d.get("token")))
        return jsonify(ok=True)
    u = load(user)
    if action == "sync":
        u.update(pct=max(0, min(100, int(d["pct"]))), streak=max(0, min(365, int(d["streak"]))),
                 day=str(date.today()))
        db("SET", "u:" + user, json.dumps(u))
        if u.get("gid"):
            db("SADD", "public", user)
    elif action == "create":
        g = secrets.token_hex(6)
        db("SET", "g:" + g, str(d["name"])[:40] or "Study group")
        db("SADD", "gm:" + g, user)
        db("SADD", "ug:" + user, g)
    elif action == "friend":
        other = db("GET", "id:" + str(d["gid"]).strip())
        if not other or other == user:
            return fail("No other student with that ID has signed in yet.", 404)
        db("SADD", "req:" + other, user)
    elif action in ("accept", "decline"):
        other = str(d["who"])
        if db("SREM", "req:" + user, other) and action == "accept":
            db("SADD", "f:" + user, other)
            db("SADD", "f:" + other, user)
    elif action == "add":
        g, other = str(d["group"]), str(d["who"])
        if not db("SISMEMBER", "gm:" + g, user) or not db("SISMEMBER", "f:" + user, other):
            return fail("You can only add friends to your own groups.", 403)
        db("SADD", "gm:" + g, other)
        db("SADD", "ug:" + other, g)
    elif action == "leave":
        db("SREM", "gm:" + str(d["group"]), user)
        db("SREM", "ug:" + user, str(d["group"]))
    recent = str(date.today() - timedelta(days=1))
    groups = [{"id": g, "name": db("GET", "g:" + g),
               "members": [{"name": m.get("name"), "pct": m.get("pct", 0)} for m in map(load, db("SMEMBERS", "gm:" + g))]}
              for g in db("SMEMBERS", "ug:" + user)]
    person = lambda x: {"who": x, "name": load(x).get("name"), "gid": load(x).get("gid", "")}
    friends = [person(x) for x in db("SMEMBERS", "f:" + user)]
    requests_in = [person(x) for x in db("SMEMBERS", "req:" + user)]
    board = [{"name": m.get("gid"), "streak": m["streak"] if m.get("day", "") >= recent else 0}
             for m in map(load, db("SMEMBERS", "public")) if m.get("gid")]
    board.sort(key=lambda x: -x["streak"])
    return jsonify(groups=groups, friends=friends, requests=requests_in, board=board[:50])
