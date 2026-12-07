"""Windows 系統層調度加速：提高 CPU/記憶體優先序、關閉 EcoQoS 節流、提高計時器解析度。

下載是 I/O 密集且需要精準排程；這些設定讓本程式在系統調度上佔優、不被降頻或
排到省電核心。非 Windows 或設 ``OLDL_TURBO=0`` 時全部 no-op。
"""
from __future__ import annotations

import os

_ENABLED = os.name == "nt" and os.environ.get("OLDL_TURBO", "1") != "0"


def _k():
    import ctypes
    return ctypes.windll.kernel32


def begin() -> None:
    if not _ENABLED:
        return
    try:
        import ctypes
        k = _k()
        h = k.GetCurrentProcess()
        k.SetPriorityClass(h, 0x00008000)  # ABOVE_NORMAL_PRIORITY_CLASS

        class PTS(ctypes.Structure):
            _fields_ = [("Version", ctypes.c_uint), ("ControlMask", ctypes.c_uint),
                        ("StateMask", ctypes.c_uint)]
        # PROCESS_POWER_THROTTLING_EXECUTION_SPEED：關閉 EcoQoS（避免省電降頻/排小核）
        st = PTS(1, 0x1, 0)
        k.SetProcessInformation(h, 2, ctypes.byref(st), ctypes.sizeof(st))
        # 記憶體優先序 5 = NORMAL_MEMORY_PRIORITY（減少分頁換出）
        try:
            k.SetProcessInformation(h, 0, ctypes.byref(ctypes.c_uint(5)),
                                    ctypes.sizeof(ctypes.c_uint))
        except Exception:
            pass
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)  # 1ms 計時器解析度
    except Exception:
        pass


def end() -> None:
    if not _ENABLED:
        return
    try:
        import ctypes
        k = _k()
        h = k.GetCurrentProcess()
        class PTS(ctypes.Structure):
            _fields_ = [("Version", ctypes.c_uint), ("ControlMask", ctypes.c_uint),
                        ("StateMask", ctypes.c_uint)]
        st = PTS(1, 0x1, 0x1)  # 還原 EcoQoS
        k.SetProcessInformation(h, 2, ctypes.byref(st), ctypes.sizeof(st))
        k.SetPriorityClass(h, 0x00000020)  # NORMAL
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass


def boost_thread() -> None:
    """目前執行緒提到 ABOVE_NORMAL。"""
    if not _ENABLED:
        return
    try:
        _k().SetThreadPriority(_k().GetCurrentThread(), 1)
    except Exception:
        pass
