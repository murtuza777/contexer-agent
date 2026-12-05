"""Who listens on a port of this machine: a process the dev server's tree started, or another program.

A dev server's log can name an address that is not the app's (a proxy target, a backend another project
runs). Before such an address stands in for the port the dev server was given, the operating system is
asked whose it is. Windows answers through ``GetExtendedTcpTable`` and the tree's job object, Linux through
``/proc``. macOS has no cheap way without a tool that may not be there, so there the answer is "cannot say".
"""

from __future__ import annotations

import os
import socket
import struct
import sys
from pathlib import Path

from contexer.procutil import ProcessTree

_TCP_TABLE_OWNER_PID_LISTENER = 3
# Address family, bytes in a row, where the port is and where the process id is, in a row of
# MIB_TCPROW_OWNER_PID and of MIB_TCP6ROW_OWNER_PID. A table is a count (4 bytes) and then its rows.
_ROWS = ((socket.AF_INET, 24, 8, 20), (socket.AF_INET6, 56, 20, 52))


def listener_in_tree(port: int, tree: ProcessTree) -> bool | None:
    """Whether a process ``tree`` started listens on ``port``.

    ``True``: one does. ``False``: something listens there and it is another program. ``None``: nothing
    listens there, or this system cannot say; the caller then decides without this answer.
    """
    try:
        if sys.platform == "win32":
            answers = [tree.contains(pid) for pid in _listening_pids(port)]
            if True in answers:
                return True
            return False if answers and None not in answers else None
        if sys.platform.startswith("linux"):
            inodes: set[str] = set()
            for table in ("/proc/net/tcp", "/proc/net/tcp6"):
                try:
                    inodes |= listening_inodes(Path(table).read_text(encoding="ascii", errors="replace"), port)
                except OSError:
                    continue
            return _held_in_tree(inodes, tree) if inodes else None
    except (OSError, ValueError, struct.error):
        return None
    return None


def listening_inodes(table: str, port: int) -> set[str]:
    """The sockets (by inode) that listen on ``port``, from the text of ``/proc/net/tcp`` or ``/proc/net/tcp6``."""
    found: set[str] = set()
    for line in table.splitlines():
        fields = line.split()
        if len(fields) < 10 or fields[3] != "0A":  # 0A is TCP_LISTEN
            continue
        try:
            listens_on = int(fields[1].rsplit(":", 1)[1], 16)
        except (IndexError, ValueError):
            continue
        if listens_on == port and fields[9] != "0":
            found.add(fields[9])
    return found


def _held_in_tree(inodes: set[str], tree: ProcessTree) -> bool | None:
    """Whether a process of ``tree`` holds one of the sockets ``inodes`` (Linux: ``/proc/<pid>/fd``)."""
    wanted = {f"socket:[{inode}]" for inode in inodes}
    unread = False
    for name in os.listdir("/proc"):
        if not name.isdigit() or tree.contains(int(name)) is not True:
            continue
        try:
            links = os.listdir(f"/proc/{name}/fd")
        except OSError:  # it ended, or it is a process this user may not look into
            unread = True
            continue
        for link in links:
            try:
                if os.readlink(f"/proc/{name}/fd/{link}") in wanted:
                    return True
            except OSError:
                continue
    return None if unread else False


def _listening_pids(port: int) -> set[int]:
    """The processes that listen on TCP ``port``, over IPv4 and IPv6 (Windows)."""
    if sys.platform != "win32":
        return set()
    import ctypes
    from ctypes import wintypes

    table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    table.restype = wintypes.DWORD
    table.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG), wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    pids: set[int] = set()
    for family, row, port_at, pid_at in _ROWS:
        size = wintypes.ULONG(0)
        table(None, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        size = wintypes.ULONG(size.value + 4096)  # room for listeners that appear between the two calls
        buffer = ctypes.create_string_buffer(size.value)
        if table(buffer, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0) != 0:
            raise OSError("the table of listening ports could not be read")
        (count,) = struct.unpack_from("<I", buffer, 0)
        for index in range(count):
            at = 4 + index * row
            (listens_on,) = struct.unpack_from(">H", buffer, at + port_at)  # the port is in network byte order
            if listens_on == port:
                pids.add(struct.unpack_from("<I", buffer, at + pid_at)[0])
    return pids
