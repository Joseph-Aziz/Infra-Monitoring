"""Admin recovery: python -m churchmon.cli reset-admin"""
import getpass
import os
import sys

from churchmon import auth, db


def reset_admin(conn, read=getpass.getpass) -> int:
    pw = read("New admin password: ")
    if len(pw) < auth.MIN_PASSWORD:
        print(f"Password must be at least {auth.MIN_PASSWORD} characters.", file=sys.stderr)
        return 1
    if read("Repeat password: ") != pw:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    auth.set_password(conn, pw)
    auth.rotate_session_secret(conn)  # invalidates all existing sessions
    print("Admin password updated.")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["reset-admin"]:
        print("usage: python -m churchmon.cli reset-admin", file=sys.stderr)
        return 2
    path = os.environ.get("CHURCHMON_DB", "/data/churchmon.db")
    return reset_admin(db.connect(path))


if __name__ == "__main__":
    sys.exit(main())
