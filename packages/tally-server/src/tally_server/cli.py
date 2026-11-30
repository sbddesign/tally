"""`tally-server` command line."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import __version__
from .settings import Settings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tally-server", description="tally server: API + web UI over an hledger journal")
    ap.add_argument("--version", action="version", version=f"tally-server {__version__}")
    ap.add_argument("--book", default=os.environ.get("TALLY_BOOK") or None, help="book ID (default: $TALLY_BOOK)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve", help="run the HTTP server")
    sub.add_parser("init", help="create the journal directory layout and the database")

    p_books = sub.add_parser("books", help="list, create or rename books")
    books_sub = p_books.add_subparsers(dest="books_cmd", required=True)
    books_sub.add_parser("list")
    books_sub.add_parser("create").add_argument("name")
    rename = books_sub.add_parser("rename")
    rename.add_argument("book_id")
    rename.add_argument("name")

    p_tool = sub.add_parser("tool", help="call an accounting tool directly (no model, no HTTP)")
    p_tool.add_argument("name")
    p_tool.add_argument("kv", nargs="*", help="key=value arguments")

    p_acct = sub.add_parser("accounts", help="manage account declarations")
    acct_sub = p_acct.add_subparsers(dest="acct_cmd", required=True)
    acct_sub.add_parser("list")
    p_add = acct_sub.add_parser("add")
    p_add.add_argument("names", nargs="+")

    p_sync = sub.add_parser("sync", help="connector sync")
    sync_sub = p_sync.add_subparsers(dest="sync_cmd", required=True)
    p_run = sync_sub.add_parser("run")
    p_run.add_argument("connector_id")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--from", dest="from_date", help="YYYY-MM-DD backfill start")
    sync_sub.add_parser("rebuild-index")
    sync_sub.add_parser("list")

    p_conn = sub.add_parser("connectors", help="manage connectors")
    conn_sub = p_conn.add_subparsers(dest="conn_cmd", required=True)
    conn_sub.add_parser("list")
    p_cadd = conn_sub.add_parser(
        "add", help="register a connector from an existing secret (e.g. a SimpleFIN access URL)"
    )
    p_cadd.add_argument("connector_id")
    p_cadd.add_argument("--kind", required=True)
    p_cadd.add_argument("--name", default=None)
    p_cadd.add_argument(
        "--secret",
        default=None,
        help="the connector secret, or @/path/to/file to read it from a file (not needed for --kind filedrop)",
    )
    p_cadd.add_argument("--dir", default=None, help="filedrop only: inbox directory (default $TALLY_INBOX_DIR/<id>)")
    p_crm = conn_sub.add_parser(
        "remove", help="forget a connector: its links, staged data and secret (the journal keeps what it imported)"
    )
    p_crm.add_argument("connector_id")

    p_files = sub.add_parser("files", help="the file inbox of a filedrop connector")
    files_sub = p_files.add_subparsers(dest="files_cmd", required=True)
    p_flist = files_sub.add_parser("list")
    p_flist.add_argument("connector_id")
    p_fadd = files_sub.add_parser("add", help="copy files into an account folder of the inbox")
    p_fadd.add_argument("connector_id")
    p_fadd.add_argument("account", help="account folder (becomes the external account id)")
    p_fadd.add_argument("paths", nargs="+")

    p_sf = sub.add_parser("simplefin", help="SimpleFIN Bridge setup")
    sf_sub = p_sf.add_subparsers(dest="sf_cmd", required=True)
    p_claim = sf_sub.add_parser(
        "claim", help="exchange a one-time setup token for an access URL and register the connector"
    )
    p_claim.add_argument("setup_token")
    p_claim.add_argument("--id", default="simplefin")
    p_claim.add_argument("--name", default="SimpleFIN")

    p_users = sub.add_parser("users", help="people who sign in with passkeys")
    users_sub = p_users.add_subparsers(dest="users_cmd", required=True)
    p_invite = users_sub.add_parser("invite", help="make a one-time invite link for a person (prints it once)")
    p_invite.add_argument("name")
    p_invite.add_argument("--days", type=int, default=7, help="how long the link stays valid (default 7)")
    users_sub.add_parser("list")
    users_sub.add_parser("invites", help="pending invites")
    p_urm = users_sub.add_parser("remove", help="remove a person; their passkeys, sessions and tokens stop working")
    p_urm.add_argument("name")
    p_rvk = users_sub.add_parser("revoke-invite")
    p_rvk.add_argument("invite_id", type=int)

    from .sync.bitcoin_setup import add_argparse as _bitcoin_argparse

    _bitcoin_argparse(sub)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per RPC call is noise on the command line
    settings = Settings()
    settings.book = args.book

    if args.cmd == "serve":
        settings.validate()
        import uvicorn

        from .app import create_app

        uvicorn.run(
            create_app(settings), host=settings.bind_host, port=settings.bind_port, log_level=settings.log_level
        )
        return 0

    from .app import create_app
    from .errors import ApiError

    try:
        app = create_app(settings)
    except ApiError as e:
        print(e.message, file=sys.stderr)
        return 2
    c = app.state.ctx

    if args.book is not None or args.cmd in ("tool", "accounts", "files"):
        from .errors import ApiError

        try:
            c = c.for_book(args.book)
        except ApiError as e:
            print(e.message, file=sys.stderr)
            return 2

    if args.cmd == "books":
        if args.books_cmd == "list":
            for book in c.books.list():
                print(f"{book['id']}\t{book['name']}\t{book['journal_dir']}")
        else:
            book = c.books.create(args.name) if args.books_cmd == "create" else c.books.rename(args.book_id, args.name)
            print(f"{book['id']}\t{book['name']}")
        return 0

    if args.cmd == "init":
        print(f"journal: {c.ledger.journal}\ndb: {settings.db_path}")
        return 0

    if args.cmd == "tool":
        from .api.tools import coerce_args

        fns = {fn.__name__: fn for fn in c.tools.all_tools()}
        if args.name not in fns:
            print(f"no such tool: {args.name}. Available: {', '.join(fns)}", file=sys.stderr)
            return 2
        kwargs = dict(kv.split("=", 1) for kv in args.kv)
        print(fns[args.name](**coerce_args(fns[args.name], kwargs)))
        return 0

    if args.cmd == "accounts":
        from .accounts import add_accounts

        if args.acct_cmd == "list":
            print("\n".join(c.ledger.account_names(declared_only=True)))
        else:
            added = add_accounts(c, args.names)
            print(f"declared {len(added)} account(s): {', '.join(added)}" if added else "nothing to add")
        return 0

    if args.cmd == "sync":
        if c.sync is None:
            print("sync layer unavailable", file=sys.stderr)
            return 2
        if args.sync_cmd == "list":
            for row in c.sync.list_connectors():
                print(f"{row['id']:<16} {row['kind']:<10} enabled={row['enabled']} last={row.get('last_run') or '-'}")
        elif args.sync_cmd == "rebuild-index":
            n = c.sync.rebuild_index()
            print(f"indexed {n} imported transaction(s) from the journal")
        else:
            run = c.sync.run(args.connector_id, dry_run=args.dry_run, from_date=args.from_date, wait=True)
            print(c.sync.describe_run(run))
            if args.dry_run and run.get("preview"):
                print("\n--- would append ---\n" + run["preview"])
            return 0 if run["status"] == "done" else 1
        return 0

    if args.cmd == "connectors":
        if c.sync is None:
            print("sync layer unavailable", file=sys.stderr)
            return 2
        if args.conn_cmd == "list":
            for row in c.sync.list_connectors():
                print(
                    f"{row['id']:<16} {row['kind']:<10} enabled={row['enabled']} secret={row['has_secret']} accounts={row['accounts']}"
                )
            return 0
        if args.conn_cmd == "remove":
            from .errors import ApiError

            try:
                c.sync.remove(args.connector_id)
            except ApiError as e:
                print(e.message, file=sys.stderr)
                return 2
            print(f"removed connector {args.connector_id!r}; its imported entries stay in the journal")
            return 0
        from pathlib import Path

        from .sync.service import needs_secret

        secret = args.secret
        if secret is None and needs_secret(args.kind):
            print(f"--secret is required for --kind {args.kind}", file=sys.stderr)
            return 2
        if secret and secret.startswith("@"):
            secret = Path(secret[1:]).read_text(encoding="utf-8").strip()
        config = {"dir": str(Path(args.dir).resolve())} if args.dir else None
        c.sync.register(
            args.kind, display_name=args.name or args.kind, connector_id=args.connector_id, secret=secret, config=config
        )
        if secret is None:
            print(
                f"registered connector {args.connector_id!r} ({args.kind}); inbox {c.sync.config(args.connector_id).get('dir')}"
            )
        else:
            print(
                f"registered connector {args.connector_id!r} ({args.kind}); secret stored in {settings.secrets_dir / args.connector_id}"
            )
        return 0

    if args.cmd == "files":
        from pathlib import Path

        if c.sync is None:
            print("sync layer unavailable", file=sys.stderr)
            return 2
        if args.files_cmd == "list":
            for folder, items in c.sync.list_files(args.connector_id).items():
                print(f"{folder}/")
                for f in items:
                    print(f"  {f['name']:<32} {f['size']:>10}  {f['modified']}")
            return 0
        for p in args.paths:
            target = c.sync.store_file(args.connector_id, args.account, Path(p).name, Path(p).read_bytes())
            print(f"stored {target}")
        return 0

    if args.cmd == "simplefin":
        from .errors import ApiError

        if c.sync is None:
            print("sync layer unavailable", file=sys.stderr)
            return 2
        # The same path as "Connect a feed" in the browser: the token is exchanged and the access URL stored
        # before anything else can fail (setup tokens are single-use). No discovery run: it would die with us.
        try:
            c.sync.connect(
                "simplefin",
                {"setup_token": args.setup_token},
                display_name=args.name,
                connector_id=args.id,
                replace=True,
                discover=False,
            )
        except ApiError as e:
            print(e.message, file=sys.stderr)
            return 2
        print(f"registered connector {args.id!r}; access URL stored in {settings.secrets_dir / args.id}")
        return 0

    if args.cmd == "users":
        from .errors import ApiError

        u = c.users
        try:
            if args.users_cmd == "invite":
                inv, raw = u.create_invite(args.name, days=args.days)
                print(u.invite_url(raw))
                if not settings.passkeys_enabled:
                    print(
                        "note: "
                        + (
                            settings.passkey_warning
                            or "TALLY_PUBLIC_URL is not set, so this link is relative and cannot be accepted until it is"
                        ),
                        file=sys.stderr,
                    )
                print(f"for {inv['name']}; works once; expires {inv['expires_at']}", file=sys.stderr)
            elif args.users_cmd == "list":
                for row in u.list_users():
                    seen = (row["last_seen_at"] or "never")[:16]
                    print(
                        f"{row['name']:<24} passkeys={row['passkeys']} tokens={row['tokens']}"
                        f" joined={row['created_at'][:10]} last_seen={seen}"
                    )
            elif args.users_cmd == "invites":
                for inv in u.list_invites():
                    print(f"#{inv['id']:<4} {inv['name']:<24} expires={inv['expires_at']}")
            elif args.users_cmd == "remove":
                user = u.user_by_name(args.name)
                if user is None:
                    print(f"no such user: {args.name}", file=sys.stderr)
                    return 2
                u.remove_user(user["id"])
                print(f"removed {user['name']}")
            else:
                if not u.revoke_invite(args.invite_id):
                    print(f"no pending invite #{args.invite_id}", file=sys.stderr)
                    return 2
                print(f"revoked invite #{args.invite_id}")
        except ApiError as e:
            print(f"error: {e.message}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "bitcoin":
        if c.sync is None:
            print("sync layer unavailable", file=sys.stderr)
            return 2
        from .sync.bitcoin_setup import bitcoin_add

        return bitcoin_add(c.sync, settings, args)

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
