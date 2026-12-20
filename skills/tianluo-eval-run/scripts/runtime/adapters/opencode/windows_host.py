"""Read the local OpenCode caller's identity and listeners through Windows APIs."""

import ctypes as ct
import os
import socket
import struct
from functools import cache
from ipaddress import ip_address
from pathlib import Path

DWORD, HANDLE, BOOL = ct.c_uint32, ct.c_void_p, ct.c_int32
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TH32CS_SNAPPROCESS = 2
_TOKEN_QUERY, _TOKEN_USER = 8, 1
_TCP_TABLE_OWNER_PID_LISTENER = 3
_ERROR_INSUFFICIENT_BUFFER = 122


class _ProcessEntry(ct.Structure):
    # PROCESSENTRY32W contains one pointer-sized ULONG_PTR, including on Win64.
    _fields_ = [
        ("size", DWORD), ("usage", DWORD), ("pid", DWORD), ("heap", ct.c_size_t),
        ("module", DWORD), ("threads", DWORD), ("parent", DWORD), ("priority", ct.c_int32),
        ("flags", DWORD), ("name", ct.c_uint16 * 260),
    ]


@cache
def _libraries():
    # Use system DLLs only. Always declare the handle arguments on 64-bit Windows.
    kernel, security, ip = (
        ct.WinDLL(name, use_last_error=True, winmode=0x800)
        for name in ("kernel32.dll", "advapi32.dll", "iphlpapi.dll")
    )
    ptr = ct.c_void_p
    for func, result, args in (
        (kernel.CreateToolhelp32Snapshot, HANDLE, (DWORD, DWORD)),
        (kernel.Process32FirstW, BOOL, (HANDLE, ptr)),
        (kernel.Process32NextW, BOOL, (HANDLE, ptr)),
        (kernel.OpenProcess, HANDLE, (DWORD, BOOL, DWORD)),
        (kernel.CloseHandle, BOOL, (HANDLE,)),
        (kernel.QueryFullProcessImageNameW, BOOL, (HANDLE, DWORD, ptr, ptr)),
        (kernel.GetProcessTimes, BOOL, (HANDLE, ptr, ptr, ptr, ptr)),
        (kernel.GetExitCodeProcess, BOOL, (HANDLE, ptr)),
        (security.OpenProcessToken, BOOL, (HANDLE, DWORD, ptr)),
        (security.GetTokenInformation, BOOL, (HANDLE, DWORD, ptr, DWORD, ptr)),
        (security.IsValidSid, BOOL, (ptr,)),
        (security.GetLengthSid, DWORD, (ptr,)),
        (ip.GetExtendedTcpTable, DWORD, (ptr, ptr, BOOL, DWORD, DWORD, DWORD)),
    ):
        func.restype, func.argtypes = result, args
    return kernel, security, ip


def _parents():
    kernel, _, _ = _libraries()
    snapshot = kernel.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        parents = {}
        row = _ProcessEntry(size=ct.sizeof(_ProcessEntry))
        found = kernel.Process32FirstW(snapshot, ct.byref(row))
        while found:
            parents[row.pid] = row.parent
            found = kernel.Process32NextW(snapshot, ct.byref(row))
        if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ct.WinError(ct.get_last_error())
        return parents
    finally:
        kernel.CloseHandle(snapshot)


def _owner(process):
    kernel, security, _ = _libraries()
    token = HANDLE()
    if not security.OpenProcessToken(process, _TOKEN_QUERY, ct.byref(token)):
        raise ct.WinError(ct.get_last_error())
    try:
        # TOKEN_USER starts with SID_AND_ATTRIBUTES.Sid. Copy it before freeing the buffer.
        info, size = ct.create_string_buffer(256), DWORD()
        if not security.GetTokenInformation(token, _TOKEN_USER, info, len(info), ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        sid = HANDLE.from_buffer(info)
        if not security.IsValidSid(sid):
            raise ValueError("无法核实 Windows 进程用户")
        return ct.string_at(sid, security.GetLengthSid(sid))
    finally:
        kernel.CloseHandle(token)


def identity(pid):
    kernel, _, _ = _libraries()
    process = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        raise ct.WinError(ct.get_last_error())
    try:
        path = ct.create_unicode_buffer(32768)
        size = DWORD(len(path))
        if not kernel.QueryFullProcessImageNameW(process, 0, path, ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        times = [ct.c_uint64() for _ in range(4)]  # creation, exit, kernel, user FILETIME
        if not kernel.GetProcessTimes(process, *(ct.byref(t) for t in times)):
            raise ct.WinError(ct.get_last_error())
        status = DWORD()
        if not kernel.GetExitCodeProcess(process, ct.byref(status)):
            raise ct.WinError(ct.get_last_error())
        if status.value != 259:  # STILL_ACTIVE
            raise ValueError("Windows 宿主进程已退出")
        return _owner(process), times[0].value, Path(path.value)
    finally:
        kernel.CloseHandle(process)


def ancestors():
    parents = _parents()
    pid = os.getpid()
    user, youngest, _ = identity(pid)
    while (pid := parents.pop(pid, 0)) > 1:
        current = identity(pid)
        # A terminated Windows parent can leave a stale, subsequently reused PID.
        if current[0] != user or current[1] > youngest:
            break
        yield pid, current
        youngest = current[1]


def _table(family):
    _, _, ip = _libraries()
    size = DWORD(4096)
    for _ in range(4):  # A listener can be added while the table is being sized.
        data = ct.create_string_buffer(size.value)
        code = ip.GetExtendedTcpTable(
            data, ct.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0
        )
        if not code:
            return data.raw
        if code != _ERROR_INSUFFICIENT_BUFFER:
            break
    raise ct.WinError(code)


def listeners(pid):
    # MIB_TCPROW_OWNER_PID and MIB_TCP6ROW_OWNER_PID. Keep the network-order
    # local address and port as bytes. Skip remote endpoint fields entirely.
    result = []
    for family, row in (
        (socket.AF_INET, struct.Struct("<I4s2s10xI")),
        (socket.AF_INET6, struct.Struct("<16s4x2s26xII")),
    ):
        table = _table(family)
        count = int.from_bytes(table[:4], "little")
        if len(table) < 4 + count * row.size:
            raise ValueError("Windows 监听地址表不完整")
        for index in range(count):
            values = row.unpack_from(table, 4 + index * row.size)
            if family == socket.AF_INET:
                state, address, port, owner = values
            else:
                address, port, state, owner = values
            if owner == pid and state == 2:  # MIB_TCP_STATE_LISTEN
                host = str(ip_address(address))
                if family == socket.AF_INET6:
                    host = f"[{host}]"
                result.append(f"{host}:{int.from_bytes(port, 'big')}")
    return result
