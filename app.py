"""Finals planner web app. Start: gunicorn app:app --threads 8 --timeout 180"""
import re
import time
from collections import defaultdict
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from flask import Flask, abort, jsonify, request
from requests_ntlm import HttpNtlmAuth
from werkzeug.middleware.proxy_fix import ProxyFix

BASE = "https://cms.guc.edu.eg/apps/student/"
SKIP = re.compile(r"solution|model answer|announcement|grade", re.I)
app = Flask(__name__)

LOGIN = """<form id="login" method="post"><h2>Get my courses</h2>
<label>GUC username<input name="user" required></label>
<label>Password<input name="password" type="password" required></label>
<p><small>Your password is sent to this site’s server to read your CMS courses. It is not saved. Not affiliated with GUC.</small></p>
<button>Get courses</button> <small id="status" role="status"></small></form>"""

SCRIPT = """<script>
$('imp').querySelector('label').hidden=true;
$('login').onsubmit=async e=>{
  e.preventDefault();const f=e.target,s=$('status');s.textContent='Reading CMS...';
  try{
    const r=await fetch('/import',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user:f.elements.user.value,password:f.elements.password.value})});
    const d=await r.json();f.elements.password.value='';
    if(!r.ok){s.textContent=d.error;return}
    s.textContent='Done. Enter your exam dates below.';
    $('file').onchange({target:{files:[new Blob([JSON.stringify(d)])]}});
  }catch(err){s.textContent='Import failed. Check the terminal for details.'}
};
</script>"""


app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
app.config["MAX_CONTENT_LENGTH"] = 4096
tries = defaultdict(list)  # login attempts per address, in memory only


@app.before_request
def limit():
    if request.path == "/import":
        now, ip = time.time(), request.remote_addr
        tries[ip] = [t for t in tries[ip] if now - t < 900]
        if len(tries[ip]) >= 5:
            return jsonify(error="Too many tries. Wait 15 minutes."), 429
        tries[ip].append(now)


@app.after_request
def headers(r):
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Strict-Transport-Security"] = "max-age=31536000"
    return r


@app.get("/")
def home():
    html = Path(__file__).with_name("planner.html").read_text(encoding="utf-8")
    html = html.replace('<form id="imp">', LOGIN + '<form id="imp">')
    return html.replace("</body>", SCRIPT + "</body>")


@app.post("/import")
def import_courses():
    data = request.get_json()
    session = requests.Session()
    session.auth = HttpNtlmAuth(data["user"].strip() + "@student.guc.edu.eg", data["password"])

    def page(path):
        r = session.get(BASE + path, timeout=30)
        r.raise_for_status()
        return BeautifulSoup(r.text, "html.parser")

    courses = []
    try:
        for row in page("HomePageStn.aspx").select("tr"):
            c = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(c) < 6 or not (c[4].isdigit() and c[5].isdigit()):
                continue
            items = []
            for card in page(f"CourseViewStn.aspx?id={c[4]}&sid={c[5]}").select(".card-body"):
                box = card.select_one("div[id^=content]")
                title = " ".join(box.get_text(" ", strip=True).split()) if box else ""
                if title and not SKIP.search(title) and title not in items:
                    items.append(title)
            if items:
                courses.append({"name": c[1], "items": items[::-1]})
    except requests.RequestException as e:
        code = getattr(e.response, "status_code", None)
        msg = "Wrong username or password." if code == 401 else "Could not reach CMS. Try again."
        return jsonify(error=msg), 502
    if not courses:
        return jsonify(error="No content found. The CMS layout may differ from what the app expects."), 502
    return jsonify(courses)
