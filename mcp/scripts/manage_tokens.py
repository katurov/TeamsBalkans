#!/usr/bin/env python3
"""Manage MCP bearer tokens (stdlib only; run on the host as the service user). Never prints tokens.

    python3 app/scripts/manage_tokens.py generate --count 10 --prefix pb   # new set pb-01..pb-10
    python3 app/scripts/manage_tokens.py add pb-11
    python3 app/scripts/manage_tokens.py revoke pb-03       # also revokes all OAuth grants of pb-03
    python3 app/scripts/manage_tokens.py list

Hashes (SHA-256) -> /opt/peoplebalkans/auth/tokens.json (read by the server, reloaded within seconds).
Plain tokens    -> /opt/peoplebalkans/TOKENS.txt (chmod 600, give them out from there).
"""
import argparse
import hashlib
import json
import os
import secrets
import sys
from datetime import datetime, timezone

BASE = os.environ.get("PB_BASE", "/opt/peoplebalkans")
HASHES = os.path.join(BASE, "auth", "tokens.json")  # dir is bind-mounted, so atomic replace is visible
PLAIN = os.path.join(BASE, "TOKENS.txt")
OAUTH_DB = os.path.join(BASE, "oauth", "oauth.sqlite")


def revoke_oauth(label: str) -> int:
    """Mark every OAuth grant/token of this label revoked (the server also refuses them as soon as
    the label disappears from tokens.json; this makes it permanent even if the label is re-added)."""
    if not os.path.exists(OAUTH_DB):
        return 0
    import sqlite3
    import time
    db = sqlite3.connect(OAUTH_DB, timeout=10)
    try:
        now = int(time.time())
        with db:
            n = db.execute("UPDATE grants SET revoked=? WHERE label=? AND revoked IS NULL", (now, label)).rowcount
            db.execute("UPDATE tokens SET revoked=? WHERE label=? AND revoked IS NULL", (now, label))
        return n
    finally:
        db.close()


def load():
    if os.path.exists(HASHES):
        return json.load(open(HASHES, encoding="utf-8"))
    return {"tokens": []}


def save(data):
    os.makedirs(os.path.dirname(HASHES), mode=0o755, exist_ok=True)
    tmp = HASHES + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o644)  # hashes only; must be readable by the container user
    os.replace(tmp, HASHES)


def write_plain(lines, mode):
    fd = os.open(PLAIN, os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if mode == "w" else os.O_APPEND), 0o600)
    with os.fdopen(fd, "a" if mode == "a" else "w", encoding="utf-8") as f:
        f.write("".join(lines))
    os.chmod(PLAIN, 0o600)


def strip_plain(label):
    if not os.path.exists(PLAIN):
        return
    keep = [l for l in open(PLAIN, encoding="utf-8") if not l.startswith(label + " ")]
    write_plain(keep, "w")


def new_entry(label):
    tok = secrets.token_urlsafe(32)
    return tok, {"label": label, "sha256": hashlib.sha256(tok.encode()).hexdigest(),
                 "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--count", type=int, default=10)
    g.add_argument("--prefix", default="pb")
    g.add_argument("--force", action="store_true", help="replace an existing set")
    sub.add_parser("add").add_argument("label")
    sub.add_parser("revoke").add_argument("label")
    sub.add_parser("list")
    a = ap.parse_args()
    data = load()
    labels = [t["label"] for t in data["tokens"]]
    if a.cmd == "generate":
        if labels and not a.force:
            sys.exit("tokens.json already has tokens; use add/revoke or --force")
        data, lines = {"tokens": []}, ["# PeopleBalkans MCP tokens: <label> <token>. SECRET. Header: Authorization: Bearer <token>\n"]
        for i in range(1, a.count + 1):
            label = f"{a.prefix}-{i:02d}"
            tok, e = new_entry(label)
            data["tokens"].append(e)
            lines.append(f"{label} {tok}\n")
        write_plain(lines, "w")
        save(data)
        print(f"generated {a.count} tokens: {a.prefix}-01..{a.prefix}-{a.count:02d}; plain -> {PLAIN}, hashes -> {HASHES}")
    elif a.cmd == "add":
        if a.label in labels:
            sys.exit(f"{a.label} already exists")
        tok, e = new_entry(a.label)
        data["tokens"].append(e)
        write_plain([f"{a.label} {tok}\n"], "a")
        save(data)
        print(f"added {a.label}; token appended to {PLAIN}")
    elif a.cmd == "revoke":
        if a.label not in labels:
            sys.exit(f"{a.label} not found")
        data["tokens"] = [t for t in data["tokens"] if t["label"] != a.label]
        save(data)
        strip_plain(a.label)
        try:
            n = revoke_oauth(a.label)
        except Exception as e:  # tokens.json is already updated, so OAuth access is cut anyway
            n = f"? ({type(e).__name__}; access is still refused because the label is gone)"
        print(f"revoked {a.label} (hash removed; server reloads tokens.json within seconds, restart optional); "
              f"OAuth grants revoked: {n}")
    else:
        for t in data["tokens"]:
            print(t["label"], t.get("created", ""))


if __name__ == "__main__":
    main()
