"""Single-work comment collection in the approved Lulu workspace."""
from __future__ import annotations

from pathlib import Path
import re
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QIODevice, QSaveFile, QStandardPaths, QThread, Signal, Slot
from PySide6.QtWidgets import QApplication, QFileDialog, QVBoxLayout, QWidget

from ..core.collect.comment_pages import CommentReadError, single_work_url
from ..core.collect.comment_library import CommentLibrary
from ..core.collect import comment_materials as materials
from ..core.collect.douyin_comments import collect_comments
from .approved_workspaces import ApprovedWorkspaceView
from .indextts2_settings import reduced_motion


class _CommentWorker(QThread):
    progress = Signal(str)
    roots_ready = Signal()

    def __init__(self, url, browser_path, parent):
        super().__init__(parent)
        self.url = url
        self.browser_path = browser_path
        self.finish_replies = Event()
        self.result = None
        self.error = ""

    def run(self):
        try:
            self.result = collect_comments(self.url, browser_path=self.browser_path,
                progress=self.progress.emit, cancelled=self.isInterruptionRequested,
                roots_ready=self.roots_ready.emit, finish_replies=self.finish_replies.is_set)
        except (CommentReadError, InterruptedError) as exc:
            self.error = str(exc)
        except Exception as exc:
            if getattr(exc, "code", "") in {"profile_busy", "profile_in_use", "browser_port_busy"}:
                self.error = "抖音专用浏览器正在使用，请在当前操作结束后重试"
            else:
                self.error = "无法读取作品，请检查专用浏览器、抖音登录与网络后重试"


class _LibraryWorker(QThread):
    def __init__(self, operation, callback, parent):
        super().__init__(parent)
        self.operation = operation
        self.callback = callback
        self.value = None
        self.failed = False

    def run(self):
        try:
            self.value = self.operation()
        except Exception:
            self.failed = True


class CommentCollectionPage(QWidget):
    archived = Signal()
    collect_requested = Signal()
    document_requested = Signal(str)
    record_requested = Signal(int, str, str)
    record_warmed = Signal(int, str, str)
    record_prepared = Signal(str)
    record_revealed = Signal(str)
    records_changed = Signal(object)

    def __init__(self, browser_path=None, account=None, parent=None, *, library_mode=False):
        super().__init__(parent)
        self.library_mode = library_mode
        self._disk_workers = set()
        self._unsaved = None
        self._saving = False
        self._browser_path = browser_path
        self._account = account
        self._published_account = None
        self._worker = None
        self._finish_read = None
        self._pending_record = None
        actions = {"copy": self._copy, "save": self._save, "trashCaptures": self._trash_captures}
        if library_mode:
            actions.update(listCaptures=self._list, openCapture=self._open_capture, collect=self._go_collect,
                           recordPrepared=self._record_prepared, recordRevealed=self._record_revealed,
                           deletedCaptures=self._deleted, setDeleted=self._set_deleted,
                           restoreCaptureFile=self._restore_capture_file,
                           captureKeys=self._capture_keys,
                           materials=self._materials, favorites=self._favorites, favorite=self._favorite, documents=self._documents, cite=self._cite)
        else:
            actions.update(read=self._read, cancel=self._cancel, finishReplies=self._finish_replies,
                           login=self._login, retryArchive=self._retry_archive,
                           recentCaptures=self._recent, openRecord=self._go_record, warmRecord=self._warm_record)
        self.view = ApprovedWorkspaceView(self, "comments", ["workspace.css", "workspace.js", "library.js", "tasks.js", "tasks.css"],
            ["paper.png", "channel.js", "collection-login.js", "select-controls.js", "select-controls.css"], self._opened,
            actions, payload_limits={"copy": 32 * 1024**2, "save": 64 * 1024**2, "cite": 8 * 1024**2, "trashCaptures": 8 * 1024**2},
            fragment="library" if library_mode else "")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view)

    def _opened(self):
        self.view.bridge.send("motion", reduced_motion())
        if self.library_mode:
            self._deliver_record()
        else:
            self.refresh_account()

    def showEvent(self, event):
        super().showEvent(event)
        if self.library_mode:
            self.refresh_library()
        else:
            self.refresh_account()
            self.view.bridge.send("collectionShown", True)

    def prepare_record(self, number: int, digest: str, token: str) -> None:
        self._pending_record = dict(number=number, digest=digest, token=token)
        self._deliver_record()

    def _deliver_record(self):
        if self._pending_record and self.view.bridge.is_ready:
            record, self._pending_record = self._pending_record, None
            self.view.bridge.send("prepareCommentRecord", record)

    def _record_prepared(self, finish, token):
        if not isinstance(token, str) or len(token) != 32:
            raise ValueError("采集记录位置无效")
        finish(True)
        self.record_prepared.emit(token)

    def cancel_record_preparation(self):
        self._pending_record = None
        self.view.bridge.send("cancelCommentRecord", True)

    def reveal_record(self, token: str):
        self.view.bridge.send("commentRecordShown", token)

    def _record_revealed(self, finish, token):
        if not isinstance(token, str) or len(token) != 32:
            raise ValueError("采集记录位置无效")
        finish(True)
        self.record_revealed.emit(token)

    def refresh_recent(self, removed):
        self.view.bridge.send("recentRecordsChanged", removed)

    def refresh_library(self):
        if self.isVisible():
            self.view.bridge.send("libraryChanged", True)

    def _disk(self, operation, callback):
        worker = _LibraryWorker(operation, callback, self)
        self._disk_workers.add(worker)
        worker.finished.connect(self._disk_done)
        worker.start()

    @Slot()
    def _disk_done(self):
        worker = self.sender()
        self._disk_workers.discard(worker)
        try:
            worker.callback(worker.value, worker.failed)
        finally:
            worker.deleteLater()

    def _list(self, finish, *, sync=False, **filters):
        store = CommentLibrary()
        def load():
            if sync:
                store.restore_returned()
            skipped = store.sync_cli() if sync else 0
            if (filters.get("query") or filters.get("stars")) and filters.get("after") is None:
                skipped += materials.prepare(store)
            return dict(**materials.task_cards(store, **filters), skipped=skipped)
        self._disk(load, lambda value, failed: finish(value, message="采集任务暂时无法读取，请重试" if failed else ""))

    def _recent(self, finish, *, after=None, ceiling=None, sync=False):
        store = CommentLibrary()

        def load():
            if sync:
                store.restore_returned()
            skipped = store.sync_cli() if sync else 0
            return dict(store.recent_tasks(after=after, ceiling=ceiling), skipped=skipped)

        self._disk(load, lambda value, failed: finish(value, message="最近采集暂时无法读取，请重试" if failed else ""))

    def _record_key(self, number, digest, frame):
        if (type(number) is not int or not 0 < number <= 2**31-1 or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest) or not isinstance(frame, str) or len(frame) > 160):
            raise ValueError("请选择一份采集记录")
        return number, digest, frame

    def _go_record(self, finish, number, digest, frame=""):
        key = self._record_key(number, digest, frame)
        finish(True)
        self.record_requested.emit(*key)

    def _warm_record(self, finish, number, digest, frame=""):
        key = self._record_key(number, digest, frame)
        finish(True)
        self.record_warmed.emit(*key)

    def _deleted(self, finish, after=None):
        store = CommentLibrary()
        self._disk(lambda: store.deleted_tasks(after), lambda value, failed: finish(
            value, message="已删除的记录暂时无法读取，请重试" if failed else ""))

    def _capture_keys(self, finish, query="", ceiling=None):
        store = CommentLibrary()
        self._disk(lambda: materials.task_cards(store, query, ceiling=ceiling, keys_only=True),
                   lambda value, failed: finish(value, message="无法全选记录，请重试" if failed else ""))

    def _change_records(self, finish, operation, failure_message, *, removed=()):
        def change():
            try:
                return operation(), ""
            except (OSError, ValueError) as error:
                return None, str(error)

        def done(value, failed):
            if failed:
                finish(message=failure_message)
                return
            count, issue = value
            if issue:
                finish(message=issue)
            else:
                finish(count)
                self.records_changed.emit(removed)

        self._disk(change, done)

    def _trash_captures(self, finish, keys):
        self._change_records(finish, lambda: CommentLibrary().trash_captures(keys),
                             "未能移入系统废纸篓，原记录已保留", removed=keys)

    def _restore_capture_file(self, finish):
        path, _ = QFileDialog.getOpenFileName(self, "恢复采集记录", "", "Lulu 采集记录 (*.lulucomments)")
        if not path:
            finish(0)
            return
        self._change_records(finish, lambda: CommentLibrary().restore_archive(path),
                             "采集记录无法恢复，请检查文件后重试")

    def _set_deleted(self, finish, number, digest, deleted):
        if deleted is not False:
            raise ValueError("请选择已删除的旧记录")
        store = CommentLibrary()
        label = "恢复"

        def done(changed, failed):
            if failed:
                finish(message=f"{label}未完成，请重试")
            elif not changed:
                finish(message="这条采集记录的状态已变化，请返回评论库刷新")
            else:
                finish(True)
                self.records_changed.emit(())

        self._disk(lambda: store.set_deleted(number, digest, deleted), done)

    def _materials(self, finish, **filters):
        store = CommentLibrary()
        self._disk(lambda: materials.task_lines(store, **filters), lambda value, failed:
                   finish(value, message="评论素材暂时无法读取，请重试" if failed else ""))

    def _favorites(self, finish, query="", before=None):
        self._disk(lambda: materials.favorite_lines(CommentLibrary(), query, before), lambda value, failed:
                   finish(value, message="收藏暂时无法读取，请重试" if failed else ""))

    def _favorite(self, finish, work, cid, enabled, number):
        store = CommentLibrary()
        self._disk(lambda: materials.favorite(store, work, cid, enabled, number), lambda value, failed:
                   finish(value, message="收藏未保存，请重试" if failed else ""))

    def _documents(self, finish):
        self._disk(materials.documents, lambda value, failed:
                   finish(value, message="文稿列表暂时无法读取" if failed else ""))

    def _cite(self, finish, keys, document, context):
        editor = getattr(self.window(), "library_page", None)
        if editor is not None and editor.dirty:
            finish(message="文稿中还有未保存的编辑。请先到文稿库保存，再引用。")
            return
        store = CommentLibrary()

        def cite():
            try:
                return materials.cite(store, keys, document, context), ""
            except materials.QuoteSourceUnavailable as error:
                return None, str(error)

        def done(value, failed):
            if failed:
                finish(message="未能写入文稿，请检查目标文稿后重试")
                return
            document_id, issue = value
            if issue:
                finish(message=issue)
                return
            finish(True)
            self.document_requested.emit(document_id)

        self._disk(cite, done)

    def _open_capture(self, finish, number, digest):
        store = CommentLibrary()
        def read():
            capture = store.read(number, digest)
            materials.prepare(store, number=number)
            with store.connect() as db:
                saved = db.execute("""SELECT s.cid FROM active_comment_stars s JOIN material_lines l
                    ON l.work=s.work AND l.cid=s.cid WHERE l.number=?""", (number,)).fetchall()
            return dict(capture, starred=[r[0] for r in saved])
        self._disk(read, lambda value, failed:
                   finish(value, message="无法核对这份本地记录，原资料已保留" if failed else ""))

    def _go_collect(self, finish):
        finish(True)
        self.collect_requested.emit()

    @Slot()
    def refresh_account(self):
        if not self.view.bridge.is_ready:
            return
        state = self._account.collection_account_status()
        if state != self._published_account:
            self._published_account = state
            self.view.bridge.send("account", state)

    def _login(self, finish, *, cancel=False):
        if type(cancel) is not bool:
            raise ValueError()

        def feedback(message):
            self.view.bridge.send("accountFeedback", message)

        started = self._account.collection_browser_login(self._browser_path(), feedback, cancel=cancel)
        self.refresh_account()
        finish(started)

    def _read(self, finish, text):
        if self._worker is not None or self._saving:
            finish(message="正在读取另一条作品")
            return
        blocked = self._account.collection_retry_blocked()
        if blocked:
            finish(message=blocked)
            return
        try:
            url = single_work_url(text)
        except CommentReadError as exc:
            finish(message=str(exc))
            return
        worker = _CommentWorker(url, self._browser_path(), self)
        self._capture_store = CommentLibrary()
        self._cancel_requested = False
        self._finish_read = finish
        self._worker = worker
        worker.progress.connect(self._progress)
        worker.roots_ready.connect(self._roots_ready)
        worker.finished.connect(self._done)
        worker.start()
        self.refresh_account()

    @Slot()
    def _roots_ready(self):
        self.view.bridge.send("rootsReady", True)

    def _finish_replies(self, finish):
        if self._worker is not None:
            self._worker.finish_replies.set()
        finish(True)

    @Slot(str)
    def _progress(self, message):
        self.view.bridge.send("progress", message)

    @Slot()
    def _done(self):
        worker = self._worker
        finish = self._finish_read
        self._worker = self._finish_read = None
        try:
            if self._cancel_requested:
                finish(message="已取消读取")
            elif worker.result is None or worker.error:
                finish(message=worker.error or "已取消读取")
            else:
                result = dict(worker.result, taskId=uuid4().hex)
                self._unsaved = (self._capture_store, result)
                def archived(failed):
                    if failed:
                        finish(dict(result, archiveFailed=True))
                    else:
                        finish(dict(shortUrl=result["shortUrl"], replyNotice=result.get("replyNotice", "")))
                self._archive(archived)
        finally:
            worker.deleteLater()
            self.refresh_account()

    def _archive(self, done):
        store, result = self._unsaved
        self._saving = True
        self.view.bridge.send("archiving", True)
        def saved(_, failed):
            self._saving = False
            if not failed:
                self._unsaved = None
                self.archived.emit()
            done(failed)
        self._disk(lambda: store.save(result), saved)

    def _retry_archive(self, finish):
        if self._saving or self._worker is not None or self._unsaved is None:
            finish(message="请等待当前操作完成")
            return
        self._archive(lambda failed: finish(not failed, message="未能保存，请检查可用空间后重试" if failed else ""))

    def _cancel(self, finish):
        if self._worker is not None:
            self._cancel_requested = True
            self._worker.requestInterruption()
            self._progress("正在取消读取")
        finish(True)

    def _copy(self, finish, text):
        if not isinstance(text, str) or not text:
            raise ValueError()
        QApplication.clipboard().setText(text)
        finish(True)

    def _save(self, finish, text, name):
        if (not isinstance(text, str) or not text.startswith("\ufeff") or not isinstance(name, str)
                or not re.fullmatch(r"(?:抖音评论_[0-9]{12,24}_[0-9条回复_]+|评论素材_[0-9]+条)\.csv", name)):
            raise ValueError()
        directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        path, _ = QFileDialog.getSaveFileName(self, "导出评论", str(Path(directory) / name), "CSV 文件 (*.csv)")
        if not path:
            finish(False)
            return
        file = QSaveFile(path)
        data = text.encode("utf-8")
        if (not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data)
                or not file.commit()):
            finish(message="保存失败，请检查目录权限与可用空间后重试")
            return
        finish(True)
