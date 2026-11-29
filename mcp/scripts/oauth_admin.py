#!/usr/bin/env python3
"""OAuth admin for PeopleBalkans MCP.  Run inside the container (it has the DB volume):

  cd /opt/peoplebalkans
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py list-clients
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py list-grants [--label pb-03] [--all]
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py revoke-grant g_xxx
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py revoke-label pb-03
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py delete-client pbc_xxx
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py add-client --name Gemini \\
        --redirect-uri 'https://oauth-redirect.googleusercontent.com/r/*'
  docker compose run --rm -T pb-mcp python scripts/oauth_admin.py cleanup [--days 7]

add-client never prints the secret: it is written once to <db dir>/manual_clients/<client_id>.txt (0600),
on the host: /opt/peoplebalkans/oauth/manual_clients/.  Hand it over securely and delete the file.
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pb_mcp.oauth import RedirectPolicy, Store, DEFAULT_REDIRECT_ALLOWLIST, _h  # noqa: E402

import secrets, uuid, time  # noqa: E402,E401


def ts(v):
    return dt.datetime.fromtimestamp(v, dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if v else "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("PB_OAUTH_DB", "/var/lib/pb-oauth/oauth.sqlite"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-clients")
    g = sub.add_parser("list-grants"); g.add_argument("--label"); g.add_argument("--all", action="store_true")
    sub.add_parser("revoke-grant").add_argument("grant_id")
    sub.add_parser("revoke-label").add_argument("label")
    sub.add_parser("delete-client").add_argument("client_id")
    a = sub.add_parser("add-client"); a.add_argument("--name", required=True)
    a.add_argument("--redirect-uri", action="append", required=True); a.add_argument("--public", action="store_true")
    c = sub.add_parser("cleanup"); c.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    db = Store(args.db)

    if args.cmd == "list-clients":
        rows = db.q("SELECT c.*, (SELECT COUNT(*) FROM grants g WHERE g.client_id=c.client_id AND g.revoked IS NULL) AS active "
                    "FROM clients c ORDER BY created")
        for r in rows:
            print(f"{r['client_id']}  {r['source']:6}  {r['auth_method']:19}  grants={r['active']}  "
                  f"created={ts(r['created'])}  used={ts(r['last_used'])}  name={r['name']!r}  "
                  f"redirects={','.join(json.loads(r['redirect_uris']))}")
        print(f"{len(rows)} client(s)")
    elif args.cmd == "list-grants":
        sql, a_ = "SELECT g.*, c.name FROM grants g LEFT JOIN clients c USING(client_id) WHERE 1=1", []
        if args.label:
            sql += " AND g.label=?"; a_.append(args.label)
        if not args.all:
            sql += " AND g.revoked IS NULL"
        for r in db.q(sql + " ORDER BY g.created", a_):
            print(f"{r['grant_id']}  label={r['label']}  client={r['client_id']} ({r['name']!r})  scopes={r['scopes']}  "
                  f"created={ts(r['created'])}  used={ts(r['last_used'])}  revoked={ts(r['revoked'])}")
    elif args.cmd == "revoke-grant":
        print("revoked" if db.revoke_grant(args.grant_id) else "not found / already revoked")
    elif args.cmd == "revoke-label":
        print(f"revoked {db.revoke_label(args.label)} grant(s) of {args.label}")
    elif args.cmd == "delete-client":
        print("deleted" if db.delete_client(args.client_id) else "not found")
    elif args.cmd == "add-client":
        pol = RedirectPolicy(os.environ.get("PB_OAUTH_REDIRECT_ALLOWLIST") or DEFAULT_REDIRECT_ALLOWLIST)
        bad = [u for u in args.redirect_uri if not pol.allowed(u.replace("*", "x"))]
        if bad:
            sys.exit(f"redirect URI not on PB_OAUTH_REDIRECT_ALLOWLIST: {bad}")
        cid = "pbc_" + uuid.uuid4().hex
        secret = None if args.public else "pbcs_" + secrets.token_urlsafe(32)
        db.q("INSERT INTO clients VALUES (?,?,?,?,?,?,?,NULL)",
             (cid, _h(secret) if secret else None, args.name[:100], json.dumps(args.redirect_uri),
              "none" if args.public else "client_secret_post", "manual", int(time.time())))
        print(f"client_id: {cid}")
        if secret:
            d = os.path.join(os.path.dirname(args.db), "manual_clients")
            os.makedirs(d, mode=0o700, exist_ok=True)
            p = os.path.join(d, f"{cid}.txt")
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"client_id={cid}\nclient_secret={secret}\n")
            print(f"client_secret written to {p} (host: /opt/peoplebalkans/oauth/manual_clients/{cid}.txt); not printed")
    elif args.cmd == "cleanup":
        print(db.cleanup(args.days))


if __name__ == "__main__":
    main()
