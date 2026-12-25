"""Read and write Windows .lnk files through the shell's own IShellLink interface.

Windows only. Runs in-process, so the app never has to start PowerShell.
"""

from __future__ import annotations

import ctypes
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_CLSID_SHELL_LINK = "00021401-0000-0000-C000-000000000046"
_IID_SHELL_LINK = "000214F9-0000-0000-C000-000000000046"
_IID_PERSIST_FILE = "0000010B-0000-0000-C000-000000000046"
_CLSCTX_INPROC_SERVER = 1
_COINIT_APARTMENTTHREADED = 2
_SLGP_RAWPATH = 4
_MAX_TEXT = 32768

# Method positions in the COM vtables.
_QUERY_INTERFACE, _RELEASE = 0, 2
_GET_PATH, _SET_DESCRIPTION, _SET_WORKDIR = 3, 7, 9
_GET_ARGUMENTS, _SET_ARGUMENTS, _SET_ICON, _SET_PATH = 10, 11, 17, 20
_LOAD, _SAVE = 5, 6


def _guid(text: str) -> ctypes.Array:
    return (ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le)


def _call(obj: ctypes.c_void_p, index: int, *args: tuple) -> None:
    """Call a COM method; args are (ctype, value). HRESULT failures raise OSError."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    method = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *(kind for kind, _ in args))
    method(vtable[index])(obj, *(value for _, value in args))


def _release(obj: ctypes.c_void_p) -> None:
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[_RELEASE])(obj)


@contextmanager
def _shell_link() -> Iterator[tuple[ctypes.c_void_p, ctypes.c_void_p]]:
    """Yield a new link object as (IShellLinkW, IPersistFile)."""
    ole32 = ctypes.OleDLL("ole32")
    ole32.CoUninitialize.restype = None
    try:
        ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        initialized = True
    except OSError:  # this thread already uses COM in another mode, which works too
        initialized = False
    link, file = ctypes.c_void_p(), ctypes.c_void_p()
    persist_iid = _guid(_IID_PERSIST_FILE)
    try:
        ole32.CoCreateInstance(_guid(_CLSID_SHELL_LINK), None, _CLSCTX_INPROC_SERVER,
                               _guid(_IID_SHELL_LINK), ctypes.byref(link))
        _call(link, _QUERY_INTERFACE, (ctypes.c_void_p, ctypes.addressof(persist_iid)),
              (ctypes.c_void_p, ctypes.addressof(file)))
        yield link, file
    finally:
        for obj in (file, link):
            if obj:
                _release(obj)
        if initialized:
            ole32.CoUninitialize()


def write(path: Path, target: str, arguments: str, workdir: str, icon: str, description: str) -> None:
    text = ctypes.c_wchar_p
    with _shell_link() as (link, file):
        _call(link, _SET_PATH, (text, target))
        _call(link, _SET_ARGUMENTS, (text, arguments))
        _call(link, _SET_WORKDIR, (text, workdir))
        _call(link, _SET_ICON, (text, icon), (ctypes.c_int, 0))
        _call(link, _SET_DESCRIPTION, (text, description))
        _call(file, _SAVE, (text, str(path)), (ctypes.c_int, 1))


def read(path: Path) -> tuple[str, str]:
    """Return (target, arguments)."""
    target = ctypes.create_unicode_buffer(_MAX_TEXT)
    arguments = ctypes.create_unicode_buffer(_MAX_TEXT)
    with _shell_link() as (link, file):
        _call(file, _LOAD, (ctypes.c_wchar_p, str(path)), (ctypes.c_ulong, 0))
        _call(link, _GET_PATH, (ctypes.c_wchar_p, target), (ctypes.c_int, _MAX_TEXT),
              (ctypes.c_void_p, None), (ctypes.c_ulong, _SLGP_RAWPATH))
        _call(link, _GET_ARGUMENTS, (ctypes.c_wchar_p, arguments), (ctypes.c_int, _MAX_TEXT))
    return target.value, arguments.value
