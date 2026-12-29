import re


def procedure(t, treatment=""):
    rules = [
        ("cosmetic", r"rhinoplasty|cosmetic|appearance|nose shape"),
        ("experimental", r"experimental|investigational|stem[- ]cell|unproven"),
        ("bariatric", r"bariatric"),
        ("chemo", r"chemotherapy|chemmotherapy"),
        ("tkr", r"total knee replacement|\btkr\b"),
        ("arthroscopy", r"arthroscopy"),
        ("knee_surgery", r"knee surgery"),
        ("mri", r"\bmri\b"),
        ("ct", r"\bct\b"),
        ("physiotherapy", r"physiotherapy|physical therapy"),
    ]
    for source in ((treatment or "").lower(), (t or "").lower()):
        if not source:
            continue
        for k, p in rules:
            if re.search(p, source):
                return k
    return "unknown"


MISSING = r"\bno (imaging|history|details)\b|not provided|no details"
