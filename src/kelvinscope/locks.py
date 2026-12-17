"""Read-only Windows Restart Manager diagnostics for one temporary database."""

import os


def holders(path):
    if os.name != "nt":
        return {"status": "unavailable"}
    import ctypes as ct
    from ctypes import wintypes as w

    class Process(ct.Structure):
        _fields_ = [("pid", w.DWORD), ("start", w.FILETIME)]

    class App(ct.Structure):
        _fields_ = [
            ("process", Process), ("name", w.WCHAR * 256),
            ("service", w.WCHAR * 64), ("type", w.UINT),
            ("status", w.ULONG), ("session", w.DWORD), ("restartable", w.BOOL),
        ]

    try:
        rm = ct.WinDLL("rstrtmgr")
        handle = w.DWORD()
        key = ct.create_unicode_buffer(33)
        rc = rm.RmStartSession(ct.byref(handle), 0, key)
        if rc:
            return {"status": "error", "winerror": rc}
        try:
            paths = (w.LPCWSTR * 1)(str(path))
            rc = rm.RmRegisterResources(handle, 1, paths, 0, None, 0, None)
            if rc:
                return {"status": "error", "winerror": rc}
            needed, count, reason = w.UINT(), w.UINT(8), w.DWORD()
            for _ in range(3):
                apps = (App * count.value)()
                rc = rm.RmGetList(handle, ct.byref(needed), ct.byref(count),
                                  apps, ct.byref(reason))
                if not rc:
                    return {"status": "queried", "processes": [
                        {"pid": a.process.pid, "name": a.name}
                        for a in apps[:count.value]
                    ]}
                if rc != 234 or needed.value > 4096:  # ERROR_MORE_DATA
                    break
                count.value = needed.value
            return {"status": "error", "winerror": rc}
        finally:
            rm.RmEndSession(handle)
    except (OSError, AttributeError) as exc:
        return {"status": "error", "message": str(exc)}
