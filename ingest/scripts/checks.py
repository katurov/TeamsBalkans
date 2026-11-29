#!/usr/bin/env python3
"""Graph quality checks over a local N-Triples dump (dangling IRIs, missing names, date formats, quotes).

Does not write to Fuseki or Weaviate.

  python3 scripts/checks.py --nt peoplebalkans.nt
  GRAPH_NT=peoplebalkans.nt python3 scripts/checks.py --out checks_out.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import pyoxigraph as ox

from graph_store import BASE, PREFIXES, add_nt_arg, load_store, require_nt

B = BASE
SO = "https://schema.org/"
PB = B + "ontology/"
RDFT = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"


def sh(x: str) -> str:
    return (
        x.replace(B, "")
        .replace(SO, "schema:")
        .replace("http://www.w3.org/1999/02/22-rdf-syntax-ns#", "rdf:")
    )


def run(store: ox.Store) -> dict:
    S = store
    subj = defaultdict(lambda: defaultdict(list))
    for q in S:
        subj[q.subject.value][q.predicate.value].append(q.object)
    R = {}
    types = {s: {o.value for o in d.get(RDFT, [])} for s, d in subj.items()}
    objs = Counter()
    refs = defaultdict(set)
    for s, d in subj.items():
        for p, os_ in d.items():
            if p == RDFT:
                continue
            for o in os_:
                if isinstance(o, ox.NamedNode) and o.value.startswith(B) and not o.value.startswith(B + "ontology/"):
                    if o.value not in subj:
                        objs[o.value] += 1
                        refs[o.value].add((sh(s), sh(p)))
    R["dangling"] = [(sh(k), v, sorted(refs[k])[:3]) for k, v in objs.most_common()]
    ent = [s for s in subj if s.startswith(B + "entity/")]

    def has(s, *ps):
        return any(subj[s].get(p) for p in ps)

    R["no_type"] = [sh(s) for s in ent if not subj[s].get(RDFT)]
    R["no_name"] = [
        sh(s)
        for s in ent
        if not has(s, SO + "name", "http://www.w3.org/2000/01/rdf-schema#label", SO + "headline")
    ]
    majorT = {SO + "Person", SO + "Organization", SO + "Event", PB + "Talk", SO + "Place"}
    R["no_desc"] = [
        sh(s)
        for s in ent
        if types.get(s, set()) & majorT
        and not has(s, SO + "description", "http://www.w3.org/2000/01/rdf-schema#comment", SO + "jobTitle")
    ]
    nodesc_by = Counter()
    for s in ent:
        t = types.get(s, set()) & majorT
        if t and not has(s, SO + "description", "http://www.w3.org/2000/01/rdf-schema#comment"):
            for x in t:
                nodesc_by[sh(x)] += 1
    R["no_desc_by_type"] = dict(nodesc_by)
    R["dual_type_person"] = sum(1 for s, t in types.items() if SO + "Person" in t and PB + "Person" in t)
    R["pb_person_without_schema"] = [
        sh(s) for s, t in types.items() if PB + "Person" in t and SO + "Person" not in t
    ]
    mv = defaultdict(list)
    for s in ent:
        for p in [SO + "startDate", SO + "endDate", SO + "location", PB + "uuid"]:
            v = subj[s].get(p, [])
            if len(set(x.value for x in v)) > 1:
                mv[sh(p)].append((sh(s), [x.value for x in v][:3]))
    R["multivalued"] = {k: (len(v), v[:4]) for k, v in mv.items()}
    nm = []
    for s in ent:
        ns = subj[s].get(SO + "name", [])
        bylang = defaultdict(set)
        for n in ns:
            bylang[n.language or ""].add(n.value)
        for l, v in bylang.items():
            if len(v) > 1:
                nm.append((sh(s), l, sorted(v)[:3]))
    R["multi_name_same_lang"] = (len(nm), nm[:8])
    bad = []
    dt = Counter()
    date_preds = [
        SO + "startDate",
        SO + "endDate",
        SO + "dateReceived",
        SO + "uploadDate",
        "http://purl.org/dc/terms/created",
        PB + "validFrom",
        SO + "datePublished",
    ]
    for s, d in subj.items():
        for p in date_preds:
            for o in d.get(p, []):
                kind = (
                    o.datatype.value.split("#")[-1] if isinstance(o, ox.Literal) else "IRI",
                    "tz"
                    if re.search(r"(Z|[+-]\d\d:\d\d)$", o.value)
                    else (
                        "date"
                        if re.fullmatch(r"\d{4}-\d\d-\d\d", o.value)
                        else ("dt" if re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+", o.value) else "OTHER")
                    ),
                )
                dt[(sh(p),) + kind] += 1
                if not re.fullmatch(
                    r"\d{4}(-\d\d(-\d\d(T\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)?)?)?)?",
                    o.value,
                ):
                    bad.append((sh(s), sh(p), o.value))
    R["date_formats"] = {"|".join(k): v for k, v in dt.items()}
    R["bad_dates"] = (len(bad), bad[:10])
    lt = Counter()
    for q in S:
        o = q.object
        if isinstance(o, ox.Literal) and o.language:
            lt[o.language] += 1
    R["langtags"] = dict(lt)
    R["accessPolicy_values"] = Counter(
        o.value if isinstance(o, ox.Literal) else sh(o.value)
        for d in subj.values()
        for o in d.get(PB + "accessPolicy", [])
    )
    R["docType_values"] = Counter(
        o.value if isinstance(o, ox.Literal) else sh(o.value)
        for d in subj.values()
        for o in d.get(PB + "docType", [])
    )
    ws = [
        (sh(q.subject.value), sh(q.predicate.value))
        for q in S
        if isinstance(q.object, ox.Literal) and (q.object.value != q.object.value.strip() or q.object.value == "")
    ]
    R["ws_literals"] = (len(ws), Counter(p for s, p in ws).most_common(8))
    fa = [s for s, t in types.items() if PB + "FactAssertion" in t]
    fi = Counter()
    for s in fa:
        d = subj[s]
        for p in ["subject", "predicate", "object", "status", "confidence"]:
            if len(d.get(PB + p, [])) != 1:
                fi["bad_card_" + p] += 1
        sb = d.get(PB + "subject", [None])[0]
        if sb is not None and sb.value not in subj:
            fi["subject_dangling"] += 1
        ob = d.get(PB + "object", [None])[0]
        if isinstance(ob, ox.NamedNode) and ob.value.startswith(B + "entity") and ob.value not in subj:
            fi["object_dangling"] += 1
        pr = d.get(PB + "predicate", [None])[0]
        if sb is not None and pr is not None and ob is not None:
            if not any(
                x == ob or (isinstance(x, ox.Literal) and isinstance(ob, ox.Literal) and x.value == ob.value)
                for x in subj.get(sb.value, {}).get(pr.value, [])
            ):
                fi["triple_not_in_graph"] += 1
        if not d.get(PB + "hasEvidenceQuote"):
            fi["no_evidence"] += 1
        fi["status:" + sh(d.get(PB + "status", [ox.Literal("none")])[0].value)] += 1
        fi["origin:" + sh(d.get(PB + "origin", [ox.Literal("none")])[0].value)] += 1
    R["fact"] = dict(fi)
    R["fact_total"] = len(fa)
    qo = [s for s, t in types.items() if PB + "QuoteOccurrence" in t]
    qi = Counter()
    qc_targets = Counter()
    for s in qo:
        d = subj[s]
        c = d.get(PB + "hasCanonicalQuote", [])
        if not c:
            qi["no_canonical"] += 1
        elif c[0].value not in subj:
            qi["canonical_dangling"] += 1
        else:
            qc_targets[c[0].value] += 1
        if not d.get("http://purl.org/dc/terms/source"):
            qi["no_source"] += 1
        elif d["http://purl.org/dc/terms/source"][0].value not in subj:
            qi["source_dangling"] += 1
        if not d.get(PB + "charOffsetStart"):
            qi["no_offset"] += 1
        ex = d.get(PB + "exactText", [ox.Literal("")])[0].value
        sl = d.get(PB + "spanLength", [None])[0]
        if sl is not None and int(sl.value) != len(ex):
            qi["spanLength_mismatch"] += 1
    R["qocc"] = dict(qi)
    R["qocc_total"] = len(qo)
    qc = [s for s, t in types.items() if PB + "CanonicalQuote" in t]
    orphan = [s for s in qc if s not in qc_targets]
    shabad = 0
    frag = []
    nocreator = 0
    names = set()
    for s, d in subj.items():
        for n in d.get(SO + "name", []) + d.get(SO + "alternateName", []):
            names.add(n.value.lower().strip())
    for s in qc:
        d = subj[s]
        t = d.get(PB + "canonicalText", [ox.Literal("")])[0].value
        h = d.get(PB + "textSha256", [None])[0]
        if h is not None and hashlib.sha256(t.encode()).hexdigest() != h.value:
            shabad += 1
        if not d.get(SO + "creator"):
            nocreator += 1
        w = len(t.split())
        if w <= 4 or t.lower().strip() in names or len(t) < 30:
            frag.append((sh(s), t[:60]))
    R["cq"] = {
        "total": len(qc),
        "orphan_no_occurrence": len(orphan),
        "sha_mismatch": shabad,
        "no_creator": nocreator,
        "fragment_le4words_or_name_or_<30ch": len(frag),
    }
    R["cq_frag_examples"] = frag[:15]
    return R


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_nt_arg(parser)
    args = parser.parse_args()
    nt = require_nt(args)
    store = load_store(nt)
    report = run(store)
    out = Path(args.out) if args.out else Path("checks_out.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    for k, v in report.items():
        if isinstance(v, list):
            print(k, len(v), v[:4])
        else:
            print(k, str(v)[:600])
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
