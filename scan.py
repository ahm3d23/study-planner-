"""Reads the first pages of each course PDF to find what topic it covers."""
import io, re, threading, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin
import requests
from pypdf import PdfReader
from requests_ntlm import HttpNtlmAuth

STOP = set("lecture slides tutorial exercise worksheet sheet quiz midterm final exam homework assignment practice chapter introduction part the and for with of to in on a an university cairo german guc faculty dr prof semester winter spring".split())
local = threading.local()


MID = re.compile(r"mid[\s_-]?(term|sem)", re.I)


def words(text):
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in STOP}


def read(job, auth, deadline):
    title, url = job
    pages = 10 if re.search(r"quiz|mid|final|exam", title, re.I) else 15
    if time.time() > deadline:
        return title, ""
    try:
        if not hasattr(local, "s"):
            local.s = requests.Session()
        r = local.s.get(url, auth=HttpNtlmAuth(*auth), timeout=20, stream=True)
        r.raise_for_status()
        data = r.raw.read(8_000_001, decode_content=True)
        if len(data) > 8_000_000 or not data.startswith(b"%PDF"):
            return title, ""
        return title, "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages[:pages])[:30000]
    except Exception:
        return title, ""


def scan(courses, links, auth, base):
    """Adds course['meta'] = {title: {'name': topic, 'covers': [lecture titles]}}."""
    jobs = [(t, urljoin(base, u)) for t, u in links.items() if urljoin(base, u).startswith("https://cms.guc.edu.eg/")]
    jobs.sort(key=lambda j: (not MID.search(j[0]), not re.search("lecture|chapter", j[0], re.I)))
    deadline = time.time() + 180
    with ThreadPoolExecutor(6) as pool:
        text = dict(pool.map(lambda j: read(j, auth, deadline), jobs))
    print("files:", len(jobs), "readable:", sum(bool(v) for v in text.values()))
    for c in courses:
        meta, topics = {}, {}
        for t in c["items"]:
            if re.search("lecture|chapter", t, re.I):
                head = next((l.strip() for l in text.get(t, "").split("\n") if words(l)), "")[:70]
                meta[t] = {"name": head}
                topics[t] = words(t + " " + head)
        common = {w for ws in topics.values() for w in ws if len(topics) > 2 and sum(w in o for o in topics.values()) > len(topics) / 2}
        for t in c["items"]:
            if t in topics:
                continue
            body = text.get(t, "")
            found = words(t + " " + (body if re.search("quiz|mid|final", t, re.I) else body[:400]))
            covers = [n for n, ws in topics.items() if ws - common and len((ws - common) & found) * 2 >= len(ws - common)]
            if covers:
                meta[t] = {"covers": covers}
        c["meta"] = meta
        midterm(c, text)


def midterm(c, text):
    """Which lectures do the midterm samples draw on? Compares their vocabulary."""
    mids = [t for t in c["items"] + c.get("extra", []) if MID.search(t)]
    exam = words(" ".join(text.get(t, "") for t in mids))
    lectures = {t: text.get(t, "") for t in c["items"] if re.search("lecture|chapter", t, re.I) and text.get(t)}
    vocab = {t: words(body) for t, body in lectures.items()}
    score = {}
    for t, ws in vocab.items():
        own = {w for w in ws if sum(w in other for other in vocab.values()) <= max(1, len(vocab) // 3)}
        score[t] = len(own & exam)
    best = max(score.values(), default=0)
    c["mid"] = [t for t, n in score.items() if n >= max(4, best * 0.25)]
    c["midWhy"] = ("" if c["mid"] else "no midterm sample found" if not mids else
                   "the sample has no readable text" if not exam else
                   "the lecture files could not be read" if not vocab else "no clear match with the lectures")
    print("midterm files:", len(mids), "words:", len(exam), "lectures read:", len(vocab), "matched:", len(c["mid"]))
