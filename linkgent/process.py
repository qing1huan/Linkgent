"""Track the process tree created by this invocation, including Windows descendants."""

import contextlib
import os
import signal
import time

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("processTime", ctypes.c_int64),
            ("jobTime", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("minSet", ctypes.c_size_t),
            ("maxSet", ctypes.c_size_t),
            ("active", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]


class Tree:
    def __init__(self, proc):
        self.proc = proc
        self.job = None
        if os.name == "nt":
            job = kernel.CreateJobObjectW(None, None)
            try:
                limits = Extended()
                limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if not (
                    job
                    and kernel.SetInformationJobObject(
                        job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
                    )
                    and kernel.AssignProcessToJobObject(job, int(proc._handle))
                ):
                    raise OSError("Cannot bind child to a private Windows job")
                self.job = job
            except BaseException:
                if job:
                    kernel.CloseHandle(job)
                proc.kill()
                proc.wait()
                raise

    def stop(self):
        if self.job is not None:
            try:
                kernel.TerminateJobObject(self.job, 1)
                self.proc.wait(4)
                # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses is at byte offset 40.
                accounting = ctypes.create_string_buffer(48)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if kernel.QueryInformationJobObject(self.job, 1, accounting, 48, None):
                        if int.from_bytes(accounting.raw[40:44], "little") == 0:
                            return True
                    time.sleep(0.02)
                return False
            finally:
                kernel.CloseHandle(self.job)
                self.job = None
        if self.proc.returncode is None:
            # The leader has not been reaped, hence its PID cannot have been recycled.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(4)
        try:
            os.killpg(self.proc.pid, 0)
        except ProcessLookupError:
            return True
        return False
