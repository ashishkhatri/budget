"""Keep API secrets out of the database in readable form.

On Windows, values are encrypted with DPAPI (the same protection Windows uses for saved
passwords): only your Windows user account on this computer can decrypt them, so a copy of the
database or a backup is useless elsewhere.

On a Linux server, values are encrypted with a key kept in a file next to the data (``secret.key``,
readable only by the service), using Fernet from the ``cryptography`` package. A copy of the
database or a backup is useless without that file. ``use_key_file()`` turns this on; the app does
it at start-up everywhere but Windows.

Without either (tests), values are only obfuscated, and ``protected()`` says so.
"""
from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

_PREFIX_DPAPI = "dpapi:"
_PREFIX_KEY = "fernet:"
_PREFIX_PLAIN = "plain:"
_fernet = None


def use_key_file(path) -> None:
    """Encrypt with the key in ``path``, making it (readable only by this user) if it's missing."""
    global _fernet
    from cryptography.fernet import Fernet
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    _fernet = Fernet(path.read_bytes().strip())


def protected() -> bool:
    return sys.platform == "win32" or _fernet is not None


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _ENTROPY = b"ClaudeBudget/plaid"

    def _blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))      # returned too, so it stays alive
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(encrypt: bool, data: bytes) -> bytes:
        (src, _b1), (ent, _b2), out = _blob(data), _blob(_ENTROPY), _Blob()
        fn = _crypt32.CryptProtectData if encrypt else _crypt32.CryptUnprotectData
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if not fn(ctypes.byref(src), ctypes.c_wchar_p("budget") if encrypt else None,
                  ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
            raise OSError("Windows couldn't encrypt/decrypt the secret (DPAPI).")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)

    def _protect(data: bytes) -> bytes:
        return _call(True, data)

    def _unprotect(data: bytes) -> bytes:
        return _call(False, data)


def seal(value: str) -> str:
    if not value:
        return ""
    raw = value.encode("utf-8")
    if _fernet is not None:
        return _PREFIX_KEY + _fernet.encrypt(raw).decode("ascii")
    if sys.platform == "win32":
        try:
            sealed = _protect(raw)
            if _unprotect(sealed) == raw:           # make sure it can be read back before relying on it
                return _PREFIX_DPAPI + base64.b64encode(sealed).decode("ascii")
        except (OSError, ValueError):
            pass
    return _PREFIX_PLAIN + base64.b64encode(raw).decode("ascii")


def is_sealed(stored: str) -> bool:
    """True when the stored value is really encrypted (not just obfuscated)."""
    return bool(stored) and stored.startswith((_PREFIX_DPAPI, _PREFIX_KEY))


def unseal(stored: str) -> str:
    if not stored:
        return ""
    if stored.startswith(_PREFIX_KEY):
        if _fernet is None:
            raise OSError("This secret was encrypted with the server's key file, which isn't loaded.")
        from cryptography.fernet import InvalidToken
        try:
            return _fernet.decrypt(stored[len(_PREFIX_KEY):].encode("ascii")).decode("utf-8")
        except InvalidToken:
            raise OSError("This secret was encrypted with a different key file (secret.key).") from None
    if stored.startswith(_PREFIX_DPAPI):
        if sys.platform != "win32":
            raise OSError("This secret was encrypted on Windows and can only be read there. "
                          "Copy the database with 'python -m budget --copy-for-server' on Windows instead.")
        return _unprotect(base64.b64decode(stored[len(_PREFIX_DPAPI):])).decode("utf-8")
    if stored.startswith(_PREFIX_PLAIN):
        return base64.b64decode(stored[len(_PREFIX_PLAIN):]).decode("utf-8")
    return stored


def unlocked_copy(stored: str) -> str:
    """For moving to a server: the value readable anywhere (obfuscated only). The server encrypts
    it again with its own key when it starts (``reseal``)."""
    return seal_plain(unseal(stored)) if stored else ""


def seal_plain(value: str) -> str:
    return _PREFIX_PLAIN + base64.b64encode(value.encode("utf-8")).decode("ascii") if value else ""


def needs_reseal(stored: str) -> bool:
    """Stored only obfuscated, though this machine can encrypt it."""
    return bool(stored) and protected() and not is_sealed(stored)
