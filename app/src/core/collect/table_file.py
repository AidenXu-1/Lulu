"""Publish a completed collection table to the exact file chosen in the save dialog."""
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import stat
from uuid import uuid4


_CHANGED = '导出期间目标文件已变化，原文件已保留，请重新选择保存位置'
# sys/stdio.h, macOS. Neither operation can silently replace a newly created file.
_RENAME_SWAP = 0x2
_RENAME_EXCL = 0x4


def _rename(fd, source, destination, flag):
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameatx_np
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if rename(fd, os.fsencode(source), fd, os.fsencode(destination), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _version(path, fd=None):
    try:
        info = os.stat(path, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class TableDestination:
    path: Path
    parent_id: tuple
    version: tuple | None

    @classmethod
    def selected(cls, chosen, suffix):
        chosen = Path(chosen)
        path = chosen if chosen.suffix.lower() == suffix else chosen.with_suffix(suffix)
        parent = path.parent.stat()
        version = _version(path)
        if version is not None:
            if not stat.S_ISREG(version[2]):
                raise ValueError('请选择普通文件作为表格的保存位置')
            if chosen != path:
                raise ValueError('补全扩展名后文件已存在，请直接选择该文件或换一个名称')
        return cls(path, (parent.st_dev, parent.st_ino), version)

    def write(self, writer, cancelled=lambda: False):
        parent, name = self.path.parent, self.path.name
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        staged = 'Lulu-导出-' + uuid4().hex + self.path.suffix
        remove_staged = False
        try:
            location = os.fstat(fd)
            if (location.st_dev, location.st_ino) != self.parent_id:
                raise ValueError(_CHANGED)
            # Keep the working file open so the writer cannot follow a replacement
            # path, including if the destination folder itself is renamed.
            with os.fdopen(os.open(staged, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), 'w+b') as stream:
                remove_staged = True
                writer(stream)
                stream.flush()
                if cancelled():
                    return False
                os.fsync(stream.fileno())
                location = parent.stat()
                if (location.st_dev, location.st_ino) != self.parent_id or _version(name, fd) != self.version:
                    raise ValueError(_CHANGED)
                published = os.fstat(stream.fileno())
                candidate = _version(staged, fd)
                if not candidate or candidate[:2] != (published.st_dev, published.st_ino):
                    remove_staged = False
                    raise ValueError(_CHANGED)
                if self.version is None:
                    _rename(fd, staged, name, _RENAME_EXCL)
                    remove_staged = False
                    return True
                # Exchange in one filesystem operation. Even on a crash both files
                # survive, and the selected name always points at a complete file.
                _rename(fd, staged, name, _RENAME_SWAP)
                remove_staged = False
                displaced = _version(staged, fd)
                if displaced and displaced[:-1] == self.version[:-1]:
                    remove_staged = True
                    return True
                # A different writer won the race after the last check. Restore its
                # file if our own output still occupies the destination.
                current = _version(name, fd)
                try:
                    if current is None:
                        _rename(fd, staged, name, _RENAME_EXCL)
                        raise ValueError(_CHANGED)
                    if current[:-1] == candidate[:-1]:
                        _rename(fd, staged, name, _RENAME_SWAP)
                        restored = _version(staged, fd)
                        if restored and restored[:-1] == candidate[:-1]:
                            remove_staged = True
                            raise ValueError(_CHANGED)
                except OSError as exc:
                    raise ValueError(f'无法还原保存位置，原文件保存在 {parent / staged}') from exc
                raise ValueError(f'导出期间文件再次变化，另一份文件保存在 {parent / staged}')
        except (FileExistsError, FileNotFoundError) as exc:
            raise ValueError(_CHANGED) from exc
        finally:
            try:
                if remove_staged:
                    os.unlink(staged, dir_fd=fd)
            finally:
                os.close(fd)
