"""Recognise a file after macOS renumbers its disk (#2541).

STEWARD names its journal by device number and inode. macOS can give the same disk a new
device number at restart; the volume UUID stays. A changed device number is accepted only
when the inode is the same and the UUID on record equals the UUID read now. This says that
the file is the same one. The callers still check its contents against their own anchors.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

# <sys/attr.h>: request the UUID of the volume that holds a path.
_BITMAP_COUNT = 5  # arch01: macOS getattrlist(2) attrlist bitmapcount (sys/attr.h)
_VOL_INFO, _VOL_UUID = 0x80000000, 0x00040000
_SIZE = 4 + 16  # the reply's own length, then the UUID


def volume_uuid(path: Path) -> str | None:
    """The permanent ID of the volume holding ``path``, or None if there is none.

    This asks the file system directly. It needs no ``diskutil`` and no mount point.
    """
    if sys.platform != "darwin":
        return None
    request = struct.pack(
        "=HHIIIII", _BITMAP_COUNT, 0, 0, _VOL_INFO | _VOL_UUID, 0, 0, 0
    )
    reply = ctypes.create_string_buffer(_SIZE)
    system = ctypes.CDLL(None, use_errno=True)
    failed = system.getattrlist(
        str(path).encode(), request, reply, ctypes.c_size_t(_SIZE), ctypes.c_ulong(0)
    )
    if failed or struct.unpack("=I", reply.raw[:4])[0] != _SIZE:
        return None
    found = uuid.UUID(bytes=reply.raw[4:])
    return str(found).upper() if found.int else None


def same_file(
    recorded: Sequence[int],
    current: Sequence[int],
    recorded_uuid: str | None,
    current_uuid: str | None,
) -> bool:
    """Compare two ``[device, inode]`` pairs, allowing only a proven renumbering."""
    if len(recorded) != 2 or len(current) != 2 or recorded[1] != current[1]:
        return False
    if recorded_uuid is None or current_uuid is None:
        return recorded[0] == current[0]
    return recorded_uuid == current_uuid
