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


if __name__ == "__main__":
    # SSH runs this source with python3 - and passes the validated request as arguments.
    root, target, uid, size, previous, submitted = sys.argv[1:]
    print(json.dumps(tail_log(Path(root), Path(target), owner_uid=int(uid),
                              limit=int(size), before=int(previous) if previous else None,
                              not_before=submitted or None)))
