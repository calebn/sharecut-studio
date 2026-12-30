from __future__ import annotations

import ctypes
import importlib
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from ctypes import wintypes
from functools import partial
from pathlib import Path, PureWindowsPath
from typing import Any

from podcast_mcp.util.registry_backup_posix import Identity
from podcast_mcp.util.registry_cleanup import cleanup
from podcast_mcp.util.registry_privacy_error import RegistryPrivacyError, RegistryPrivacyReason
from podcast_mcp.util.sqlite_wal import retry_access_denied

logger = logging.getLogger(__name__)

_native_ctypes: Any = ctypes
_PRIVATE_UNTRUSTED_ACCESS_MASK = 0xFFFFFFFF
_GENERIC_ALL = 0x10000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_WRITE_DAC = 0x00040000
_WRITE_OWNER = 0x00080000
_FILE_ADD_FILE = 0x00000002
_FILE_WRITE_EA = 0x00000010
_FILE_DELETE_CHILD = 0x00000040
_FILE_WRITE_ATTRIBUTES = 0x00000100
_ANCESTOR_UNTRUSTED_ACCESS_MASK = (
    _GENERIC_ALL
    | _GENERIC_WRITE
    | _DELETE
    | _WRITE_DAC
    | _WRITE_OWNER
    | _FILE_ADD_FILE
    | _FILE_WRITE_EA
    | _FILE_DELETE_CHILD
    | _FILE_WRITE_ATTRIBUTES
)


def _validate_name(name: str, *, path: Path | PureWindowsPath) -> None:
    device = name.split(".", 1)[0].rstrip(" ").upper()
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    reserved.update(prefix + number for prefix in ("COM", "LPT") for number in "123456789¹²³")
    if (
        not name
        or name in (".", "..")
        or name.endswith((".", " "))
        or any(ord(character) < 32 or character in '<>:"/\\|?*' for character in name)
        or device in reserved
    ):
        raise RegistryPrivacyError(path, RegistryPrivacyReason.INVALID_BACKUP_NAME)


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD),
        ("descriptor", ctypes.c_void_p),
        ("inherit", wintypes.BOOL),
    ]


class _FileInformation(ctypes.Structure):
    _fields_ = [
        ("attributes", wintypes.DWORD),
        ("created", wintypes.FILETIME),
        ("accessed", wintypes.FILETIME),
        ("written", wintypes.FILETIME),
        ("volume", wintypes.DWORD),
        ("size_high", wintypes.DWORD),
        ("size_low", wintypes.DWORD),
        ("links", wintypes.DWORD),
        ("index_high", wintypes.DWORD),
        ("index_low", wintypes.DWORD),
    ]


class _AclHeader(ctypes.Structure):
    _fields_ = [
        ("revision", ctypes.c_byte),
        ("reserved", ctypes.c_byte),
        ("size", wintypes.WORD),
        ("count", wintypes.WORD),
        ("reserved2", wintypes.WORD),
    ]


class _AllowAce(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_byte),
        ("flags", ctypes.c_byte),
        ("size", wintypes.WORD),
        ("mask", wintypes.DWORD),
        ("sid", wintypes.DWORD),
    ]


class _RenameInformation(ctypes.Structure):
    _fields_ = [
        ("replace", wintypes.DWORD),
        ("root", wintypes.HANDLE),
        ("length", wintypes.DWORD),
        ("name", wintypes.WCHAR * 1),
    ]


def _owner_reason(*, private: bool, directory: bool) -> RegistryPrivacyReason:
    if not private:
        return RegistryPrivacyReason.PARENT_OWNER
    return RegistryPrivacyReason.DIRECTORY_OWNER if directory else RegistryPrivacyReason.FILE_OWNER


def _kernel_signatures(kernel: Any) -> list[tuple[Any, list[Any], Any]]:
    return [
        (
            kernel.GetVolumeInformationByHandleW,
            [
                wintypes.HANDLE,
                wintypes.LPWSTR,
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.LPWSTR,
                wintypes.DWORD,
            ],
            wintypes.BOOL,
        ),
        (
            kernel.CreateFileW,
            [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ],
            wintypes.HANDLE,
        ),
        (kernel.CloseHandle, [wintypes.HANDLE], wintypes.BOOL),
        (kernel.LocalFree, [ctypes.c_void_p], ctypes.c_void_p),
        (
            kernel.GetFileInformationByHandle,
            [wintypes.HANDLE, ctypes.POINTER(_FileInformation)],
            wintypes.BOOL,
        ),
        (
            kernel.SetFileInformationByHandle,
            [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD],
            wintypes.BOOL,
        ),
        (
            kernel.CreateDirectoryW,
            [wintypes.LPCWSTR, ctypes.POINTER(_SecurityAttributes)],
            wintypes.BOOL,
        ),
        (kernel.GetCurrentProcess, [], wintypes.HANDLE),
    ]


def _security_signatures(security: Any) -> list[tuple[Any, list[Any], Any]]:
    return [
        (
            security.LookupAccountNameW,
            [
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD),
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.c_void_p,
            ],
            wintypes.BOOL,
        ),
        (
            security.OpenProcessToken,
            [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)],
            wintypes.BOOL,
        ),
        (
            security.GetTokenInformation,
            [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
            ],
            wintypes.BOOL,
        ),
        (
            security.ConvertSidToStringSidW,
            [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
            wintypes.BOOL,
        ),
        (
            security.ConvertStringSecurityDescriptorToSecurityDescriptorW,
            [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_void_p,
            ],
            wintypes.BOOL,
        ),
        (
            security.GetSecurityInfo,
            [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
            wintypes.DWORD,
        ),
        (
            security.GetAce,
            [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)],
            wintypes.BOOL,
        ),
    ]


class _WindowsAPI:
    def __init__(self) -> None:
        loader = _native_ctypes.WinDLL
        self.kernel: Any = loader("kernel32", use_last_error=True)
        self.security: Any = loader("advapi32", use_last_error=True)
        self.crt: Any = importlib.import_module("msvcrt")
        self._configure_signatures()
        self.user_sid = self._current_user_sid()
        self.trusted = {self.user_sid, "S-1-5-18", "S-1-5-32-544"}
        trusted_installer_sid = self._account_sid("NT SERVICE\\TrustedInstaller")
        self.ancestry_trusted = self.trusted | {trusted_installer_sid}

    def _configure_signatures(self) -> None:
        definitions = [
            *_kernel_signatures(self.kernel),
            *_security_signatures(self.security),
        ]
        for function, arguments, result in definitions:
            function.argtypes, function.restype = arguments, result

    def _current_user_sid(self) -> str:
        token = wintypes.HANDLE()
        self.check(
            self.security.OpenProcessToken(self.kernel.GetCurrentProcess(), 8, ctypes.byref(token))
        )
        try:
            size = wintypes.DWORD()
            self.security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            self.check(
                self.security.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size))
            )
            return self.sid_string(ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0])
        finally:
            cleanup([partial(self.close, token)])

    def _account_sid(self, account: str) -> str:
        sid_size, domain_size, kind = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        self.security.LookupAccountNameW(
            None,
            account,
            None,
            ctypes.byref(sid_size),
            None,
            ctypes.byref(domain_size),
            ctypes.byref(kind),
        )
        sid_buffer = ctypes.create_string_buffer(sid_size.value)
        domain = ctypes.create_unicode_buffer(domain_size.value)
        self.check(
            self.security.LookupAccountNameW(
                None,
                account,
                sid_buffer,
                ctypes.byref(sid_size),
                domain,
                ctypes.byref(domain_size),
                ctypes.byref(kind),
            )
        )
        return self.sid_string(sid_buffer)

    @staticmethod
    def check(result: Any) -> None:
        if not result:
            error = _native_ctypes.get_last_error()
            if error in (80, 183):
                raise FileExistsError("backup destination already exists")
            raise _native_ctypes.WinError(error)

    def sid_string(self, sid: Any) -> str:
        output = ctypes.c_void_p()
        self.check(self.security.ConvertSidToStringSidW(sid, ctypes.byref(output)))
        try:
            return ctypes.wstring_at(output)
        finally:
            cleanup([partial(self.kernel.LocalFree, output)])

    def private_descriptor(self, *, directory: bool = False) -> ctypes.c_void_p:
        descriptor = ctypes.c_void_p()
        flags = "OICI" if directory else ""
        sddl = f"O:{self.user_sid}D:P(A;{flags};FA;;;{self.user_sid})(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)"
        self.check(
            self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(descriptor), None
            )
        )
        return descriptor

    def open_directory(self, path: Path) -> Any:
        handle = self.kernel.CreateFileW(str(path), 0x20080, 3, None, 3, 0x02200000, None)
        if handle == ctypes.c_void_p(-1).value:
            error = _native_ctypes.get_last_error()
            raise _native_ctypes.WinError(error)
        return handle

    def verify_handle(
        self, handle: Any, *, private: bool, directory: bool, path: Path
    ) -> _FileInformation:
        info = _FileInformation()
        self.check(self.kernel.GetFileInformationByHandle(handle, ctypes.byref(info)))
        if info.attributes & 0x400:
            raise RegistryPrivacyError(path, RegistryPrivacyReason.REPARSE_POINT)
        if bool(info.attributes & 0x10) != directory:
            raise RegistryPrivacyError(
                path,
                RegistryPrivacyReason.NOT_A_FOLDER
                if directory
                else RegistryPrivacyReason.FILE_NOT_REGULAR,
            )
        filesystem = ctypes.create_unicode_buffer(32)
        self.check(
            self.kernel.GetVolumeInformationByHandleW(
                handle, None, 0, None, None, None, filesystem, len(filesystem)
            )
        )
        if filesystem.value.upper() != "NTFS":
            raise RegistryPrivacyError(path, RegistryPrivacyReason.NOT_LOCAL_NTFS)
        if not info.index_high and not info.index_low:
            raise RegistryPrivacyError(path, RegistryPrivacyReason.NOT_LOCAL_NTFS)
        owner, acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        result = self.security.GetSecurityInfo(
            handle,
            1,
            5,
            ctypes.byref(owner),
            None,
            ctypes.byref(acl),
            None,
            ctypes.byref(descriptor),
        )
        if result:
            raise OSError(result, "cannot inspect backup security descriptor")
        try:
            trusted = self.trusted if private else self.ancestry_trusted
            acl_reason = (
                RegistryPrivacyReason.WINDOWS_ACL if private else RegistryPrivacyReason.PARENT_ACL
            )
            owner_sid = self.sid_string(owner)
            if not acl:
                raise RegistryPrivacyError(path, acl_reason)
            if owner_sid not in trusted:
                raise RegistryPrivacyError(
                    path, _owner_reason(private=private, directory=directory)
                )
            count = ctypes.cast(acl, ctypes.POINTER(_AclHeader)).contents.count
            for index in range(count):
                pointer = ctypes.c_void_p()
                self.check(self.security.GetAce(acl, index, ctypes.byref(pointer)))
                ace = ctypes.cast(pointer, ctypes.POINTER(_AllowAce)).contents
                if ace.kind == 1:
                    continue
                if ace.flags & 8 and not (private and directory and ace.flags & 3):
                    continue
                if ace.kind != 0:
                    raise RegistryPrivacyError(path, acl_reason)
                if pointer.value is None:
                    raise OSError("cannot inspect backup ACL entry")
                sid = self.sid_string(pointer.value + _AllowAce.sid.offset)
                forbidden = (
                    _PRIVATE_UNTRUSTED_ACCESS_MASK if private else _ANCESTOR_UNTRUSTED_ACCESS_MASK
                )
                effective_sid = owner_sid if sid == "S-1-3-4" else sid
                if effective_sid not in trusted and ace.mask & forbidden:
                    logger.debug(
                        "registry ACL refused: owner=%s sid=%s flags=0x%02X mask=0x%08X",
                        owner_sid,
                        sid,
                        ace.flags & 0xFF,
                        ace.mask & forbidden,
                    )
                    raise RegistryPrivacyError(path, acl_reason)
        finally:
            cleanup([partial(self.kernel.LocalFree, descriptor)])
        return info

    def close(self, handle: Any) -> None:
        self.check(self.kernel.CloseHandle(handle))

    def create_directory(self, path: Path, acquired: Callable[[], None]) -> None:
        descriptor = self.private_descriptor(directory=True)
        try:
            attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            self.check(self.kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)))
            acquired()
        finally:
            cleanup([partial(self.kernel.LocalFree, descriptor)])

    def create_file(
        self, owned: _OwnedFile, *, allow_existing: bool = False, renamable: bool = True
    ) -> bool:
        # A held DELETE right conflicts with SQLite's open, which shares no delete and then
        # silently falls back to a read-only connection.
        access = 0xC0030000 if renamable else 0xC0020000
        descriptor = self.private_descriptor()
        try:
            attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            handle = self.kernel.CreateFileW(
                str(owned.path), access, 3, ctypes.byref(attributes), 1, 0x00200000, None
            )
            try:
                self.check(handle != ctypes.c_void_p(-1).value)
            except FileExistsError:
                if allow_existing:
                    return False
                raise
            owned.handle, owned.created = handle, True
            return True
        finally:
            cleanup([partial(self.kernel.LocalFree, descriptor)])

    def file_identity(self, handle: Any, path: Path) -> Identity:
        info = _FileInformation()
        self.check(self.kernel.GetFileInformationByHandle(handle, ctypes.byref(info)))
        if not info.index_high and not info.index_low:
            raise RegistryPrivacyError(path, RegistryPrivacyReason.NOT_LOCAL_NTFS)
        return info.volume, (info.index_high << 32) | info.index_low

    def open_file(self, path: Path) -> Any:
        handle = self.kernel.CreateFileW(str(path), 0x20080, 7, None, 3, 0x00200000, None)
        if handle == ctypes.c_void_p(-1).value:
            error = _native_ctypes.get_last_error()
            if error in (2, 3):
                raise FileNotFoundError(error, "registry file is absent", str(path))
            failure = _native_ctypes.WinError(error)
            failure.add_note(f"opening registry file {path}")
            raise failure
        return handle


def _open_chain(
    api: _WindowsAPI, path: Path, *, create: bool = False
) -> list[tuple[Path, Any, tuple[int, int, int]]]:
    if not path.drive or path.drive.startswith("\\\\") or any(":" in p for p in path.parts[1:]):
        raise RegistryPrivacyError(path, RegistryPrivacyReason.NOT_LOCAL_NTFS)
    for name in path.parts[1:]:
        _validate_name(name, path=path)
    handles: list[tuple[Path, Any, tuple[int, int, int]]] = []
    try:
        for part in [*reversed(path.parents), path]:
            if create and part != Path(path.anchor):
                with suppress(FileExistsError):
                    api.create_directory(part, lambda: None)
            handle = api.open_directory(part)
            try:
                info = api.verify_handle(handle, private=part == path, directory=True, path=part)
                handles.append((part, handle, (info.volume, info.index_high, info.index_low)))
            except BaseException:
                cleanup([partial(api.close, handle)])
                raise
        _verify_chain(api, path, handles)
        return handles
    except BaseException:
        cleanup([partial(api.close, handle) for _, handle, _ in reversed(handles)])
        raise


def _verify_chain(
    api: _WindowsAPI, path: Path, handles: list[tuple[Path, Any, tuple[int, int, int]]]
) -> None:
    for part, handle, expected in handles:
        info = api.verify_handle(handle, private=part == path, directory=True, path=part)
        if (info.volume, info.index_high, info.index_low) != expected:
            raise RegistryPrivacyError(part, RegistryPrivacyReason.PATH_CHANGED)
        reopened = api.open_directory(part)
        try:
            current = api.verify_handle(reopened, private=part == path, directory=True, path=part)
            if (current.volume, current.index_high, current.index_low) != expected:
                raise RegistryPrivacyError(part, RegistryPrivacyReason.PATH_CHANGED)
        finally:
            cleanup([partial(api.close, reopened)])


class _OwnedFile:
    def __init__(
        self, api: _WindowsAPI, path: Path, remove: Callable[[Identity], None] | None = None
    ) -> None:
        self.api, self.path, self._remove = api, path, remove
        self.handle: Any = None
        self._fd: int | None = None
        self._identity: Identity | None = None
        self.created = False

    @property
    def identity(self) -> Identity:
        if self._identity is None:
            raise RuntimeError("registry file identity is unknown")
        return self._identity

    @property
    def fd(self) -> int:
        if self._fd is None:
            raise RuntimeError("registry file descriptor is closed")
        return self._fd

    def capture_identity(self) -> None:
        self._identity = self.api.file_identity(self.handle, self.path)

    def to_descriptor(self, flags: int) -> None:
        self._fd = self.api.crt.open_osfhandle(self.handle, flags | 0x8000)
        self.handle = None

    def close_descriptor(self) -> None:
        fd, handle = self._fd, self.handle
        self._fd, self.handle = None, None
        if fd is not None:
            os.close(fd)
        elif handle is not None:
            self.api.close(handle)

    def retain_name(self) -> None:
        self.created = False

    def remove_name(self) -> None:
        if self.created:
            if self._identity is None:
                raise OSError("registry cleanup retained a private entry with unknown identity")
            if self._remove is not None:
                self._remove(self._identity)


@contextmanager
def _owned_file(
    api: _WindowsAPI, path: Path, remove: Callable[[Identity], None] | None = None
) -> Iterator[_OwnedFile]:
    owned = _OwnedFile(api, path, remove)
    try:
        yield owned
    finally:
        cleanup([owned.close_descriptor, owned.remove_name])


def _remove_file(api: _WindowsAPI, path: Path, expected: Identity) -> None:
    try:
        handle = api.open_file(path)
    except FileNotFoundError:
        return
    try:
        if api.file_identity(handle, path) != expected:
            raise RegistryPrivacyError(path, RegistryPrivacyReason.CLEANUP_FILE_SUBSTITUTED)
        path.unlink()
    finally:
        cleanup([partial(api.close, handle)])


@contextmanager
def registry_scope(
    path: Path, names: tuple[str, ...], *, create: bool
) -> Iterator[Callable[[], None]]:
    for name in names:
        _validate_name(name, path=path / name)
    api = _WindowsAPI()
    handles = _open_chain(api, path, create=create)
    allow_missing_main = create

    def check() -> None:
        _verify_chain(api, path, handles)
        for name in names:
            child = path / name
            try:
                handle = api.open_file(child)
            except FileNotFoundError:
                if name != names[0] or allow_missing_main:
                    continue
                raise
            try:
                api.verify_handle(handle, private=True, directory=False, path=child)
            finally:
                cleanup([partial(api.close, handle)])

    def verify() -> None:
        retry_access_denied(check)

    try:
        verify()
        if create:
            child = path / names[0]
            with _owned_file(api, child, partial(_remove_file, api, child)) as owned:
                if api.create_file(owned, allow_existing=True, renamable=False):
                    owned.capture_identity()
                    api.verify_handle(owned.handle, private=True, directory=False, path=child)
                    allow_missing_main = False
                    verify()
                    owned.close_descriptor()
                    owned.retain_name()
        allow_missing_main = False
        verify()
        yield verify
        verify()
    finally:
        cleanup([partial(api.close, handle) for _, handle, _ in reversed(handles)])


class BackupDirectory:
    def __init__(self, path: Path) -> None:
        self.path, self._api = path, _WindowsAPI()
        self._handles = _open_chain(self._api, path)

    def verify(self) -> None:
        _verify_chain(self._api, self.path, self._handles)

    def exists(self, name: str) -> bool:
        _validate_name(name, path=self.path / name)
        return os.path.lexists(self.path / name)

    @contextmanager
    def workspace(self, name: str) -> Iterator[BackupDirectory]:
        _validate_name(name, path=self.path / name)
        self.verify()
        path = self.path / name
        created = False
        expected = None
        private = None

        def acquired() -> None:
            nonlocal created
            created = True

        def remove() -> None:
            if created:
                if expected is None:
                    raise OSError(
                        "registry cleanup retained a private workspace with unknown identity"
                    )
                self.remove_workspace(name, expected)

        try:
            self._api.create_directory(path, acquired)
            handle = self._api.open_directory(path)
            try:
                expected = self._api.file_identity(handle, path)
            finally:
                cleanup([partial(self._api.close, handle)])
            private = BackupDirectory(path)
            yield private
        finally:
            cleanup(([private.close] if private is not None else []) + [remove])

    @contextmanager
    def created_file(self, name: str) -> Iterator[_OwnedFile]:
        _validate_name(name, path=self.path / name)
        self.verify()
        with _owned_file(self._api, self.path / name, partial(self.remove_file, name)) as owned:
            self._api.create_file(owned)
            owned.capture_identity()
            self._api.verify_handle(owned.handle, private=True, directory=False, path=owned.path)
            owned.to_descriptor(os.O_RDWR)
            yield owned

    @contextmanager
    def snapshot_reader(self, name: str, expected: Identity) -> Iterator[int]:
        self.verify_file(name, expected)
        with _owned_file(self._api, self.path / name) as owned:
            owned.handle = self._api.kernel.CreateFileW(
                str(owned.path), 0x80020000, 3, None, 3, 0x00200000, None
            )
            if owned.handle == ctypes.c_void_p(-1).value:
                owned.handle = None
                error = _native_ctypes.get_last_error()
                raise _native_ctypes.WinError(error)
            self._api.verify_handle(owned.handle, private=True, directory=False, path=owned.path)
            owned.to_descriptor(os.O_RDONLY)
            if (
                self._api.file_identity(self._api.crt.get_osfhandle(owned.fd), owned.path)
                != expected
            ):
                raise RegistryPrivacyError(owned.path, RegistryPrivacyReason.SNAPSHOT_CHANGED)
            yield owned.fd

    def verify_file(self, name: str, expected: Identity) -> None:
        _validate_name(name, path=self.path / name)
        self.verify()
        handle = self._api.open_file(self.path / name)
        try:
            if self._api.file_identity(handle, self.path / name) != expected:
                raise RegistryPrivacyError(
                    self.path / name, RegistryPrivacyReason.BACKUP_FILE_CHANGED
                )
            self._api.verify_handle(handle, private=True, directory=False, path=self.path / name)
        finally:
            cleanup([partial(self._api.close, handle)])

    def publish(self, staged: str, final: str, expected: Identity, fd: int) -> None:
        _validate_name(final, path=self.path / final)
        self.verify_file(staged, expected)
        name = str(self.path / final).encode("utf-16-le")
        buffer = ctypes.create_string_buffer(_RenameInformation.name.offset + len(name) + 2)
        info = ctypes.cast(buffer, ctypes.POINTER(_RenameInformation)).contents
        info.replace, info.root, info.length = 0, None, len(name)
        ctypes.memmove(ctypes.addressof(buffer) + _RenameInformation.name.offset, name, len(name))
        self._api.check(
            self._api.kernel.SetFileInformationByHandle(
                self._api.crt.get_osfhandle(fd), 3, buffer, len(buffer)
            )
        )

    def check_published_directory(self) -> None:
        self.verify()

    def remove_file(self, name: str, expected: Identity) -> None:
        _validate_name(name, path=self.path / name)
        _remove_file(self._api, self.path / name, expected)

    def remove_workspace(self, name: str, expected: Identity) -> None:
        _validate_name(name, path=self.path / name)
        path = self.path / name
        handle = self._api.open_directory(path)
        try:
            if self._api.file_identity(handle, path) != expected:
                raise RegistryPrivacyError(
                    path, RegistryPrivacyReason.CLEANUP_WORKSPACE_SUBSTITUTED
                )
        except BaseException:
            cleanup([partial(self._api.close, handle)])
            raise
        cleanup([partial(self._api.close, handle), path.rmdir])

    def close(self) -> None:
        handles, self._handles = self._handles, []
        cleanup([partial(self._api.close, handle) for _, handle, _ in reversed(handles)])
