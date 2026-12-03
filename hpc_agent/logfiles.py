"""Read bounded, owner-verified log windows using Python 3.6+ on the node."""
import json
import os
import stat
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple


def tail_log(root: Path, target: Path, *, owner_uid: int, limit: int,
             before: Optional[int] = None,
             not_before: Optional[str] = None) -> Optional[Tuple[str, int]]:
    try:
        parts = target.relative_to(root).parts
    except ValueError:
        return None
    if not parts or ".." in parts:
        return None
    # Walk from the configured root without following links, including the final file.
    fds = []
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW
        fds.append(os.open(root, flags | os.O_DIRECTORY))
        for part in parts[:-1]:
            fds.append(os.open(part, flags | os.O_DIRECTORY, dir_fd=fds[-1]))
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fds[-1])
        fds.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_nlink != 1:
            return None
        if not_before is not None:
            submitted = datetime.strptime(not_before, "%Y-%m-%dT%H:%M:%S")
            if info.st_mtime < submitted.timestamp():
                return None
        end = info.st_size if before is None else before
        if not 0 <= end <= info.st_size:
            return None
        offset = max(0, end - limit)
        return os.pread(fd, end - offset, offset).decode("utf-8", "replace"), offset
    except (OSError, ValueError):
        return None
    finally:
        for fd in reversed(fds):
            os.close(fd)


def list_logs(root: Path, directory: Path, job_id: str, *, owner_uid: int,
              not_before: Optional[str] = None, limit: int = 20) -> list:
    """List regular files whose name contains job_id, without following links."""
    try:
        resolved = directory if directory.is_absolute() else root / directory
        parts = resolved.relative_to(root).parts
    except ValueError:
        return []
    if ".." in parts:
        return []
    fds = []
    names = []
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW
        fds.append(os.open(root, flags | os.O_DIRECTORY))
        for part in parts:
            fds.append(os.open(part, flags | os.O_DIRECTORY, dir_fd=fds[-1]))
        handle = fds[-1]
        submitted = (datetime.strptime(not_before, "%Y-%m-%dT%H:%M:%S").timestamp()
                     if not_before else None)
        for name in sorted(os.listdir(handle)):
            if job_id not in name or "/" in name or name in (".", ".."):
                continue
            try:
                info = os.stat(name, dir_fd=handle, follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_nlink != 1:
                continue
            if submitted is not None and info.st_mtime < submitted:
                continue
            names.append(name)
            if len(names) >= limit:
                break
        return names
    except (OSError, ValueError):
        return []
    finally:
        for fd in reversed(fds):
            os.close(fd)


if __name__ == "__main__":
    # SSH runs this source with python3 - and passes the validated request as arguments.
    arguments = sys.argv[1:]
    if arguments and arguments[0] == "list":
        root, directory, job_id, uid, submitted, limit = arguments[1:]
        print(json.dumps(list_logs(
            Path(root), Path(directory), job_id, owner_uid=int(uid),
            not_before=submitted or None, limit=int(limit))))
    else:
        root, target, uid, size, previous, submitted = arguments
        print(json.dumps(tail_log(Path(root), Path(target), owner_uid=int(uid),
                                  limit=int(size), before=int(previous) if previous else None,
                                  not_before=submitted or None)))
