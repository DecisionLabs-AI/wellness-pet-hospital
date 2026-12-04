"""Print .env entries for the three demo users; passwords are never echoed."""
import getpass
import json
import secrets

from app.portal import ROLES, password_hash


def main():
    users = {}
    used = set()
    for role in ROLES:
        password = getpass.getpass(f"{role} password (at least 12 characters): ")
        if len(password) < 12 or password in used:
            raise SystemExit("Use a distinct password of at least 12 characters per role.")
        used.add(password)
        salt = secrets.token_bytes(16)
        users[role] = {"salt": salt.hex(), "hash": password_hash(password, salt), "role": role}
    print("WPH_LOGIN_USERS='" + json.dumps(users, separators=(",", ":")) + "'")
    print("WPH_SESSION_SECRET=" + secrets.token_hex(32))


if __name__ == "__main__":
    main()
