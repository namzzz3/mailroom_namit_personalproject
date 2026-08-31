"""File-backed per-user token storage.

Each user's OAuth token is stored as a JSON file inside ./data,
named by a filesystem-safe hash of their email address.
Files are created with mode 0600 so only the app process can read them.
"""

import hashlib
import json
import os
import stat

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")


def _path_for(email: str) -> str:
    safe = hashlib.sha256(email.encode()).hexdigest()[:16]
    return os.path.join(DATA_DIR, f"{safe}.json")


def save_token(email: str, token: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    path = _path_for(email)
    with open(path, "w") as f:
        json.dump(token, f)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600


def load_token(email: str) -> dict | None:
    path = _path_for(email)
    if not os.path.isfile(path):
        return None
    with open(path) as f:
        return json.load(f)


def has_token(email: str) -> bool:
    return os.path.isfile(_path_for(email))


def delete_token(email: str) -> None:
    path = _path_for(email)
    if os.path.isfile(path):
        os.remove(path)
