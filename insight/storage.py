# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Point InSight's records at a folder, and move them there safely.

The folder is just a path. A synced directory (MEGA, Drive, or anything else)
works the same as a local one: this module never talks to a provider.

A move is one sequence, and a crash resumes it from the phase written down:

1. Copy the records to a backup beside the per-OS folder. That copy is kept.
2. Copy them to the new folder, file by file, through a temp name and replace.
3. Check every file (size and SHA-256) against the original.
4. Only then point storage.json at the new folder.
5. Remove the originals. A file that no longer matches is left in place.

Until step 4, readers keep using the old folder. The pointer lives in the
per-OS folder, which is never itself moved, so a half-finished copy cannot
become the only copy the app knows about.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

from . import paths

MARKER = ".insight-transfer.json"
PARTIAL = ".insight-partial"
_PHASES_BEFORE_SWITCH = ("backup", "copy", "verify")
_TRANSIENT = {errno.EBUSY, errno.EPERM, errno.EACCES, errno.ENOTEMPTY, errno.EAGAIN}
_MARGIN = 32 * 1024 * 1024

_PROCESS_LOCK = threading.Lock()


class StorageError(Exception):
    """The move was refused, or it stopped. The message says whether the
    folder in use changed."""


class StorageBusy(StorageError):
    """Another process is already moving the records."""


class Job(TypedDict):
    id: str
    source: str
    dest: str
    backup: str
    phase: str
    created: bool


def status(msg: str = "") -> dict[str, Any]:
    """What Settings shows, and what a finished move returns."""
    chosen = paths.read_storage_root()
    current = paths.app_dir()
    text = msg or (
        "A move is not finished yet. Start it again and it continues."
        if _read_job() is not None
        else "Records are on this computer."
        if chosen is None
        else "Records are kept in the folder you chose."
    )
    return {
        "ok": True,
        "path": str(chosen) if chosen is not None else None,
        "current": str(current),
        "default": str(paths.local_dir()),
        "backups": str(paths.backup_root()),
        "pending": _read_job() is not None,
        "local": list(paths.LOCAL_NAMES),
        "msg": text,
    }


def resume() -> dict[str, Any] | None:
    """Finish a move that a crash interrupted. Nothing to do when there is none."""
    with _PROCESS_LOCK:
        job = _read_job()
        if job is None:
            _clear_stale_lock()
            return None
        return _run(job)


def relocate(dest: Path | None) -> dict[str, Any]:
    """Move records to `dest`. None puts them back on this computer.

    An unfinished move is finished first. Asking for a different folder before
    the pointer has switched abandons the partial copy (the backup stays) and
    starts the new one.
    """
    with _PROCESS_LOCK:
        job = _read_job()
        pending = job is not None and job["phase"] in _PHASES_BEFORE_SWITCH
        if pending and job is not None and not _same_request(job, dest):
            _abandon(job)
            job = None
        if job is not None:
            done = _run(job)
            if _points_at(dest):
                return done
        if _points_at(dest):
            where = "this computer" if dest is None else str(_resolve_target(dest))
            return status(f"Records are already kept in {where}.")
        target = _resolve_target(dest)
        source = paths.app_dir().resolve()
        if not source.is_dir():
            raise StorageError(
                f"The current folder is missing ({source}). Nothing was moved. "
                "Restore that folder, then try again."
            )
        problem = _dest_problem(target)
        if problem is not None:
            raise StorageError(problem)
        _check_space(source, target, backup_done=False)
        new = Job(
            id=time.strftime("%Y%m%dT%H%M%S") + f"-{os.urandom(2).hex()}",
            source=str(source),
            dest=str(target),
            backup=str(paths.backup_root() / time.strftime("%Y%m%dT%H%M%S")),
            phase="backup",
            created=False,
        )
        # A second move in the same second would share a backup directory.
        backup = Path(new["backup"])
        if backup.exists():
            new["backup"] = str(backup.parent / f"{backup.name}-{new['id']}")
        _save(new, switched=False)
        return _run(new)


def _points_at(dest: Path | None) -> bool:
    chosen = paths.read_storage_root()
    if dest is None or _is_local(dest):
        return chosen is None
    if chosen is None:
        return False
    return Path(chosen).resolve() == _resolve_target(dest)


def _is_local(dest: Path) -> bool:
    try:
        return dest.expanduser().resolve() == paths.local_dir().resolve()
    except OSError:
        return False


def _same_request(job: Job, dest: Path | None) -> bool:
    try:
        target = paths.local_dir().resolve() if dest is None else _resolve_target(dest)
    except StorageError:
        return False
    return Path(job["dest"]).resolve() == target


def _resolve_target(dest: Path | None) -> Path:
    """The folder a request names, checked before any record is touched."""
    local = paths.local_dir().resolve()
    if dest is None:
        return local
    raw = dest.expanduser()
    if not raw.is_absolute():
        raise StorageError("Use a full path, so a later working directory cannot move it.")
    parent = raw.parent
    if not parent.is_dir():
        raise StorageError(f"The parent folder does not exist: {parent}")
    if not os.access(parent, os.W_OK | os.X_OK):
        raise StorageError(f"That folder is not writable: {parent}")
    try:
        target = raw.resolve()
    except OSError as exc:
        raise StorageError(f"That path cannot be used ({exc}).") from exc
    source = paths.app_dir().resolve()
    # The folder already in use is a no-op, not a conflict. Callers decide that.
    if target in (local, source):
        return target
    backup = paths.backup_root().resolve()
    for other, why in (
        (source, "the folder already in use"),
        (local, "this computer's own InSight folder"),
        (backup, "the backup folder"),
    ):
        if target == other or _overlaps(target, other):
            raise StorageError(
                f"That folder overlaps {why}. Pick a folder beside it, not inside it."
            )
    return target


def _overlaps(a: Path, b: Path) -> bool:
    if a == b:
        return False
    return _inside(a, b) or _inside(b, a)


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _check_space(source: Path, dest: Path, *, backup_done: bool) -> None:
    files, _dirs = _inventory(source)
    total = sum(path.stat().st_size for path in files.values())
    dest_anchor = dest if dest.is_dir() else dest.parent
    backup_anchor = paths.local_dir().parent
    same = _device(dest_anchor) == _device(backup_anchor)
    if backup_done:
        _need(dest_anchor, total + _MARGIN, total)
        return
    if same:
        _need(backup_anchor, total * 2 + _MARGIN, total)
        return
    _need(backup_anchor, total + _MARGIN, total)
    _need(dest_anchor, total + _MARGIN, total)


def _device(path: Path) -> int:
    return path.stat().st_dev


def _need(path: Path, free_needed: int, total: int) -> None:
    free = shutil.disk_usage(path).free
    if free < free_needed:
        raise StorageError(
            "Not enough free space. The records are "
            f"{_fmt(total)} and the move keeps a backup as well as the new copy. "
            f"{_fmt(free)} is free in {path}."
        )


def _fmt(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1_000:
        return f"{n / 1_000:.1f} KB"
    return f"{n} B"


def _run(job: Job) -> dict[str, Any]:
    fd = _acquire_lock()
    try:
        if job["phase"] in _PHASES_BEFORE_SWITCH:
            _set_phase(job, "backup")
            backup = Path(job["backup"])
            backup.mkdir(parents=True, exist_ok=True)
            _sync_tree(Path(job["source"]), backup)
            _assert_match(Path(job["source"]), backup)
            _write_manifest(backup)
            _check_space(Path(job["source"]), Path(job["dest"]), backup_done=True)
            _set_phase(job, "copy")
            _prepare_dest(job)
            _sync_tree(Path(job["source"]), Path(job["dest"]))
            _set_phase(job, "verify")
            _assert_match(Path(job["source"]), Path(job["dest"]))
            _set_phase(job, "switch")
        if job["phase"] == "switch":
            _assert_match(Path(job["source"]), Path(job["dest"]))
            _set_phase(job, "cleanup")
        warnings: list[str] = []
        if job["phase"] == "cleanup":
            warnings = _cleanup(job)
        files, _dirs = _inventory(Path(job["dest"]))
        total = sum((Path(job["dest"]) / rel).stat().st_size for rel in files)
        _clear_job(job)
        kept = ""
        if warnings:
            kept = (
                " Left in the old folder because they no longer matched: "
                + ", ".join(warnings)
                + "."
            )
        done = status(
            f"Moved {len(files)} files ({_fmt(total)}) to {job['dest']}. "
            f"Backup: {job['backup']}.{kept}"
        )
        done["backup"] = job["backup"]
        return done
    except StorageError:
        raise
    except OSError as exc:
        if job["phase"] == "cleanup":
            raise StorageError(
                f"Records are in {job['dest']}, but removing the old copies stopped ({exc}). "
                "Start the move again to remove what still matches."
            ) from exc
        raise StorageError(
            f"The copy stopped ({exc}). Nothing was switched. Records are still in {job['source']}."
        ) from exc
    finally:
        _release_lock(fd)


def _abandon(job: Job) -> None:
    """Drop a move that has not switched yet. The backup directory stays."""
    dest = Path(job["dest"])
    marker = dest / MARKER
    owns = False
    if marker.is_file():
        try:
            raw: object = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        owns = isinstance(raw, dict) and raw.get("id") == job["id"]
    if owns:
        _delete_records(dest)
        marker.unlink(missing_ok=True)
        if job["created"]:
            with contextlib.suppress(OSError):
                dest.rmdir()
    _clear_job(job)


def _prepare_dest(job: Job) -> None:
    dest = Path(job["dest"])
    if dest.exists() and not dest.is_dir():
        raise StorageError(f"{dest} is a file, not a folder.")
    if not dest.exists():
        dest.mkdir(parents=False)
        job["created"] = True
        _save(job, switched=False)
    _assert_dest_safe(dest, job)
    _atomic_json(dest / MARKER, {"id": job["id"], "source": job["source"]})


def _dest_problem(dest: Path) -> str | None:
    """Why `dest` cannot receive a new move, or None when it can.

    Checked before a job is written down, so a refusal leaves no unfinished move.
    A folder that only holds a previous attempt (our marker plus record names)
    is reusable. Anything else already in it is left untouched.
    """
    if not dest.exists():
        return None
    if not dest.is_dir():
        return f"{dest} is a file, not a folder."
    allowed = set(paths.LOCAL_NAMES) | set(paths.RECORD_NAMES) | {MARKER}
    unexpected = [
        entry.name
        for entry in dest.iterdir()
        if entry.name not in allowed and not entry.name.endswith(PARTIAL)
    ]
    if unexpected:
        return (
            f"{dest} is not empty ({unexpected[0]}). Pick an empty folder so nothing "
            "already there is overwritten."
        )
    if not (dest / MARKER).is_file() and any((dest / name).exists() for name in paths.RECORD_NAMES):
        return (
            f"{dest} already has InSight records. Pick an empty folder so they are not overwritten."
        )
    return None


def _assert_dest_safe(dest: Path, job: Job) -> None:
    problem = _dest_problem(dest)
    if problem is not None:
        raise StorageError(problem)
    marker = dest / MARKER
    if not marker.is_file():
        return
    try:
        raw: object = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StorageError(
            f"{dest} has a transfer marker that cannot be read. It was not touched."
        ) from exc
    marker_id = raw.get("id") if isinstance(raw, dict) else None
    if marker_id == job["id"]:
        return
    # A leftover from an attempt whose job is gone. The pre-check said the
    # folder holds nothing else, so replacing it cannot take anyone's files.
    _delete_records(dest)
    marker.unlink(missing_ok=True)


def _sync_tree(source: Path, dest: Path) -> None:
    files, dirs = _inventory(source)
    dest.mkdir(parents=True, exist_ok=True)
    for rel in sorted(dirs):
        (dest / rel).mkdir(parents=True, exist_ok=True)
    for rel, src in files.items():
        target = dest / rel
        if target.is_symlink():
            raise StorageError(f"{target} is a link. It was not overwritten.")
        if target.is_dir():
            _remove_path(target)
        if (
            target.is_file()
            and target.stat().st_size == src.stat().st_size
            and _digest(target) == _digest(src)
        ):
            continue
        _place_file(src, target)
    _delete_partials(dest)
    _remove_extras(dest, files, dirs)


def _remove_extras(dest: Path, files: dict[str, Path], dirs: set[str]) -> None:
    existing, existing_dirs = _inventory(dest)
    for rel in existing:
        if rel not in files:
            _unlink(dest / rel)
    for rel in sorted(existing_dirs, key=len, reverse=True):
        if rel in dirs:
            continue
        path = dest / rel
        with contextlib.suppress(OSError):
            path.rmdir()


def _place_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + PARTIAL)

    def write() -> None:
        with src.open("rb") as incoming, tmp.open("wb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        mode = stat.S_IMODE(src.stat().st_mode)
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
        st = src.stat()
        os.utime(dest, (st.st_atime, st.st_mtime))

    try:
        _retry(write)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(dest.parent)


def _assert_match(source: Path, dest: Path) -> None:
    src_files, src_dirs = _inventory(source)
    dst_files, dst_dirs = _inventory(dest)
    if set(src_files) != set(dst_files) or src_dirs != dst_dirs:
        raise StorageError(
            "The copy does not list the same files as the original. Nothing was switched."
        )
    for rel, src in src_files.items():
        copied = dest / rel
        if src.stat().st_size != copied.stat().st_size or _digest(src) != _digest(copied):
            raise StorageError(f"The copy of {rel} does not match. Nothing was switched.")


def _write_manifest(backup: Path) -> None:
    files, _dirs = _inventory(backup)
    rows: list[dict[str, Any]] = [
        {"path": rel, "size": path.stat().st_size, "sha256": _digest(path)}
        for rel, path in sorted(files.items())
    ]
    total = sum(int(row["size"]) for row in rows)
    _atomic_json(backup / "MANIFEST.json", {"files": rows})
    _atomic_json(backup / "BACKUP_OK", {"files": len(rows), "bytes": total})


def _cleanup(job: Job) -> list[str]:
    source = Path(job["source"])
    dest = Path(job["dest"])
    warnings: list[str] = []
    for name in paths.RECORD_NAMES:
        src = source / name
        if not src.exists() and not src.is_symlink():
            continue
        if _entry_matches(src, dest / name):
            _remove_path(src)
        else:
            warnings.append(name)
    (dest / MARKER).unlink(missing_ok=True)
    return warnings


def _delete_records(root: Path) -> None:
    for name in paths.RECORD_NAMES:
        path = root / name
        if path.exists() or path.is_symlink():
            _remove_path(path)
    _delete_partials(root)


def _entry_matches(src: Path, dest: Path) -> bool:
    if src.is_symlink() or not src.exists():
        return False
    if src.is_file():
        return (
            dest.is_file()
            and not dest.is_symlink()
            and src.stat().st_size == dest.stat().st_size
            and _digest(src) == _digest(dest)
        )
    if not src.is_dir() or not dest.is_dir():
        return False
    src_files: dict[str, Path] = {}
    dst_files: dict[str, Path] = {}
    _collect(src, src, src_files)
    _collect(dest, dest, dst_files)
    if set(src_files) != set(dst_files):
        return False
    for rel, path in src_files.items():
        other = dst_files[rel]
        if path.stat().st_size != other.stat().st_size or _digest(path) != _digest(other):
            return False
    return True


def _collect(root: Path, current: Path, found: dict[str, Path]) -> None:
    if current.is_symlink():
        return
    if current.is_file():
        found[current.relative_to(root).as_posix()] = current
        return
    if not current.is_dir():
        return
    for child in current.iterdir():
        _collect(root, child, found)


def _inventory(root: Path) -> tuple[dict[str, Path], set[str]]:
    if not root.is_dir():
        raise StorageError(f"The folder is missing: {root}")
    files: dict[str, Path] = {}
    dirs: set[str] = set()
    for name in paths.RECORD_NAMES:
        entry = root / name
        if not entry.exists():
            continue
        if entry.is_symlink():
            raise StorageError(f"{name} is a link. It was not moved.")
        if entry.is_file():
            files[name] = entry
            continue
        if not entry.is_dir():
            raise StorageError(f"{name} is not a regular file. It was not moved.")
        dirs.add(name)
        for dirpath, dirnames, filenames in os.walk(entry, followlinks=False):
            current = Path(dirpath)
            for dirname in list(dirnames):
                child = current / dirname
                if child.is_symlink():
                    rel = child.relative_to(root).as_posix()
                    raise StorageError(f"{rel} is a link. It was not moved.")
            rel_dir = current.relative_to(root).as_posix()
            if rel_dir != ".":
                dirs.add(rel_dir)
            for filename in filenames:
                path = current / filename
                if path.name.endswith(PARTIAL):
                    continue
                if path.is_symlink() or not path.is_file():
                    rel = path.relative_to(root).as_posix()
                    raise StorageError(f"{rel} is not a regular file. It was not moved.")
                files[path.relative_to(root).as_posix()] = path
    return files, dirs


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _delete_partials(root: Path) -> None:
    for name in paths.RECORD_NAMES:
        base = root / name
        if not base.is_dir() or base.is_symlink():
            continue
        for dirpath, _dirnames, filenames in os.walk(base, followlinks=False):
            for filename in filenames:
                if filename.endswith(PARTIAL):
                    _unlink(Path(dirpath) / filename)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        _unlink(path)
    elif path.is_dir():
        _retry(lambda: shutil.rmtree(path))


def _unlink(path: Path) -> None:
    _retry(lambda: path.unlink(missing_ok=True))


def _retry(action: Callable[[], None], attempts: int = 6) -> None:
    delay = 0.05
    for attempt in range(attempts):
        try:
            action()
            return
        except OSError as exc:
            if exc.errno not in _TRANSIENT or attempt == attempts - 1:
                raise
            time.sleep(delay)
            delay *= 2


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _set_phase(job: Job, phase: str) -> None:
    job["phase"] = phase
    _save(job, switched=phase == "cleanup")


def _save(job: Job, *, switched: bool) -> None:
    pointer: str | None
    if switched and Path(job["dest"]).resolve() != paths.local_dir().resolve():
        pointer = job["dest"]
    elif switched:
        pointer = None
    else:
        current = paths.read_storage_root()
        pointer = str(current) if current is not None else None
    _write_state(pointer, job)


def _clear_job(job: Job) -> None:
    """Drop the job. After cleanup the pointer stays on the destination."""
    if job["phase"] == "cleanup":
        local = paths.local_dir().resolve()
        pointer = None if Path(job["dest"]).resolve() == local else job["dest"]
    else:
        current = paths.read_storage_root()
        pointer = str(current) if current is not None else None
    _write_state(pointer, None)


def _write_state(pointer: str | None, job: Job | None) -> None:
    _atomic_json(paths.storage_file(), {"path": pointer, "job": job})


def _read_job() -> Job | None:
    try:
        raw: object = json.loads(paths.storage_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    job = raw.get("job")
    if not isinstance(job, dict):
        return None
    needed = ("id", "source", "dest", "backup", "phase", "created")
    if any(key not in job for key in needed):
        return None
    if not isinstance(job["id"], str) or not isinstance(job["phase"], str):
        return None
    if not isinstance(job["source"], str) or not isinstance(job["dest"], str):
        return None
    if not isinstance(job["backup"], str) or not isinstance(job["created"], bool):
        return None
    return Job(
        id=job["id"],
        source=job["source"],
        dest=job["dest"],
        backup=job["backup"],
        phase=job["phase"],
        created=job["created"],
    )


def _atomic_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = _mkstemp(path)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


def _mkstemp(path: Path) -> tuple[int, str]:
    return tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")


def _lock_path() -> Path:
    return paths.local_dir() / "storage.lock"


def _acquire_lock() -> int:
    path = _lock_path()
    _clear_stale_lock()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError as exc:
        raise StorageBusy(
            "Records are already being moved. Wait for that to finish, then try again."
        ) from exc
    os.write(fd, str(os.getpid()).encode())
    return fd


def _release_lock(fd: int) -> None:
    os.close(fd)
    _lock_path().unlink(missing_ok=True)


def _clear_stale_lock() -> None:
    path = _lock_path()
    if not path.is_file():
        return
    try:
        pid = int(path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        pid = 0
    if pid and _alive(pid):
        return
    path.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
