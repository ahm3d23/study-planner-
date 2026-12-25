"""Reads the first pages of each course PDF to find what topic it covers."""
import io, re, threading, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin
import requests
from pypdf import PdfReader
from requests_ntlm import HttpNtlmAuth

STOP = set("lecture slides tutorial exercise worksheet sheet quiz midterm final exam homework assignment practice chapter introduction part the and for with of to in on a an university cairo german guc faculty dr prof semester winter spring".split())
local = threading.local()


def words(text):
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in STOP}


def read(job, auth, deadline):
    title, url = job
    pages = 8 if re.search(r"quiz|mid|final|exam", title, re.I) else 2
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
        return title, "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages[:pages])[:8000]
    except Exception:
        return title, ""


def scan(courses, links, auth, base):
    """Adds course['meta'] = {title: {'name': topic, 'covers': [lecture titles]}}."""
    jobs = [(t, urljoin(base, u)) for t, u in links.items() if urljoin(base, u).startswith("https://cms.guc.edu.eg/")]
    deadline = time.time() + 150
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
