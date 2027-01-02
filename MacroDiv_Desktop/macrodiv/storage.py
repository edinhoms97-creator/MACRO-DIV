"""Local, atomic JSON storage for the desktop application."""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any


DEFAULT_CHROME_PATH = r"C:\playwright-browsers\chromium-1260\chrome-win64\chrome.exe"
DEFAULT_PROFILE_DIR = r"C:\Users\PC Dell\Downloads\DIV"


def default_data_dir() -> Path:
    override = os.environ.get("MACRODIV_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "MacroDiv"
    return Path.home() / ".local" / "share" / "macrodiv"


class AppPaths:
    def __init__(self, data_dir: str | os.PathLike[str] | None = None):
        self.data_dir = Path(data_dir).expanduser() if data_dir else default_data_dir()
        self.media_dir = self.data_dir / "media"
        self.logs_dir = self.data_dir / "logs"
        # Do not create or scan the data folders while the window is booting.
        # JsonStore, MediaManager and LogManager create them only on first write.

    def path(self, name: str) -> Path:
        if Path(name).name != name:
            raise ValueError("Nome de arquivo inválido.")
        return self.data_dir / name


class JsonStore:
    """A small process-local store with atomic replacement and thread safety."""

    def __init__(self, path: str | os.PathLike[str], default: Any):
        self.path = Path(path)
        self.default = copy.deepcopy(default)
        self._lock = threading.RLock()

    def read(self) -> Any:
        with self._lock:
            try:
                with self.path.open("r", encoding="utf-8") as handle:
                    value = json.load(handle)
                return value
            except FileNotFoundError:
                return copy.deepcopy(self.default)
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Não foi possível ler {self.path.name}: {exc}") from exc

    def write(self, value: Any) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent,
                    prefix=self.path.name + ".", suffix=".tmp", delete=False,
                ) as handle:
                    temporary = Path(handle.name)
                    json.dump(value, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            finally:
                if temporary and temporary.exists():
                    temporary.unlink()

    def update(self, mutator):
        with self._lock:
            value = self.read()
            result = mutator(value)
            if result is not None:
                value = result
            self.write(value)
            return copy.deepcopy(value)


class LocalRepository:
    """Namespaced files keep drafts, cookies and queue snapshots independent."""

    DEFAULTS = {
        "settings.json": {
            "delay_min": 45, "delay_max": 105, "include_media": True,
            "cdp_url": "http://127.0.0.1:9222", "cdp_port": 9222,
            "profile_dir": DEFAULT_PROFILE_DIR, "chrome_path": DEFAULT_CHROME_PATH, "background": False,
        },
        "draft.json": {
            "mode": "common", "message": "", "variations": [],
            "listing": {}, "selected_group_urls": [],
        },
        # Sale flows have their own draft so they never inherit or overwrite
        # the common group-post composer.
        "marketplace.json": {
            "mode": "marketplace", "quantity": 1, "rotation": "sequential",
            "items": [], "group_urls": [],
        },
        "groups.json": {"items": [], "updated_at": None},
        "discovery.json": {"items": [], "updated_at": None},
        "cookies.json": {"schema": 1, "cookies": [], "updated_at": None},
        "queue.json": {
            "run_id": None, "running": False, "interrupted": False,
            "paused": False, "stop_requested": False,
            "items": [], "history": [], "delay_min": 45, "delay_max": 105,
            "created_at": None, "updated_at": None, "next_at": None,
        },
        # Group-sale (Item) queue: isolated from the common publication queue
        # so clearing/queuing one modality never touches the other.
        "sale_queue.json": {
            "run_id": None, "running": False, "interrupted": False,
            "paused": False, "stop_requested": False,
            "items": [], "history": [], "created_at": None,
            "updated_at": None, "next_at": None,
        },
    }

    def __init__(self, paths: AppPaths):
        self.paths = paths
        self.stores = {
            name: JsonStore(paths.path(name), default)
            for name, default in self.DEFAULTS.items()
        }

    def get(self, name: str) -> Any:
        if name not in self.stores:
            raise KeyError(name)
        return self.stores[name].read()

    def set(self, name: str, value: Any) -> None:
        if name not in self.stores:
            raise KeyError(name)
        self.stores[name].write(value)

    def update(self, name: str, mutator):
        if name not in self.stores:
            raise KeyError(name)
        return self.stores[name].update(mutator)
