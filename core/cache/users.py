import tempfile
import json
import os

from pathlib import Path

from core import user
from core.globals import USER_DATA_FILE

def save_users(users: dict[int, user.User], filename=USER_DATA_FILE) -> None:

    path = Path(filename)
    temp_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            suffix=".tmp",
            delete=False
        ) as file:

            temp_path = Path(file.name)

            json.dump(
                [u.to_dict() for u in users.values()],
                file,
                indent=4,
                ensure_ascii=False
            )

            file.flush()
            os.fsync(file.fileno())

        os.replace(temp_path, path)

    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

def load_users(filename=USER_DATA_FILE) -> dict[int, user.User]:
    with open(filename, "r", encoding="utf-8") as file:
        data = json.load(file)
        return {int(obj["id"]): user.User.from_dict(obj) for obj in data}