"""Small deterministic debounce layer used by the foreground watcher."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Lock

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer


class DebouncedPathEvents:
    def __init__(self, delay_seconds: float, clock: Callable[[], float]) -> None:
        self.delay_seconds, self.clock = delay_seconds, clock
        self._events: dict[Path, tuple[str, float]] = {}
        self._lock = Lock()

    def add(self, path: Path, event: str) -> None:
        # Do not follow a link before the consumer validates the watched root.
        path = path.absolute()
        with self._lock:
            self._events[path] = event, self.clock()

    def ready(self) -> tuple[tuple[Path, str], ...]:
        with self._lock:
            now = self.clock()
            paths = sorted((path for path, (_, at) in self._events.items() if now - at >= self.delay_seconds), key=str)
            return tuple((path, self._events.pop(path)[0]) for path in paths)


class PathEventHandler(FileSystemEventHandler):
    """Translate Watchdog file events into deterministic debounced operations."""

    def __init__(self, events: DebouncedPathEvents) -> None:
        self.events = events

    def on_created(self, event) -> None:
        if not event.is_directory:
            self.events.add(Path(event.src_path), "upsert")

    def on_modified(self, event) -> None:
        if not event.is_directory:
            self.events.add(Path(event.src_path), "upsert")

    def on_deleted(self, event) -> None:
        if not event.is_directory:
            self.events.add(Path(event.src_path), "delete")

    def on_moved(self, event) -> None:
        if not event.is_directory:
            self.events.add(Path(event.src_path), "delete")
            if event.dest_path:
                self.events.add(Path(event.dest_path), "upsert")


def start_observer(path: Path, events: DebouncedPathEvents) -> Observer:
    observer = Observer()
    observer.schedule(PathEventHandler(events), str(path), recursive=True)
    observer.start()
    return observer
