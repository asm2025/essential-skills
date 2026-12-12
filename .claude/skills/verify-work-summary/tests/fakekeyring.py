"""A file-backed keyring for tests: secrets live in the JSON file named by WORK_SUMMARY_FAKE_KEYRING.

Selected through PYTHON_KEYRING_BACKEND=fakekeyring.FileKeyring, so scripts run as subprocesses
use it too (the tests folder is on their PYTHONPATH).
"""

import json
import os
from pathlib import Path

import keyring.backend
import keyring.errors


class FileKeyring(keyring.backend.KeyringBackend):
    priority = 10

    def _path(self) -> Path:
        return Path(os.environ["WORK_SUMMARY_FAKE_KEYRING"])

    def _load(self) -> dict:
        p = self._path()
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def _save(self, data: dict) -> None:
        self._path().write_text(json.dumps(data), encoding="utf-8")

    def get_password(self, service, username):
        return self._load().get(f"{service}\n{username}")

    def set_password(self, service, username, password):
        data = self._load()
        data[f"{service}\n{username}"] = password
        self._save(data)

    def delete_password(self, service, username):
        data = self._load()
        if f"{service}\n{username}" not in data:
            raise keyring.errors.PasswordDeleteError("not found")
        del data[f"{service}\n{username}"]
        self._save(data)
