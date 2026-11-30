"""Validation of user SPARQL: read-only forms only, no SERVICE / FROM / LOAD, enforced LIMIT."""
from __future__ import annotations

import re
from dataclasses import dataclass

from rdflib.plugins.sparql.parser import parseQuery

from .ns import PREFIXES


class SparqlRejected(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class GuardedQuery:
    text: str           # query to send to Fuseki
    form: str           # SELECT | ASK | CONSTRUCT | DESCRIBE
    applied_limit: int | None


_FORMS = {"SelectQuery": "SELECT", "AskQuery": "ASK", "ConstructQuery": "CONSTRUCT", "DescribeQuery": "DESCRIBE"}
_STRING_OR_COMMENT = re.compile(
    r'("""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|<[^<>\s]*>|#[^\n]*)'
)


def _strip(q: str) -> str:
    """Replace strings, IRIs and comments by placeholders so keyword checks don't hit literals."""
    return _STRING_OR_COMMENT.sub(lambda m: '""' if not m.group(0).startswith("#") else " ", q)


def _add_prefixes(q: str) -> str:
    declared = {m.group(1) for m in re.finditer(r"(?i)\bPREFIX\s+([A-Za-z0-9_\-]*):", _strip_no_iri(q))}
    missing = [p for p in PREFIXES if p not in declared and re.search(rf"(?<![\w:<]){re.escape(p)}:", _strip(q))]
    if not missing:
        return q
    return "\n".join(f"PREFIX {p}: <{PREFIXES[p]}>" for p in missing) + "\n" + q


def _strip_no_iri(q: str) -> str:
    return re.sub(r'("""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|#[^\n]*)', '""', q)


def _has_node(tree, names: set[str], depth: int = 0) -> bool:
    """True if the pyparsing/rdflib parse tree contains a CompValue with one of `names`."""
    if depth > 200:
        return True  # absurdly deep nesting: treat as suspicious
    if getattr(tree, "name", None) in names:
        return True
    if isinstance(tree, dict):
        return any(_has_node(v, names, depth + 1) for v in tree.values())
    if isinstance(tree, (list, tuple)) or type(tree).__name__ == "ParseResults":
        return any(_has_node(v, names, depth + 1) for v in tree)
    return False


def guard(query: str, limit: int, max_rows: int) -> GuardedQuery:
    if not query or not query.strip():
        raise SparqlRejected("invalid_argument", "empty query")
    if len(query) > 20000:
        raise SparqlRejected("invalid_argument", "query longer than 20000 characters")
    q = _add_prefixes(query.strip())
    bare = _strip(q).upper()
    if re.search(r"\bSERVICE\b", bare):
        raise SparqlRejected("forbidden", "SERVICE (federated queries) is not allowed")
    if re.search(r"\b(INSERT|DELETE|LOAD|CLEAR|DROP|CREATE|COPY|MOVE|ADD|WITH)\b", bare) and ";" in bare or re.search(
        r"\b(INSERT\s+DATA|DELETE\s+DATA|DELETE\s+WHERE|LOAD|CLEAR|DROP|CREATE\s+(SILENT\s+)?GRAPH)\b", bare
    ):
        raise SparqlRejected("forbidden", "only SELECT / ASK / CONSTRUCT / DESCRIBE are allowed (no UPDATE)")
    if re.search(r"\bFROM\b", bare):
        raise SparqlRejected("forbidden", "FROM / FROM NAMED are not allowed: the query runs over the public PeopleBalkans graph")
    try:
        parsed = parseQuery(q)
    except Exception as e:  # pyparsing error: report line/col only
        msg = str(e).split("\n")[0][:200]
        raise SparqlRejected("invalid_query", f"SPARQL syntax error ({msg}). Hint: SELECT/ASK/CONSTRUCT/DESCRIBE are allowed; prefixes pbe:, pb:, schema: are added automatically")
    if _has_node(parsed, {"ServiceGraphPattern", "Load"}):
        raise SparqlRejected("forbidden", "SERVICE (federated queries) is not allowed")
    form = _FORMS.get(getattr(parsed[1], "name", ""), "")
    if not form:
        raise SparqlRejected("forbidden", "only SELECT / ASK / CONSTRUCT / DESCRIBE are allowed")
    applied = None
    if form != "ASK":
        want = max(1, min(int(limit or 100), max_rows))
        tail = re.search(r"\bLIMIT\s+(\d+)\s*(OFFSET\s+\d+\s*)?$", _strip(q), re.I)
        if tail:
            n = int(tail.group(1))
            if n > want:
                # replace the trailing LIMIT value
                idx = [m for m in re.finditer(r"\bLIMIT\s+\d+", q, re.I)][-1]
                q = q[: idx.start()] + f"LIMIT {want}" + q[idx.end():]
                applied = want
            else:
                applied = n
        else:
            q = q.rstrip() + f"\nLIMIT {want}"
            applied = want
    return GuardedQuery(text=q, form=form, applied_limit=applied)
