"""Text normalisation: transliteration (ru / sr Cyrillic -> Latin), diacritics folding, tokens."""
from __future__ import annotations

import re
import unicodedata

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "dj", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n", "њ": "nj", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "ћ": "c", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "џ": "dz", "ш": "sh",
    "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya", "є": "e", "і": "i", "ї": "i",
}


def fold(s: str) -> str:
    """lowercase, transliterate Cyrillic, strip diacritics, collapse non-alnum to spaces."""
    s = (s or "").lower().replace("đ", "dj")
    s = "".join(_CYR.get(c, c) for c in s)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def fold_variants(s: str) -> set[str]:
    """Some Latin spellings of Russian names differ (kh/h, ts/c, y/j). Return a few normalised variants."""
    f = fold(s)
    out = {f}
    out.add(f.replace("kh", "h"))
    out.add(f.replace("ts", "c"))
    return {x for x in out if x}


STOP = set("the a an of and or in on at to for with by from is are was what who where when how which "
           "и в на по с о об для что кто где когда как это из у к за про "
           "i u na za od do sa je da li".split())


def tokens(s: str) -> list[str]:
    return [t for t in fold(s).split() if t and t not in STOP and len(t) > 1]


def snippet(text: str, n: int = 300) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


CITY_SYNONYMS = {
    "belgrade": {"belgrade", "beograd", "beogradu"},
    "novi sad": {"novi sad", "novom sadu"},
    "nis": {"nis", "nish"},
    "kragujevac": {"kragujevac"},
    "subotica": {"subotica"},
    "podgorica": {"podgorica"},
    "budva": {"budva"},
    "zagreb": {"zagreb"},
    "sarajevo": {"sarajevo"},
    "ljubljana": {"ljubljana"},
    "skopje": {"skopje", "skoplje"},
    "sofia": {"sofia", "sofija"},
    "bucharest": {"bucharest", "bukurest"},
    "online": {"online", "onlajn", "virtual", "zoom", "youtube"},
}


def city_keys(q: str) -> set[str]:
    f = fold(q)
    for key, syn in CITY_SYNONYMS.items():
        if f in syn or f == key:
            return syn | {key}
    return {f}
