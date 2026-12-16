"""Process-wide peak working set, reported separately from on-disk work files."""

from sys import platform


def peak_working_set():
    if platform != "win32":
        from resource import RUSAGE_SELF, getrusage

        peak = getrusage(RUSAGE_SELF).ru_maxrss
        return int(peak if platform == "darwin" else peak * 1024)

    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("page_faults", wintypes.DWORD),
            *(
                (field, ctypes.c_size_t)
                for field in (
                    "peak_working",
                    "working",
                    "peak_paged",
                    "paged",
                    "peak_nonpaged",
                    "nonpaged",
                    "pagefile",
                    "peak_pagefile",
                )
            ),
        ]

    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    current = ctypes.WinDLL("kernel32").GetCurrentProcess
    current.restype = wintypes.HANDLE
    inspect = ctypes.WinDLL("psapi").GetProcessMemoryInfo
    inspect.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    return counters.peak_working if inspect(current(), ctypes.byref(counters), counters.size) else None
