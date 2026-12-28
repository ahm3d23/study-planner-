"""Turns a CMS course page into a clean course outline, using CMS's own type labels."""
import re
from bs4 import BeautifulSoup


def num(pattern, text):
    m = re.search(pattern, text, re.I)
    return int(m.group(1)) if m else None


def cards(html):
    """Every file on the page, oldest week first."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for el in soup.find_all(string=re.compile(r"Week:\s*\d{4}-\d{1,2}-\d{1,2}")):
        week = tuple(map(int, re.findall(r"\d+", el)))
        box = el.parent
        while box and not box.select_one(".card-body"):
            box = box.parent
        for card in box.select(".card-body") if box else []:
            head = card.select_one("div[id^=content]")
            link = card.select_one("a[href]")
            if not head or not link:
                continue
            text = " ".join(head.get_text(" ", strip=True).split())
            m = re.match(r"(\d+)\s*-\s*(.*)\(([^()]*)\)\s*$", text)
            if m:
                out.append({"week": week, "pos": int(m[1]), "title": m[2].strip(), "type": m[3].strip(), "url": link["href"]})
    return sorted(out, key=lambda c: (c["week"], c["pos"]))


def classify(c):
    t, kind = c["title"], c["type"].lower()
    if kind == "other" or "announcement" in t.lower():
        return None
    if re.match(r"solution", t, re.I):
        return "solution"
    if re.search(r"\b(mt|mid-?term)\b|m\.t\.", t, re.I):
        return "midterm-extra" if re.search("formula|revision", t, re.I) else "midterm"
    if re.search(r"\bfinal\b", t, re.I) and kind != "vod":
        return "final-extra" if re.search("formula|revision", t, re.I) else "final"
    if kind == "vod":
        return "revision-vod" if re.search("revision", t, re.I) else "vod"
    if kind.startswith("lecture") or (kind == "supplementary notes" and re.match(r"lecture", t, re.I)):
        return "lecture" if kind == "lecture slides" else "lecture-notes"
    if kind == "supplementary notes":
        return "summary"
    if kind.startswith("assignment"):
        return "assignment"
    if kind == "quiz":
        return "quiz"
    if re.match(r"home-?work", t, re.I):
        return "homework"
    return "worksheet"


# rank: 0 lecture, 1 exercise, 2 worksheet, 3 homework, 4 assignment, 5 quiz, 6 midterm, 7 final
RANK = {"lecture": 0, "worksheet": 2, "homework": 3, "assignment": 4, "quiz": 5, "midterm": 6, "final": 7}

# Courses whose CMS repeats topics under several names get a checked layout:
# (topic, lecture file, practice files in order)
LAYOUTS = {"PHYS101": [
    ("Vectors", r"Lecture 1 - ", [r"Sheet 1$"]),
    ("Motion in 1D and 2D", r"Lecture 2 - ", [r"Sheet 2$"]),
    ("Newton's laws", r"Lecture 4 - ", []),
    ("Friction and Resistive Forces", r"Lecture 5 - ", [r"Forces$", r"Sheet 3$", r"Extra sheet 1"]),
    ("Circular Motion & Gravitation", r"Lecture 6 - ", [r"Sheet 4$", r"Quiz I - "]),
    ("Work and Energy I", r"Lecture 7 - ", [r"Sheet 5$"]),
    ("Work and Energy II, Conservation of Energy", r"Lecture 8 - Work", [r"Sheet 6$", r"Revision Sheet", r"Midterm Sample$"]),
    ("Momentum and collisions", r"Lecture 9 - Momentum", [r"Sheet 7$", r"Extra sheet 2"]),
    ("The centre of mass", r"Ch\. ?9-B", [r"Quiz II - Sample \d$"]),
    ("Rotational Motion, Part 1", r"Lecture 11 - ", [r"Sheet 8$"]),
    ("Rotational Motion, Part 2", r"Rotational Motion of Rigid Bodies - Part 2", [r"Sheet 9$"]),
    ("Angular momentum", r"Angular momentum$", [r"Sheet 10$"]),
    ("Equilibrium", r"(L ?14 )?Equilibrium$", []),
    ("Elasticity", r"Elasticity$", []),
]}


def is_solution(c):
    return c["type"].lower() != "exam solution" and bool(re.search("solution", c["title"], re.I)) and not re.search("with (its )?solution", c["title"], re.I)


def finish(topics):
    """[(name, [(rank, title)])] -> study items in order."""
    out, seen = [], set()
    for p, (name, files) in enumerate(t for t in topics if t[1]):
        for r, title in sorted(files, key=lambda f: f[0] if f[0] < 5 else f[0] + 10):
            if (r, title) not in seen:
                seen.add((r, title))
                out.append({"t": title, "r": r, "p": p, "o": len(out), "topic": name})
    return out


def layout(found, table):
    live = [c for c in found if not is_solution(c) and c["type"].lower() != "other"]
    topics = []
    for name, lecture, practice in table:
        files = []
        main = [c for c in live if re.match(lecture, c["title"], re.I)]
        slides = [c for c in main if c["type"].lower() == "lecture slides"] or [c for c in main if c["type"].lower().startswith("lecture")]
        if slides:
            files.append((0, slides[0]["title"]))
        files += [(1, c["title"]) for c in main if c["type"].lower() == "exercise"]
        for pattern in practice:
            for c in live:
                if re.match(pattern, c["title"], re.I):
                    r = 5 if "Quiz" in c["title"] else 6 if "Midterm" in c["title"] else 2
                    files.append((r, c["title"]))
        topics.append((name, files))
    patterns = [x for _, lecture, practice in table for x in [lecture, *practice]]
    for c in live:
        new = re.match(r"(lecture \d+ - |sheet \d+$)", c["title"], re.I) and not any(re.match(x, c["title"], re.I) for x in patterns)
        if new:
            topics.append((c["title"], [(0 if c["title"].lower().startswith("lecture") else 2, c["title"])]))
    return finish(topics)


def outline(html, course=""):
    """Study items for one course page, in the order they should be done."""
    found = cards(html)
    for code, table in LAYOUTS.items():
        if code in course:
            return layout(found, table)
    teaching = {c["week"] for c in found if classify(c) == "lecture"}
    files, seen = [], set()
    for c in sorted(found, key=lambda c: (c["week"] not in teaching, c["week"], c["pos"])):
        k = classify(c)
        key = re.sub(r"\W", "", c["title"].lower())
        if k in RANK and not is_solution(c) and key not in seen:
            seen.add(key)
            files.append({**c, "kind": k})
    files.sort(key=lambda c: (c["week"], c["pos"]))
    topics = {}
    slides = [c for c in files if c["kind"] == "lecture"]
    if not slides:  # some courses only post lecture notes
        slides = [{**c, "kind": "lecture"} for c in found if classify(c) == "lecture-notes"]
        files += slides
    for c in slides:
        n = num(r"lecture\s*(\d+)", c["title"])
        name = re.sub(r"^lecture\s*\d+\s*[-:]?\s*", "", c["title"], flags=re.I) or f"Lecture {n}"
        key = n or name.lower()
        topics.setdefault(key, {"n": n, "name": name, "week": c["week"], "pos": c["pos"], "files": []})["files"].append((0, c["title"]))
    sheet_week = {}
    for c in files:
        if s := num(r"(?:sheet|home-?work)\s*(\d+)", c["title"]):
            sheet_week.setdefault(s, c["week"])
    for c in files:
        if c["kind"] == "lecture":
            continue
        n = num(r"practice assignment\s*(\d+)", c["title"])
        if n not in topics:
            n = num(r"\blec(?:ture)?\.?\s*(\d+)", c["title"])  # "Lecture 2 extra practice"
        if n not in topics:
            s = num(r"(?:sheet|home-?work)\s*(\d+)", c["title"])
            week = sheet_week.get(s, c["week"])
            earlier = [k for k, t in topics.items() if t["week"] <= week]
            n = max(earlier or topics, key=lambda k: (topics[k]["week"], topics[k]["pos"]))
        topics[n]["files"].append((RANK[c["kind"]], c["title"]))
    return finish([(t["name"], t["files"]) for t in sorted(topics.values(), key=lambda t: (t["week"], t["n"] or 0, t["pos"]))])
