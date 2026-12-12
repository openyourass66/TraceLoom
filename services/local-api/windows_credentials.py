"""Store model API keys in the current Windows user's Credential Manager."""

import ctypes
import re
from ctypes import wintypes
from functools import cached_property

GENERIC = 1
LOCAL_MACHINE = 2
NOT_FOUND = 1168


class CredentialUnavailable(Exception):
    """Credential Manager could not complete the operation."""


class _Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD), ("type", wintypes.DWORD),
        ("target", wintypes.LPWSTR), ("comment", wintypes.LPWSTR),
        ("written", wintypes.FILETIME), ("size", wintypes.DWORD),
        ("blob", ctypes.POINTER(ctypes.c_ubyte)), ("persist", wintypes.DWORD),
        ("attribute_count", wintypes.DWORD), ("attributes", ctypes.c_void_p),
        ("alias", wintypes.LPWSTR), ("username", wintypes.LPWSTR),
    ]


class WindowsCredentials:
    def __init__(self, target_prefix: str):
        self._prefix = target_prefix

    @cached_property
    def _api(self):
        try:
            api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
        except (AttributeError, OSError):
            raise CredentialUnavailable from None
        api.CredReadW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_Credential)),
        ]
        api.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
        api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
        for operation in (api.CredReadW, api.CredWriteW, api.CredDeleteW):
            operation.restype = wintypes.BOOL
        return api

    def _target(self, alias: str) -> str:
        if re.fullmatch(r"[0-9a-f]{32}", alias) is None:
            raise CredentialUnavailable
        return f"{self._prefix}/{alias}"

    def read(self, alias: str) -> str | None:
        result = ctypes.POINTER(_Credential)()
        if not self._api.CredReadW(self._target(alias), GENERIC, 0, ctypes.byref(result)):
            if ctypes.get_last_error() == NOT_FOUND:
                return None
            raise CredentialUnavailable
        try:
            return ctypes.string_at(result.contents.blob, result.contents.size).decode("ascii")
        except UnicodeDecodeError:
            raise CredentialUnavailable from None
        finally:
            self._api.CredFree(result)

    def write(self, alias: str, token: str) -> None:
        if re.fullmatch(r"[!-~]{1,2560}", token) is None:
            raise CredentialUnavailable
        blob = (ctypes.c_ubyte * len(token)).from_buffer_copy(token.encode("ascii"))
        credential = _Credential(
            type=GENERIC, target=self._target(alias), size=len(blob), blob=blob,
            persist=LOCAL_MACHINE, username="Zhiji",
        )
        if not self._api.CredWriteW(ctypes.byref(credential), 0):
            raise CredentialUnavailable

    def delete(self, alias: str) -> None:
        if not self._api.CredDeleteW(self._target(alias), GENERIC, 0):
            if ctypes.get_last_error() != NOT_FOUND:
                raise CredentialUnavailable
