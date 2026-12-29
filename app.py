"""Finals planner. Database: Upstash Redis (KV_REST_API_URL, KV_REST_API_TOKEN)."""
import json, os, re, secrets, time
from datetime import date, timedelta
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify, request
from requests_ntlm import HttpNtlmAuth
from cms import outline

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

    courses = []
    try:
        front = page("HomePageStn.aspx")
        ids = set(re.findall(r"(?<![\d-])\d{2}-\d{4,5}(?![\d-])", front.get_text(" ")))
        for row in front.select("tr"):
            c = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(c) < 6 or not (c[4].isdigit() and c[5].isdigit()):
                continue
            url = f"CourseViewStn.aspx?id={c[4]}&sid={c[5]}"
            r = s.get(BASE + url, timeout=30)
            r.raise_for_status()
            items = outline(r.text, c[1])
            if items:
                courses.append({"name": c[1], "items": items})
    except requests.RequestException as e:
        wrong = getattr(e.response, "status_code", None) == 401
        return fail("Wrong username or password." if wrong else "Could not reach CMS.", 502)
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
    """Revision-checked, atomic cloud sync with automatic rolling backups."""
    if not URL:
        return fail("The database is not set up yet.", 503)
    d = request.get_json(silent=True) or {}
    token = str(d.get("token", ""))
    user = db("GET", "t:" + token) if token else None
    if not user:
        return fail("Please log in again.", 401)
    plan_key, backup_key = "plan:" + user, "backups:" + user
    try:
        raw = db("GET", plan_key)
        stored = json.loads(raw) if raw else {"rev": 0, "plan": None}
    except (ValueError, TypeError):
        return fail("Your cloud plan is unreadable. Contact support before overwriting it.", 500)
    if d.get("plan") is None:
        return jsonify(stored)
    if not isinstance(d.get("plan"), dict):
        return fail("Plan must be a JSON object.")
    if not isinstance(d.get("rev"), int) or d["rev"] < 0:
        return fail("Invalid plan revision.")
    encoded = json.dumps(d["plan"], separators=(",", ":"))
    # Lua makes the revision check, previous-version backup, and write one atomic operation.
    script = r"""local raw = redis.call('GET', KEYS[1])
local current = {rev=0, plan=cjson.null}
if raw then current = cjson.decode(raw) end
if tonumber(current.rev or 0) ~= tonumber(ARGV[1]) then
  return cjson.encode({conflict=true, stored=current})
end
if current.plan ~= cjson.null and current.plan ~= nil then
  redis.call('LPUSH', KEYS[2], cjson.encode({rev=current.rev, plan=current.plan, savedAt=ARGV[3]}))
  redis.call('LTRIM', KEYS[2], 0, 4)
end
local next = {rev=tonumber(current.rev or 0)+1, plan=cjson.decode(ARGV[2])}
redis.call('SET', KEYS[1], cjson.encode(next))
return cjson.encode({conflict=false, rev=next.rev})"""
    try:
        result = db("EVAL", script, 2, plan_key, backup_key, d["rev"], encoded, str(int(time.time())))
        outcome = json.loads(result) if isinstance(result, str) else result
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return fail("Cloud sync failed. Your local changes are still saved in this browser.", 503)
    if outcome.get("conflict"):
        return jsonify(outcome["stored"])
    return jsonify(rev=outcome["rev"])


@app.post("/api/analytics")
def analytics():
    if not URL:
        return fail("The database is not set up yet.", 503)
    d = request.get_json(silent=True) or {}
    user = db("GET", "t:" + str(d.get("token", "")))
    if not user:
        return fail("Please log in again.", 401)
    try:
        saved = json.loads(db("GET", "plan:" + user) or '{"rev":0,"plan":null}')
        plan = saved.get("plan") or {}
    except (ValueError, TypeError):
        return fail("Cloud plan data is unreadable.", 500)
    subs = plan.get("subs") if isinstance(plan.get("subs"), list) else []
    total = completed = 0
    subject_stats = []
    for sub in subs:
        items = [i for i in (sub.get("items") or []) if isinstance(i, dict) and not i.get("dup")]
        done = sum(bool(i.get("done")) for i in items)
        total += len(items)
        completed += done
        subject_stats.append({"name": str(sub.get("name", "Subject"))[:100], "total": len(items), "completed": done,
                              "percent": round(done * 100 / len(items)) if items else 0})
    ticks = plan.get("ticks") if isinstance(plan.get("ticks"), list) else []
    days = sorted({str(x) for x in ticks if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x))})[-90:]
    return jsonify(revision=saved.get("rev", 0), total=total, completed=completed,
                   percent=round(completed * 100 / total) if total else 0,
                   active_days=len(days), activity_days=days, subjects=subject_stats)


@app.post("/api/backup")
def backups():
    if not URL:
        return fail("The database is not set up yet.", 503)
    d = request.get_json(silent=True) or {}
    user = db("GET", "t:" + str(d.get("token", "")))
    if not user:
        return fail("Please log in again.", 401)
    plan_key, backup_key = "plan:" + user, "backups:" + user
    op = d.get("op", "export")
    if op == "export":
        raw = db("GET", plan_key)
        saved = json.loads(raw) if raw else {"rev": 0, "plan": None}
        return jsonify(backup={"app": "Finals Planner", "version": 1, "exportedAt": int(time.time()),
                               "revision": saved.get("rev", 0), "plan": saved.get("plan")})
    if op == "list":
        entries = db("LRANGE", backup_key, 0, 4) or []
        return jsonify(backups=[json.loads(x) for x in entries])
    if op == "restore":
        backup = d.get("backup")
        if not isinstance(backup, dict) or backup.get("app") != "Finals Planner" or not isinstance(backup.get("plan"), dict):
            return fail("Invalid Finals Planner backup file.")
        if not isinstance(d.get("rev"), int) or d["rev"] < 0:
            return fail("Invalid plan revision.")
        restore_script = r"""local raw = redis.call('GET', KEYS[1])
local current = {rev=0, plan=cjson.null}
if raw then current = cjson.decode(raw) end
if tonumber(current.rev or 0) ~= tonumber(ARGV[1]) then
  return cjson.encode({conflict=true, stored=current})
end
if current.plan ~= cjson.null and current.plan ~= nil then
  redis.call('LPUSH', KEYS[2], cjson.encode({rev=current.rev, plan=current.plan, savedAt=ARGV[3]}))
  redis.call('LTRIM', KEYS[2], 0, 4)
end
local restored = {rev=tonumber(current.rev or 0)+1, plan=cjson.decode(ARGV[2])}
redis.call('SET', KEYS[1], cjson.encode(restored))
return cjson.encode({conflict=false, rev=restored.rev})"""
        try:
            result = db("EVAL", restore_script, 2, plan_key, backup_key, d["rev"],
                        json.dumps(backup["plan"], separators=(",", ":")), str(int(time.time())))
            outcome = json.loads(result) if isinstance(result, str) else result
        except (requests.RequestException, ValueError, TypeError, KeyError):
            return fail("Cloud restore failed. Your current plan was not intentionally overwritten.", 503)
        if outcome.get("conflict"):
            return jsonify(conflict=True, stored=outcome["stored"]), 409
        return jsonify(ok=True, rev=outcome["rev"])
    return fail("Unknown backup operation.")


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
