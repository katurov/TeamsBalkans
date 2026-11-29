#!/usr/bin/env python3
"""Find likely duplicate entities (same name/alias/slug) in a local N-Triples dump.

Does not write to Fuseki or Weaviate. Groups already linked with owl:sameAs or
owl:differentFrom are skipped.

  python3 scripts/dups.py --nt peoplebalkans.nt
  GRAPH_NT=peoplebalkans.nt python3 scripts/dups.py --out dups.json
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import defaultdict

from graph_store import PREFIXES, add_nt_arg, load_store, require_nt

B = "https://teamsbalkans.teamof.top/entity/"
CY = dict(
    zip(
        "абвгдђежзијклљмнњопрстћуфхцчџшыэюяёй",
        "a b v g d dj e zh z i j k l lj m n nj o p r s t c u f h c c dz s y e yu ya e y".split(),
    )
)
CY.update({"ш": "sh", "ч": "ch", "щ": "sch", "ц": "ts", "х": "kh", "ж": "zh", "ь": "", "ъ": ""})


def norm(n: str) -> str:
    n = n.lower()
    n = "".join(CY.get(c, c) for c in n)
    n = unicodedata.normalize("NFKD", n)
    n = "".join(c for c in n if not unicodedata.combining(c))
    n = n.replace("đ", "dj")
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"(kh|h)", "h", n)
    n = re.sub(r"(sh|s)", "s", n)
    n = re.sub(r"(ch|c|ts|tch)", "c", n)
    n = re.sub(r"(zh|z)", "z", n)
    n = re.sub(r"(ij|iy|yi|j|y|ii)", "i", n)
    n = re.sub(r"(.)\1", r"\1", n)
    toks = sorted(
        t
        for t in n.split()
        if t not in ("dr", "mr", "ms", "prof", "doo", "d", "o", "llc", "inc", "ltd", "the")
    )
    return " ".join(toks)


def run(store, cls: str):
    keys = defaultdict(set)
    names = defaultdict(set)
    q = (
        PREFIXES
        + f"SELECT ?s ?n WHERE {{ ?s a {cls} . {{?s schema:name ?n}} UNION {{?s schema:alternateName ?n}} UNION {{?s rdfs:label ?n}} }}"
    )
    for r in store.query(q):
        s = r["s"].value
        n = r["n"].value
        if not s.startswith(B):
            continue
        names[s].add(n)
        k = norm(n)
        if k:
            keys[k].add(s)
    for s in names:
        keys["slug:" + norm(s[len(B) :].split("_", 1)[-1].replace("_", " "))].add(s)
    par = {s: s for s in names}

    def f(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x

    for k, ss in keys.items():
        ss = list(ss)
        for a in ss[1:]:
            par[f(a)] = f(ss[0])
    groups = defaultdict(set)
    for s in names:
        groups[f(s)].add(s)
    same = set()
    for r in store.query(
        PREFIXES
        + "SELECT ?a ?b WHERE {?a owl:sameAs|owl:differentFrom ?b}"
    ):
        same.add((r["a"].value, r["b"].value))
        same.add((r["b"].value, r["a"].value))
    out = []
    for g in groups.values():
        if len(g) > 1:
            g = sorted(g)
            if all((a, b) in same for a in g for b in g if a != b):
                continue
            out.append([(x[len(B) :], sorted(names[x])[:3]) for x in g])
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_nt_arg(parser)
    args = parser.parse_args()
    store = load_store(require_nt(args))
    res = {}
    for cls in ["schema:Person", "schema:Organization", "schema:Place", "schema:Event"]:
        r = run(store, cls)
        res[cls] = r
        print(cls, len(r), "groups,", sum(len(g) for g in r), "entities")
        for g in r[:6]:
            print("   ", g)
    from pathlib import Path
    out = Path(args.out) if args.out else Path("dups.json")
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
