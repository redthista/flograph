"""Ending a program together with whatever it started."""
from __future__ import annotations


def end_process_tree(pid: int) -> None:
    """Kill process `pid` and everything running beneath it.

    Killing a process does not reach its children on any platform: pip's
    builds, for one, run in processes of their own and outlive it. The parent
    goes first, so it cannot start another while its children are ended.
    Returns without waiting for them to finish exiting.
    """
    import psutil

    try:
        root = psutil.Process(pid)
        tree = [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return
    for member in tree:
        try:
            member.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
