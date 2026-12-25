"""Windows-only current-user DPAPI and owner/SYSTEM ACL verification.

A private directory is explicitly provisioned separately. Never silently accept
a broad ACL, reparse point, network path, or unprotected root. No credentials are
read or written here. The plaintext exists only in this process's memory.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import stat

from src.applications.shared_apply import ApplyStore, Unavailable


class _Blob(c.Structure):
    _fields_ = [("cbData", w.DWORD), ("pbData", c.POINTER(c.c_ubyte))]


class _AclSize(c.Structure):
    _fields_ = [("AceCount", w.DWORD), ("AclBytesInUse", w.DWORD), ("AclBytesFree", w.DWORD)]


class _AceHeader(c.Structure):
    _fields_ = [("AceType", c.c_ubyte), ("AceFlags", c.c_ubyte), ("AceSize", w.WORD)]


def _windows():
    if os.name != "nt":
        raise Unavailable("Private Apply storage requires Windows.")
    return (c.WinDLL("kernel32", use_last_error=True),
            c.WinDLL("advapi32", use_last_error=True),
            c.WinDLL("crypt32", use_last_error=True))


def _bind(dll, name, args, result=w.BOOL):
    func = getattr(dll, name)
    func.argtypes = args
    func.restype = result
    return func


class DPAPIProtector:
    """Uses current user scope, never machine-wide or a plaintext fallback."""
    def __init__(self):
        self.kernel, _, crypt = _windows()
        self.free = _bind(self.kernel, "LocalFree", [w.HLOCAL], w.HLOCAL)
        self.protect = _bind(crypt, "CryptProtectData", [
            c.POINTER(_Blob), w.LPCWSTR, c.POINTER(_Blob), c.c_void_p, c.c_void_p,
            w.DWORD, c.POINTER(_Blob)])
        self.unprotect = _bind(crypt, "CryptUnprotectData", [
            c.POINTER(_Blob), c.POINTER(c.c_void_p), c.POINTER(_Blob), c.c_void_p,
            c.c_void_p, w.DWORD, c.POINTER(_Blob)])

    @staticmethod
    def _blob(value):
        if not isinstance(value, bytes) or not value:
            raise Unavailable("Invalid private payload.")
        buffer = (c.c_ubyte * len(value)).from_buffer_copy(value)
        return _Blob(len(value), c.cast(buffer, c.POINTER(c.c_ubyte))), buffer

    def _run(self, value, decrypt):
        input_blob, buffer = self._blob(value)
        entropy, entropy_buffer = self._blob(b"ajob:shared-apply:v1")
        output = _Blob()
        try:
            if decrypt:
                ok = self.unprotect(c.byref(input_blob), None, c.byref(entropy), None,
                                    None, 0x1, c.byref(output))  # CRYPTPROTECT_UI_FORBIDDEN
            else:
                ok = self.protect(c.byref(input_blob), None, c.byref(entropy), None,
                                  None, 0x1, c.byref(output))
            if not ok:
                raise Unavailable("Private Apply payload protection failed.")
            return c.string_at(output.pbData, output.cbData)
        finally:
            c.memset(buffer, 0, len(buffer))
            c.memset(entropy_buffer, 0, len(entropy_buffer))
            if output.pbData:
                c.memset(output.pbData, 0, output.cbData)
                self.free(c.cast(output.pbData, w.HLOCAL))

    def seal(self, value):
        return self._run(value, False)

    def open(self, value):
        return self._run(value, True)


class PrivateWindowsGuard:
    """Validate owner and allow ACEs using native Win32 calls (no shell/log)."""
    def __init__(self, root: Path):
        self.root = Path(root)
        if not self.root.is_absolute() or str(self.root).startswith(("\\\\", "//")):
            raise Unavailable("Private Apply storage must be local.")
        kernel, adv, _ = _windows()
        self.free = _bind(kernel, "LocalFree", [w.HLOCAL], w.HLOCAL)
        self.close = _bind(kernel, "CloseHandle", [w.HANDLE])
        self.equal = _bind(adv, "EqualSid", [c.c_void_p, c.c_void_p])
        self.named_security = _bind(adv, "GetNamedSecurityInfoW", [
            w.LPWSTR, c.c_int, w.DWORD, c.POINTER(c.c_void_p), c.c_void_p,
            c.POINTER(c.c_void_p), c.c_void_p, c.POINTER(c.c_void_p)], w.DWORD)
        self.control = _bind(adv, "GetSecurityDescriptorControl", [
            c.c_void_p, c.POINTER(w.WORD), c.POINTER(w.DWORD)])
        self.acl_info = _bind(adv, "GetAclInformation", [
            c.c_void_p, c.c_void_p, w.DWORD, c.c_int])
        self.ace = _bind(adv, "GetAce", [c.c_void_p, w.DWORD, c.POINTER(c.c_void_p)])
        current_process = _bind(kernel, "GetCurrentProcess", [], w.HANDLE)
        open_token = _bind(adv, "OpenProcessToken", [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)])
        token_info = _bind(adv, "GetTokenInformation", [
            w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)])
        create_sid = _bind(adv, "CreateWellKnownSid", [
            c.c_int, c.c_void_p, c.c_void_p, c.POINTER(w.DWORD)])
        token, needed = w.HANDLE(), w.DWORD()
        if not open_token(current_process(), 0x8, c.byref(token)):  # TOKEN_QUERY
            raise Unavailable("Cannot verify private storage owner.")
        try:
            token_info(token, 1, None, 0, c.byref(needed))  # TokenUser
            if not needed.value or needed.value > 65536:
                raise Unavailable("Cannot verify private storage owner.")
            self.user_buffer = c.create_string_buffer(needed.value)
            if not token_info(token, 1, self.user_buffer, needed.value, c.byref(needed)):
                raise Unavailable("Cannot verify private storage owner.")
            # TOKEN_USER begins with SID_AND_ATTRIBUTES whose first member is PSID.
            self.user_sid = c.cast(self.user_buffer, c.POINTER(c.c_void_p)).contents
        finally:
            self.close(token)
        size = w.DWORD(68)  # SECURITY_MAX_SID_SIZE
        self.system_buffer = c.create_string_buffer(size.value)
        if not create_sid(22, None, self.system_buffer, c.byref(size)):  # WinLocalSystemSid
            raise Unavailable("Cannot verify system storage identity.")
        self.system_sid = c.cast(self.system_buffer, c.c_void_p)
        # Validate every existing ancestor against reparse points. Root must be
        # explicitly created with a protected DACL before opening the store.
        for path in (*reversed(self.root.parents), self.root):
            if not path.exists() or self._reparse(path):
                raise Unavailable("Unsafe private storage location.")
        if not self.root.is_dir():
            raise Unavailable("Private storage directory unavailable.")
        self(self.root)

    @staticmethod
    def _reparse(path):
        flags = os.lstat(path).st_file_attributes
        return bool(flags & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    def __call__(self, path):
        path = Path(path)
        if path != self.root and path.parent != self.root:
            raise Unavailable("Unsafe private storage path.")
        # A malicious symlink could otherwise masquerade as a missing file.
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            if path == self.root:
                raise Unavailable("Private storage directory unavailable.") from None
            return
        except OSError:
            raise Unavailable("Cannot verify private storage location.") from None
        if (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (path != self.root and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
                or (path == self.root and not stat.S_ISDIR(info.st_mode))):
            raise Unavailable("Unsafe private storage path.")
        owner, dacl, descriptor = c.c_void_p(), c.c_void_p(), c.c_void_p()
        try:
            # SE_FILE_OBJECT=1; OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION.
            error = self.named_security(str(path), 1, 5, c.byref(owner), None,
                                        c.byref(dacl), None, c.byref(descriptor))
            if error or not owner or not dacl or not self.equal(owner, self.user_sid):
                raise Unavailable("Private storage ACL is not owner-only.")
            control, revision = w.WORD(), w.DWORD()
            if not self.control(descriptor, c.byref(control), c.byref(revision)):
                raise Unavailable("Cannot verify private storage ACL.")
            if path == self.root and not control.value & 0x1000:  # SE_DACL_PROTECTED
                raise Unavailable("Private storage root must disable inherited ACLs.")
            size = _AclSize()
            if not self.acl_info(dacl, c.byref(size), c.sizeof(size), 2) or not size.AceCount:
                raise Unavailable("Cannot verify private storage ACL.")
            owner_allowed = False
            for i in range(size.AceCount):
                ace = c.c_void_p()
                if not self.ace(dacl, i, c.byref(ace)) or not ace:
                    raise Unavailable("Cannot verify private storage ACL.")
                header = c.cast(ace, c.POINTER(_AceHeader)).contents
                # Only simple ACCESS_ALLOWED_ACE structures, not callback/object
                # ACEs. Refuse any unexpected principal/type rather than interpret.
                if header.AceType != 0 or header.AceSize < 20:
                    raise Unavailable("Unexpected private storage ACL entry.")
                sid = c.c_void_p(ace.value + 8)  # Header + ACCESS_MASK
                if self.equal(sid, self.user_sid):
                    owner_allowed = True
                elif not self.equal(sid, self.system_sid):
                    raise Unavailable("Private storage ACL grants another principal.")
            if not owner_allowed:
                raise Unavailable("Private storage owner lacks access.")
        finally:
            if descriptor:
                self.free(c.cast(descriptor, w.HLOCAL))


def open_windows(root: Path) -> ApplyStore:
    """Explicit owner-only, pre-provisioned directory; never invoked implicitly."""
    return ApplyStore(root, DPAPIProtector(), PrivateWindowsGuard(root))
