"""Explicit local UAT inputs only, and the one safe-location check for data folders."""

import os
import stat
from pathlib import Path

from desk_storage import ROOT, guard_uat

# Clients that synchronise a folder to a third party. Matched on a path component.
SYNC_NAMES = (
    "onedrive",
    "dropbox",
    "google drive",
    "googledrive",
    "icloud",
    "pcloud",
    "nextcloud",
    "mega",
    "box sync",
)


def drive_type(anchor):
    if os.name != "nt":
        return 3
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(anchor)


def sync_roots():
    """Folders the operating system or the environment declares as synchronised."""
    roots = [
        Path(v) for k, v in os.environ.items() if k.lower().startswith("onedrive") and v
    ]
    if os.name == "nt":
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                manager = winreg.OpenKey(
                    hive,
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager",
                )
            except FileNotFoundError:
                continue
            with manager:
                for i in range(winreg.QueryInfoKey(manager)[0]):
                    try:
                        key = winreg.OpenKey(
                            manager, winreg.EnumKey(manager, i) + r"\UserSyncRoots"
                        )
                    except FileNotFoundError:
                        continue
                    with key:
                        roots.extend(
                            Path(os.path.expandvars(winreg.EnumValue(key, j)[1]))
                            for j in range(winreg.QueryInfoKey(key)[1])
                        )
    return roots


def external(path, root):
    p = Path(path)
    guard_uat(p)
    if (
        not p.is_absolute()
        or p.resolve() != p
        or p.is_relative_to(root.resolve())
        or not p.is_dir()
    ):
        raise ValueError("external")
    if any(
        (a / ".git").exists() or a.is_symlink() or a.is_junction()
        for a in (p, *p.parents)
    ):
        raise ValueError("redirect")
    if os.name == "nt" and (
        p.drive.startswith(chr(92) * 2) or drive_type(p.anchor) != 3
    ):
        raise ValueError("drive")
    if any(p.is_relative_to(r.resolve()) for r in sync_roots()):
        raise ValueError("cloud")
    return p


def redirected(item):
    """A symbolic link, junction or any other reparse point on an existing folder."""
    try:
        info = item.lstat()
    except OSError:
        return False
    return (
        item.is_symlink()
        or item.is_junction()
        or bool(
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    )


def location(path):
    """A local data, backup, restore or scratch folder that may not exist yet.

    Rejects relative and network paths, the repository, any Git tree, links and other
    redirects, non-fixed drives and cloud-synchronised folders. The error is a fixed
    code and never contains the path.
    """
    raw = str(path)
    if raw.startswith(("\\\\", "//")):
        raise ValueError("network")
    p = Path(raw)
    if not raw.strip() or not p.is_absolute():
        raise ValueError("relative")
    ancestors = (p, *p.parents)
    if any(redirected(a) for a in ancestors if a != Path(a.anchor)):
        raise ValueError("redirect")
    real = Path(os.path.realpath(p))
    if real.is_relative_to(ROOT):
        raise ValueError("repo")
    if any((a / ".git").exists() for a in (real, *real.parents)):
        raise ValueError("git")
    if os.name == "nt" and (
        real.drive.startswith("\\\\") or drive_type(real.anchor) != 3
    ):
        raise ValueError("drive")
    parts = {c.lower() for c in real.parts}
    if any(c == "box" or c.startswith(SYNC_NAMES) for c in parts):
        raise ValueError("cloud")
    if any(real.is_relative_to(Path(os.path.realpath(r))) for r in sync_roots()):
        raise ValueError("cloud")
    return real
