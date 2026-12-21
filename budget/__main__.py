"""Start the app:  python -m budget  [--host 127.0.0.1] [--port 8765] [--no-browser]

On a server: BUDGET_HOST=0.0.0.0 (any address but 127.0.0.1 turns on the sign-in, see access.py),
BUDGET_PORT, BUDGET_DATA_DIR, BUDGET_SYNC_HOURS (bank sync every N hours, default 6; 0 = only at start).

Moving from Windows to a server:  python -m budget --copy-for-server budget-for-server.sqlite
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from . import db as dbm
from .app import create_app


def _in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _local_only(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def _keep_syncing(db_path: str, backup_dir: str, hours: float) -> None:
    """Sync banks now, then every ``hours``; also the daily backup, for a server that never restarts."""
    while True:
        _sync_banks(db_path)
        if hours <= 0:
            return
        time.sleep(hours * 3600)
        try:
            dbm.auto_backup(db_path, backup_dir)
        except Exception as e:
            print("Warning: automatic backup failed:", e)


def _copy_for_server(dest: str) -> None:
    """A copy of the database for a Linux server, with the Plaid secret and bank connections
    readable there (the server encrypts them again with its own key when it starts)."""
    from . import plaid
    from .app import DATA_DIR
    src = DATA_DIR / "budget.sqlite"
    if not src.exists():
        sys.exit(f"No database at {src}.")
    dest_path = Path(dest).resolve()
    if dest_path.exists():
        sys.exit(f"{dest_path} already exists; choose another name.")
    dbm.init_db(src)
    con = dbm.connect(src)
    out = dbm.connect(dest_path)
    try:
        con.backup(out)
    finally:
        con.close()
    try:
        n = plaid.unlock_all(out)
    finally:
        out.close()
    print(f"Copied to {dest_path} ({n} secret(s) unlocked for the move).")
    print("Its bank connections can be read by anyone with the file: copy it to the server,")
    print("start Budget there once (it encrypts them again), then delete this copy.")


def _log_ai(path: Path) -> None:
    """Write every AI request (timing, answer, thinking) to data\\ai.log, kept small."""
    try:
        h = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        lg = logging.getLogger("budget.ai")
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
    except OSError as e:
        print("Warning: can't write the AI log:", e)


def _sync_banks(db_path: str) -> None:
    """Fetch new transactions from connected banks (Plaid) in the background when the app starts."""
    from . import plaid
    con = dbm.connect(db_path)
    try:
        if con.execute("SELECT 1 FROM plaid_items LIMIT 1").fetchone():
            res = plaid.sync_all(con)
            n = sum(r["added"] for r in res["results"])
            print(f"Bank sync: {n} new transaction(s)." + (" Problems: " + "; ".join(res["errors"]) if res["errors"] else ""))
    except Exception as e:  # never stop the app over a sync problem
        print("Bank sync failed:", e)
    finally:
        con.close()


def main() -> None:
    ap = argparse.ArgumentParser(prog="budget")
    ap.add_argument("--host", default=os.environ.get("BUDGET_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("BUDGET_PORT", "8765")))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--copy-for-server", metavar="FILE", help="copy the database for a Linux server, then exit")
    args = ap.parse_args()
    if args.copy_for_server:
        _copy_for_server(args.copy_for_server)
        return
    server = not _local_only(args.host)
    url = f"http://127.0.0.1:{args.port}"

    if _in_use(args.port):
        print(f"Budget is already running at {url}." + ("" if server else " Opening it in your browser."))
        if not server:
            webbrowser.open(url)
        return

    if sys.platform != "win32":
        from . import secrets
        from .app import DATA_DIR
        secrets.use_key_file(Path(os.environ.get("BUDGET_KEY_FILE", DATA_DIR / "secret.key")))
    app = create_app(require_login=server)
    _log_ai(Path(app.config["DB_PATH"]).parent / "ai.log")
    try:
        dbm.auto_backup(app.config["DB_PATH"], app.config["BACKUP_DIR"])
    except Exception as e:  # a failed backup should never stop the app
        print("Warning: automatic backup failed:", e)

    hours = float(os.environ.get("BUDGET_SYNC_HOURS", "6"))
    threading.Thread(target=_keep_syncing, args=(app.config["DB_PATH"], app.config["BACKUP_DIR"], hours),
                     daemon=True).start()
    print(f"Budget v{__version__} running at " + (f"http://{args.host}:{args.port} (sign-in on)" if server else url))
    print(f"Database: {app.config['DB_PATH']}")
    if not server:
        print("Keep this window open while you use the app. Close it to stop.")
        if not args.no_browser:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    if server:
        try:
            from waitress import serve        # a production server; Flask's own is for one person
        except ImportError:
            serve = None
        if serve:
            serve(app, host=args.host, port=args.port, threads=8, ident="budget")
            return
    app.run(host=args.host, port=args.port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
