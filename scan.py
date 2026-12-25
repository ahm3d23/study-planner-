"""Reads course PDFs to find what each covers. Results are cached and shared, so later logins are fast."""
import hashlib, io, json, re, threading, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin
import requests
from pypdf import PdfReader
from requests_ntlm import HttpNtlmAuth

STOP = set("lecture slides tutorial exercise worksheet sheet quiz midterm final exam homework assignment practice chapter introduction summary solution question the part and for with of to in on an university cairo german guc faculty dr prof semester winter spring find given following answer".split())
MID = re.compile(r"mid[\s_-]?(term|sem)", re.I)
EMPTY = {"h": "", "s": [], "w": []}
local = threading.local()


def words(text):
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in STOP}


def read(job, auth, deadline, cache):
    title, url = job
    key = "scan2:" + hashlib.sha256(url.encode()).hexdigest()
    try:
        saved = cache and cache("GET", key)
        if saved:
            return title, json.loads(saved)
        if time.time() > deadline:
            return title, EMPTY
        if not hasattr(local, "s"):
            local.s = requests.Session()
        r = local.s.get(url, auth=HttpNtlmAuth(*auth), timeout=12, stream=True)
        r.raise_for_status()
        data = r.raw.read(8_000_001, decode_content=True)
        if len(data) > 8_000_000 or not data.startswith(b"%PDF"):
            return title, EMPTY
        text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages[:6])[:12000]
        out = {"h": next((l.strip() for l in text.split("\n") if words(l)), "")[:70],
               "s": sorted(words(text[:400])), "w": sorted(words(text))}
        if cache:
            cache("SET", key, json.dumps(out), "EX", 1209600)
        return title, out
    except Exception:
        return title, EMPTY


def scan(courses, links, auth, base, cache=None):
    jobs = [(t, urljoin(base, u)) for t, u in links.items() if urljoin(base, u).startswith("https://cms.guc.edu.eg/")]
    jobs.sort(key=lambda j: (not MID.search(j[0]), not re.search("lecture|chapter", j[0], re.I)))
    deadline = time.time() + 75
    with ThreadPoolExecutor(12) as pool:
        files = dict(pool.map(lambda j: read(j, auth, deadline, cache), jobs))
    print("files:", len(jobs), "readable:", sum(bool(v["w"]) for v in files.values()))
    for c in courses:
        meta, topics = {}, {}
        for t in c["items"]:
            if re.search("lecture|chapter", t, re.I):
                head = files.get(t, EMPTY)["h"]
                meta[t] = {"name": head}
                topics[t] = words(t + " " + head)
        common = {w for ws in topics.values() for w in ws if len(topics) > 2 and sum(w in o for o in topics.values()) > len(topics) / 2}
        for t in c["items"]:
            if t in topics:
                continue
            f = files.get(t, EMPTY)
            found = words(t) | set(f["w"] if re.search("quiz", t, re.I) or MID.search(t) else f["s"])
            covers = [n for n, ws in topics.items() if ws - common and len((ws - common) & found) * 2 >= len(ws - common)]
            if covers:
                meta[t] = {"covers": covers}
        c["meta"] = meta
        midterm(c, files)


def midterm(c, files):
    """The midterm covers a prefix of the course: find where the shared vocabulary drops off."""
    mids = [t for t in c["items"] + c.get("extra", []) if MID.search(t)]
    exam = {w for t in mids for w in files.get(t, EMPTY)["w"]}
    vocab = {t: set(files[t]["w"]) for t in c["items"] if re.search("lecture|chapter", t, re.I) and files.get(t, EMPTY)["w"]}
    frac = []
    for ws in vocab.values():
        own = {w for w in ws if sum(w in o for o in vocab.values()) <= max(1, len(vocab) // 3)}
        frac.append(len(own & exam) / max(8, len(own)))
    cut, best, total = 0, 0, 0
    for i, f in enumerate(frac):
        total += f - max(frac) * 0.4
        if total > best:
            cut, best = i + 1, total
    if cut > len(vocab) * 0.85:  # a midterm never covers the whole course
        cut = 0
    c["mid"] = list(vocab)[:cut]
    c["midWhy"] = ("" if cut else "no midterm sample found" if not mids else "the sample has no readable text"
                   if not exam else "the lecture files could not be read" if not vocab else "no clear match with the lectures")
    print("midterm files:", len(mids), "words:", len(exam), "lectures read:", len(vocab), "covered:", cut)
