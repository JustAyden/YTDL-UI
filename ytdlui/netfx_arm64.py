"""Start .NET Framework natively on ARM Windows, for the desktop app's window.

pywebview draws its window through pythonnet, which works on ARM. But clr_loader, which starts .NET
for pythonnet, only comes with x86 and x64 files. This does the same job through Windows' own hosting
API and a small helper, packaging/ClrHost.cs.
"""

from __future__ import annotations

import ctypes
import os
import uuid
from typing import Any

from clr_loader.types import Runtime, RuntimeInfo

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ClrHost.dll")


class NotAvailable(RuntimeError):
    """This Windows has no native ARM .NET Framework (it arrived in Windows 11 22H2)."""


def _guid(text: str) -> Any:
    return ctypes.create_string_buffer(uuid.UUID(text).bytes_le, 16)


def _method(index: int, name: str, *argtypes: Any) -> Any:
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, *argtypes)(index, name)      # type: ignore[attr-defined]


def _start_clr() -> Any:
    """The running .NET Framework 4 as an ICLRRuntimeHost."""
    ptr, text, out = ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)
    get_runtime = _method(3, "GetRuntime", text, ptr, out)              # ICLRMetaHost
    get_interface = _method(9, "GetInterface", ptr, ptr, out)           # ICLRRuntimeInfo
    start = _method(3, "Start")                                         # ICLRRuntimeHost
    meta, info, host = ptr(), ptr(), ptr()
    try:
        create = ctypes.OleDLL("mscoree").CLRCreateInstance             # type: ignore[attr-defined]
        create.argtypes = [ptr, ptr, out]
        create(_guid("9280188D-0E8E-4867-B30C-7FA83884E8DE"), _guid("D332DB9E-B9B3-4125-8207-A14884F53216"),
               ctypes.byref(meta))
        get_runtime(meta, "v4.0.30319", _guid("BD39D1D2-BA2F-486A-89B0-B4B0CB466891"), ctypes.byref(info))
        get_interface(info, _guid("90F1A06E-7712-4762-86B5-7A5EBA6BDB02"),
                      _guid("90F1A06C-7712-4762-86B5-7A5EBA6BDB02"), ctypes.byref(host))
        start(host)
    except (OSError, AttributeError) as exc:
        raise NotAvailable(f"couldn't start .NET Framework: {exc}") from exc
    return host


class NetFxArm64(Runtime):
    def __init__(self) -> None:
        self._host = _start_clr()

    def info(self) -> RuntimeInfo:
        return RuntimeInfo(kind=".NET Framework", version="<undefined>", initialized=True, shutdown=False,
                           properties={})

    def _get_callable(self, assembly_path: Any, typename: str, function: str) -> Any:
        from clr_loader.ffi import ffi
        text = ctypes.c_wchar_p
        execute = _method(11, "ExecuteInDefaultAppDomain", text, text, text, text,
                          ctypes.POINTER(ctypes.c_uint32))
        func, error, code = ctypes.c_void_p(), ctypes.create_unicode_buffer(1024), ctypes.c_uint32()
        request = "|".join([str(ctypes.addressof(func)), str(ctypes.addressof(error)), str(assembly_path),
                            typename, function])
        execute(self._host, HELPER, "ClrHost", "Resolve", request, ctypes.byref(code))
        if code.value or not func.value:
            raise RuntimeError(f"Couldn't load {typename}.{function}: {error.value}")
        return ffi.cast("int (*)(void *, int)", func.value)

    def shutdown(self) -> None:
        pass        # .NET Framework can't be restarted in the same process, so it ends with the app


def use() -> None:
    """Make pythonnet start .NET this way. Call before anything imports clr."""
    import pythonnet
    pythonnet.set_runtime(NetFxArm64())
