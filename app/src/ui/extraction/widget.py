"""Narrow native bridge: the page cannot supply paths or execute arbitrary commands."""
import json
import time
import threading
from concurrent.futures import Future
from queue import SimpleQueue, Empty
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QTimer, QUrl, Signal, Slot, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget, QVBoxLayout, QFileDialog
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineUrlRequestInterceptor, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from ...core.task import TaskState, TaskExecutionPolicy
from ...core.collect.preferences import MaterialPreferenceSnapshot
from ...core.extraction import outputs, has_unsaved_result
from ..agent_workspace.runtime import prepare_webengine_runtime

ROOT = Path(__file__).resolve().parent
EDITABLE = {TaskState.PENDING, TaskState.FAILED, TaskState.CANCELLED}

def needs_result_save(task):
    return has_unsaved_result(task) and (task.message=='结果待保存'
                                       or getattr(task,'_core_recovered_result',False))

def has_document(task):
    if task.library_id:
        return True
    if task.state is not TaskState.DONE:
        return False
    reference = getattr(task, '_core_result_ref', None)
    return bool((task.transcript and task.transcript.text.strip()) or
                (isinstance(reference, str) and reference.startswith('lulu-result:')))

class Resources(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, request):
        url = request.requestUrl()
        allowed = url.scheme() == 'qrc' and url.path() == '/qtwebchannel/qwebchannel.js'
        if url.scheme() == 'file':
            path = Path(url.toLocalFile()).resolve()
            allowed = path == ROOT/'index.html' or path.is_relative_to(ROOT/'assets')
        request.block(not allowed)

class Page(QWebEnginePage):
    def acceptNavigationRequest(self, url, kind, main):
        return main and url == QUrl.fromLocalFile(str(ROOT/'index.html'))
    def createWindow(self, kind): return None

class View(QWebEngineView):
    filesDropped = Signal(list)
    dragStateChanged = Signal(bool)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drag_active = False

    def _set_drag_active(self, active):
        if self._drag_active != active:
            self._drag_active = active
            self.dragStateChanged.emit(active)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()
            self._set_drag_active(True)
        else:
            event.ignore()
            self._set_drag_active(False)

    def dragMoveEvent(self, event): self.dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drag_active(False)
        urls = event.mimeData().urls()
        if urls and all(u.isLocalFile() for u in urls):
            self.filesDropped.emit([u.toLocalFile() for u in urls]);event.acceptProposedAction()
        else: event.ignore()

class Bridge(QObject):
    snapshot = Signal(str)
    intake = Signal(str)
    reply = Signal(str, str)
    notice = Signal(str)
    linkInput = Signal(str)
    def __init__(self, widget): super().__init__(widget);self.widget=widget
    @Slot()
    def ready(self):
        if self.widget.closing: return
        self.widget.ready=True;self.widget.publish(force=True)
        self.widget._apply_drag_state(self.widget._drag_active)
        if self.widget._pending_link is not None:
            text=self.widget._pending_link;self.widget._pending_link=None
            self.linkInput.emit(text)

    @Slot(result='QVariantList')
    def recordingLevels(self):
        widget = self.widget
        if widget.closing or not widget.isVisible():
            return []
        main = widget.main
        deck = getattr(main, 'dual_recording', None)
        if deck is not None:
            return deck.meters()
        if getattr(main, '_recording_busy', '') or getattr(main, '_recording_stop_retry', False):
            return []
        source = getattr(main, '_rec_active_source', main._rec_source)
        result = []
        for kind, attr in (('microphone', '_recorder_obj'), ('system_audio', '_system_rec_session')):
            reader = getattr(getattr(main, attr, None), 'input_level', None)
            if source not in (kind, 'mixed'):
                result.append(0)
            elif reader is None:
                result.append(-2)
            else:
                try:
                    result.append(reader())
                except Exception:
                    # A transient driver read must not interrupt saving or the other meter.
                    result.append(-1)
        return [*result, main._rec_elapsed]

    @Slot(str,str,str)
    def request(self, request_id, action, raw):
        if self.widget.closing: return
        try:
            if len(raw)>65536 or len(request_id)>32: raise ValueError('操作内容过大')
            args=json.loads(raw)
            if type(args) is not dict: raise ValueError('操作参数无效')
            value=self.widget.dispatch(action,args)
            if isinstance(value, Future):
                value.add_done_callback(lambda result: self._completed(request_id, result))
            else:
                self.reply.emit(request_id,json.dumps(dict(ok=True,value=value),ensure_ascii=False))
        except Exception as exc:
            self.reply.emit(request_id,json.dumps(dict(ok=False,message=str(exc) if isinstance(exc,(ValueError,OSError,RuntimeError)) else '操作未完成，请重试'),ensure_ascii=False))
        self.widget.publish(force=True)

    def _completed(self, request_id, result):
        if self.widget.closing:
            return
        try:
            payload=dict(ok=True,value=result.result())
        except Exception as exc:
            payload=dict(ok=False,message=str(exc) if isinstance(exc,(ValueError,OSError,RuntimeError)) else '操作未完成，请重试')
        self.reply.emit(request_id,json.dumps(payload,ensure_ascii=False))

class ExtractionWorkspace(QWidget):
    def __init__(self, main):
        super().__init__(main)
        self.main=main;self.ready=False;self.closing=False;self._last='';self._ids={};self._next_id=1
        self._started={};self._elapsed={};self._deleting={};self._models=[]
        self._preferences={}
        self._pending_link=None
        self._models_at=0
        self._model_epoch=0
        self._model_pending=None
        self._model_results=SimpleQueue()
        from .batches import WorkspaceBatches
        self.batches = WorkspaceBatches(self)
        prepare_webengine_runtime()
        self.view=View(self);self.profile=QWebEngineProfile(QCoreApplication.instance())
        self.interceptor=Resources(self.profile);self.profile.setUrlRequestInterceptor(self.interceptor)
        # Let the native canvas paint one continuous paper surface under the titlebar.
        self.page=Page(self.profile,self.view);self.page.setBackgroundColor(QColor(Qt.GlobalColor.transparent))
        self.page.destroyed.connect(self.profile.deleteLater)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls,False)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,False)
        self.view.setPage(self.page);self.channel=QWebChannel(self.page);self.bridge=Bridge(self)
        self.channel.registerObject('extraction',self.bridge);self.page.setWebChannel(self.channel)
        self.view.filesDropped.connect(self.add_files)
        self._drag_active=False
        self.view.dragStateChanged.connect(self._apply_drag_state)
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.addWidget(self.view)
        self._last_tick_state = None
        self.timer=QTimer(self);self.timer.setInterval(200);self.timer.timeout.connect(lambda: self.publish(timer_tick=True));self.timer.start()
        self.view.load(QUrl.fromLocalFile(str(ROOT/'index.html')))

    def _apply_drag_state(self, active):
        self._drag_active=active
        state='true' if active else 'false'
        self.page.runJavaScript(f'document.getElementById("dropzone")?.classList.toggle("drag",{state})')

    def stage_link(self, text):
        """Fill the current input only; never create or start a task."""
        if self.closing: raise RuntimeError('内容提取页面已关闭，请重新打开后再试。')
        if type(text) is not str or len(text)>4096: raise ValueError('作品链接无效')
        if self.ready: self.bridge.linkInput.emit(text)
        else: self._pending_link=text

    def shutdown(self):
        # Closing ends the undo window. Only remove settled queue records;
        # never delete their source files, results or a running worker here.
        for tid in tuple(self._deleting):
            task = self.main._task(tid)
            if task and not task.is_active:
                self.main._delete_task(tid)
        self._deleting.clear()
        self.batches.shutdown()
        self.closing=True
        if self._model_pending is not None:
            self._model_pending.set()
        self.timer.stop()
        # Chromium may still deliver frame/transport callbacks after close.
        # Detaching a live channel during that interval can crash Qt 6.11.1.
        # Keep the page-owned channel until page destruction; all bridge entry
        # points and result callbacks already reject work while closing.

    def invalidate_model_status(self):
        self._models_at=0
        self._model_epoch+=1
        if self._model_pending is not None:
            self._model_pending.set()
        self._models=[dict(row, ready=False, checking=not row['cloud'], issue='') for row in self._models]

    def showEvent(self, event):
        super().showEvent(event)
        self.invalidate_model_status()
        self.publish(force=True)

    def hideEvent(self, event):
        self._model_epoch+=1
        if self._model_pending is not None:
            self._model_pending.set()
        super().hideEvent(event)

    def _refresh_models(self):
        while True:
            try:
                epoch, rows = self._model_results.get_nowait()
            except Empty:
                break
            self._model_pending=None
            if epoch == self._model_epoch and rows is not None:
                if self._models != rows:
                    self._models = rows
                self._models_at=time.monotonic()
        from ...core.engines.providers import PRESETS
        if not self._models:
            self._models=[dict(id=p.id, name=p.display_name.removeprefix('本地 · '), ready=False,
                checking=p.kind=='local', cloud=p.requires_network,
                detail='云端转录 · 音频会上传到服务商' if p.requires_network else '本地转录') for p in PRESETS.values() if not p.retired]
        if (not self.isVisible() or self._model_pending is not None
                or self._models_at and time.monotonic()-self._models_at <= 15):
            return
        cancel=self._model_pending=threading.Event()
        epoch, results, presets = self._model_epoch, self._model_results, tuple(p for p in PRESETS.values() if not p.retired)
        # The daemon captures no Qt object. A blocked volume cannot keep a
        # destroyed page alive, call back into it, or accumulate more workers.
        def read():
            from ...core.models_manager import is_ready
            rows=[]
            try:
                for preset in presets:
                    if cancel.is_set():
                        return
                    issue=''
                    try:
                        ready=is_ready(preset.id) if preset.kind=='local' else False
                    except Exception:
                        ready=False
                        issue='模型状态未能检查，稍后会重试'
                    rows.append(dict(id=preset.id, name=preset.display_name.removeprefix('本地 · '),
                        ready=ready, checking=False, issue=issue, cloud=preset.requires_network,
                        detail='云端转录 · 音频会上传到服务商' if preset.requires_network else '本地转录'))
            finally:
                results.put((epoch, None if cancel.is_set() else rows))
        threading.Thread(target=read, name='lulu-extraction-model-status', daemon=True).start()

    def initial_policy(self, source, kind):
        cfg=self.main.cfg
        return TaskExecutionPolicy(origin='single_link',mode='materialize',stable_key='',
            material_snapshot=MaterialPreferenceSnapshot('audio',False,False),
            media_destination='user_directory' if kind=='link' else 'none',media_directory=cfg.media_dir,
            prefer_subtitles=bool(cfg.prefer_subtitles),engine_name=None,requested_outputs=('text',))

    def add_files(self, paths):
        batches=getattr(self,'batches',None)
        if self.closing or batches is not None and batches.draining:
            self.bridge.notice.emit('正在保存任务并退出，请等待收尾后再添加文件')
            return
        supported={'.mp3','.wav','.m4a','.aac','.flac','.ogg','.opus','.aiff','.mp4','.mov','.mkv','.webm'}
        valid, rejected=[], []
        for value in paths:
            path=Path(value)
            try:
                if path.suffix.lower() not in supported:
                    raise ValueError('格式不支持，请选择音视频文件')
                if batches is not None and batches.enabled:
                    from ...core.agent_workspace.operations import actual_file
                    actual_file(str(path), maximum=2*1024**3)
                elif not path.is_file():
                    raise ValueError('文件不存在或是文件夹')
                valid.append(path)
            except (ValueError,OSError) as exc:
                rejected.append(f'{path.name[:80]}（{exc}）')
        if rejected:
            detail='；'.join(rejected[:3])+('；其余请检查文件格式和位置' if len(rejected)>3 else '')
            self.bridge.notice.emit(f'有 {len(rejected)} 项未加入：{detail}')
        if batches is not None and batches.enabled:
            if valid:
                batches.stage([dict(source=str(p),title=p.name,outputs=['text'],prefer_subtitles=False) for p in valid],
                                   name='本地文件' if len(valid)>1 else valid[0].name, group=len(valid)>1)
            return
        from ...core.engines.cloud_requests import cloud_ids
        if len(valid)>1 and self.main.cfg.engine_name in cloud_ids():
            self.open_cloud_batch(files=[str(p) for p in valid])
            return
        if len(paths)>500: raise ValueError('一次最多加入 500 个本地队列文件，更多文件可分批加入')
        added=[self.main._add_task(str(p),'file',p.name,defer_queue_refresh=True) for p in valid]
        if len(added)>1:
            from ...core.task import TaskGroup, TaskGroupMember
            group=TaskGroup(id=max([g.id for g in self.main.task_groups],default=0)+1,
                name='本地文件',members=[TaskGroupMember(stable_key='',title=t.title,source=t.source,kind=t.kind,task_id=t.id) for t in added])
            self.main.task_groups.append(group)
            self.main._next_group_id=group.id+1
        if added:
            self.main._refresh_badge();self.main._persist_task_queue()
        self.publish(force=True)

    def open_cloud_batch(self, *, files=None, links=None):
        from ..cloud_batch import CloudBatchDialog
        dialog = getattr(self.main,'_cloud_batch_dialog',None)
        if dialog is None:
            dialog = self.main._cloud_batch_dialog = CloudBatchDialog(self.main)
        if self.batches.enabled:
            dialog.setWindowTitle('旧版云端批次记录')
            dialog.note.setText('这里保留原有批次和结果。新任务请从内容提取或主页采集加入。')
            for control in (dialog.provider,dialog.provider_hint,dialog.quota,dialog.sources,
                            dialog.file_names,dialog.add,dialog.clear_button,dialog.start):
                control.hide()
        if files:
            dialog.files = list(dict.fromkeys([*dialog.files,*files]))
            dialog.file_names.setPlainText('\n'.join(dialog.files))
            dialog.add.setText(f'添加文件（已选 {len(dialog.files)}）')
        if links:
            old = dialog.sources.toPlainText().splitlines()
            dialog.sources.setPlainText('\n'.join(dict.fromkeys([*old,*links])))
        current = dialog.provider.findData(self.main.cfg.engine_name)
        if current >= 0:
            dialog.provider.setCurrentIndex(current)
        dialog.timer.start()
        dialog.show()
        dialog.raise_()
        dialog.refresh()

    def rows(self):
        from ...core.agent_workspace.extraction_batches import interaction_counts
        result=[];groups={m.task_id:g for g in self.main.task_groups for m in g.members}
        now=time.monotonic()
        for task in self.main.tasks:
            if task.id in self._deleting: continue
            if task.id not in self._ids:self._ids[task.id]=self._next_id;self._next_id+=1
            display_state=task.state
            if (display_state==TaskState.RUNNING and getattr(task,'_core_recovered_queue',False)
                    and getattr(self.main,'current',None) is None
                    and task.id==getattr(self.main,'_core_starting_task_id',None)):
                # No worker has started; show Continue while the Core outcome
                # is unknown, without altering the authoritative running claim.
                display_state=TaskState.QUEUED
            if display_state==TaskState.RUNNING:
                self._started.setdefault(task.id,now)
                self._elapsed[task.id]=int(now-self._started[task.id])
            else:
                self._started.pop(task.id,None)
            group=groups.get(task.id);policy=task.execution_policy;tr=task.transcript;meta=(tr.meta or {}) if tr else {}
            paused=bool(display_state==TaskState.QUEUED and group
                and group.id in getattr(self.main,'_paused_task_group_ids',set()))
            selected=outputs(policy)
            if policy and policy.requested_outputs is None:
                selected=('text',)+(('video',) if policy.material_snapshot.save_media and policy.material_snapshot.download_mode=='video' else ())+ (('cover',) if policy.material_snapshot.save_cover else ())
            from ...core.audio.extractor import extract_url
            url=extract_url(task.source) if task.kind=='link' else ''
            from urllib.parse import urlsplit
            host=urlsplit(url).hostname or '' if url else ''
            platform=next((p for domains,p in [(('douyin','iesdouyin'),'douyin'),(('bilibili','b23.tv'),'bilibili'),(('xiaohongshu','xhslink'),'xiaohongshu'),(('youtube','youtu.be'),'youtube'),(('xiaoyuzhou','xyzcdn'),'xiaoyuzhou')] if any(d in host for d in domains)),'other' if task.kind=='link' else 'local')
            duration=meta.get('duration')
            result.append(dict(id=self._ids[task.id],name=task.title,kind=task.kind,platform=platform,
                displayOrder=getattr(task,'_display_created_at',0) if hasattr(task,'_core_job_revision') else 1e15+self._ids[task.id],
                animateNew=bool(getattr(task,'_display_new',False) or not hasattr(task,'_core_job_revision')),
                duration=f'{int(duration)//60:02}:{int(duration)%60:02}' if isinstance(duration,(int,float)) and duration>=0 else '待识别',
                state={TaskState.PENDING:'waiting',TaskState.QUEUED:'queued',TaskState.RUNNING:'running',TaskState.DONE:'done',TaskState.FAILED:'error',TaskState.CANCELLED:'cancelled'}[display_state],
                outputs={k:k in selected for k in ('text','video','cover')},subs=bool(policy.prefer_subtitles) if policy else False,
                folder=(policy.media_directory if policy else None) or self.main.cfg.media_dir,
                group=str(group.id) if group else None,groupName=group.name if group else '',
                skipped=[dict(name=m.title,reason=m.skipped_reason) for m in group.members if m.is_skipped] if group else [],
                progress=task.progress,message='批次已暂停，点击继续' if paused else task.message,error=task.error,stage=getattr(task,'_execution_stage',''),
                model=policy.engine_name if policy else self.main.cfg.engine_name,elapsed=self._elapsed.get(task.id,0),
                readOnly=bool(getattr(task,'_core_view_only',False)),editableOutputs=task.kind=='link' and (policy is None or policy.origin=='single_link'),recovered=bool(paused or getattr(task,'_core_recovered_queue',False)),
                savePending=needs_result_save(task),
                stats=interaction_counts(meta.get('stats')) if task.kind=='link' else {},
                documentId=task.library_id,hasDocument=has_document(task),assets=meta.get('extraction_assets',{}),hasResult=bool(has_document(task) or meta.get('extraction_assets'))))
        return result

    def publish(self, force=False, *, timer_tick=False):
        if not self.ready or self.closing:return
        self.batches.refresh()
        for tid in tuple(self._deleting):
            task=self.main._task(tid)
            if time.monotonic() >= self._deleting[tid] and (task is None or task.state not in {TaskState.RUNNING,TaskState.QUEUED}):
                self._deleting.pop(tid,None)
                if task:self.main._delete_task(tid)
        self._refresh_models()
        main=self.main
        recorder=getattr(main,'_recorder_obj',None)
        recording_busy=getattr(main,'_recording_busy','')
        stop_retry = getattr(main, '_recording_stop_retry', False)
        if not recording_busy and not stop_retry and getattr(main, '_mixed_pending_stop', False):
            recording_busy = '正在保存录音'
        active_record=bool(recording_busy) or stop_retry or main._rec_elapsed_timer.isActive() or bool(recorder and recorder.is_recording()) or bool(getattr(main,'_mixed_pending_stop',False))
        deck = getattr(main, 'dual_recording', None)
        deck_state = deck.view() if deck is not None else None
        if deck is not None:
            active_record = deck.active
        current = getattr(main, 'current', None)
        active_task = current[0] if current else None
        undo = self.batches.undo_notice()
        batch_error = ('任务列表暂未更新，已有任务和结果保留。' + self.batches.error
                       if self.batches.error else self.batches.history_error)
        tick_state = (self.batches.enabled, self.batches.supported, batch_error, undo,
                      id(self._models), main.cfg.engine_name, main.cfg.recording_dir, main.cfg.media_dir,
                      active_record, recording_busy, stop_retry, main._rec_source, deck_state,
                      getattr(main,'_install_preparation_error',''), getattr(main,'_task_queue_store_failed',False),
                      getattr(main,'_task_queue_sync_retry_pending',False), len(main.tasks), len(main.task_groups),
                      getattr(active_task,'progress',None), getattr(active_task,'message',None),
                      getattr(active_task,'_execution_stage',None),
                      int(time.monotonic()) if self._started else None)
        # Mutations and Core replies publish explicitly. An idle timer only
        # services model checks, undo expiry, and the few live display values.
        if timer_tick and tick_state == self._last_tick_state:
            return
        self._last_tick_state = tick_state
        task_ids={t.id for t in main.tasks}
        skipped_groups=[dict(id=str(g.id),name=g.name,
            members=[dict(name=m.title,reason=m.skipped_reason) for m in g.members if m.is_skipped])
            for g in main.task_groups if any(m.is_skipped for m in g.members)
            and not any(m.task_id in task_ids for m in g.members)]
        raw=json.dumps(dict(tasks=self.rows(),batches=self.batches.snapshot(),batchesEnabled=self.batches.enabled,
            batchesSupported=self.batches.supported,batchError=batch_error,
            batchUndo=undo,
            legacyBatchCount=self.batches.legacy_count,
            models=self._models,model=main.cfg.engine_name,
            startupError=getattr(main,'_install_preparation_error',''),
            queueSyncError=bool(getattr(main,'_task_queue_store_failed',False)),
            queueSyncPending=bool(getattr(main,'_task_queue_sync_retry_pending',False)),
            skippedGroups=skipped_groups,
            recording=active_record,recordDeck=deck_state,recordBusy=recording_busy,recordStopRetry=stop_retry,expanded=[str(g.id) for g in main.task_groups if g.expanded],
            source={'microphone':'麦克风','system_audio':'系统声音','mixed':'混录'}[main._rec_source],
            recordFolder=main.cfg.recording_dir,recSeconds=main._rec_elapsed),ensure_ascii=False)
        if raw!=self._last or force:self._last=raw;self.bridge.snapshot.emit(raw)

    def selected(self, ids, *, editable=False, allow_readonly=False):
        if type(ids) is not list or len(ids)>5000 or any(type(i) is not int for i in ids):raise ValueError('任务选择无效')
        found=[t for t in self.main.tasks if self._ids.get(t.id) in ids]
        if len(found)!=len(set(ids)):raise ValueError('任务已变化，请重新选择')
        if not allow_readonly and any(getattr(t,'_core_view_only',False) for t in found):raise ValueError('此任务由其他入口管理')
        if editable and any(t.state not in EDITABLE for t in found):raise ValueError('任务已开始，设置保持不变')
        if editable and any(needs_result_save(t) for t in found):raise ValueError('请先保存已经生成的结果，再修改提取选项')
        return found

    def dispatch(self, action, args):
        main=self.main
        if action=='clear_tasks':
            if set(args)!={'scope'} or type(args['scope']) is not str or args['scope'] not in {'single','batch'}:
                raise ValueError('清空任务参数无效')
            scope=args['scope']
            label='批量处理任务' if scope=='batch' else '独立任务'
            from .. import dialogs
            if not dialogs.confirm(self.main,'清空'+label,
                    '将移出全部'+label+'，包括未显示的分页；另一类任务、原始音视频、文稿和已有结果保留。正在处理的任务将停止等待；已上传的请求仍可能完成并计费。是否清空？'):
                return False
            ids=[row['id'] for row in self.rows() if bool(row.get('group'))==(scope=='batch')]
            if ids:self.dispatch('delete',{'ids':ids})
            return self.batches.clear_visible(scope)
        batch_schemas={'batch_choice':{'batch_id','index','key','value'},
            'batch_choices':{'batch_id','index','outputs','prefer_subtitles'},
            'batch_model':{'batch_id','engine'},'batch_control':{'batch_id','action','indices','selected'},
            'batch_page':{'batch_id','offset'},'batch_select':{'batch_id','index','selected'},
            'batch_folder':{'batch_id','index'},'batch_result':{'batch_id','index','key'},'batch_refresh':set()}
        batch_schemas['batch_restore']={'token'}
        batch_schemas['batch_new_text']={'batch_id','index'}
        batch_schemas['batch_source']={'batch_id','index'}
        batch_schemas['batch_result_stats']={'batch_id','index'}
        batch_schemas['batch_locate']={'batch_id','index'}
        if action in batch_schemas:
            if set(args)!=batch_schemas[action] or not self.batches.enabled:
                raise ValueError('任务操作无效或任务服务尚未就绪')
            if action=='batch_restore':self.batches.restore(args['token'])
            elif action=='batch_new_text':return self.batches.new_text(args['batch_id'],args['index'])
            elif action=='batch_source':self.batches.source(args['batch_id'],args['index'])
            elif action=='batch_result_stats':return self.batches.result_stats(args['batch_id'],args['index'])
            elif action=='batch_locate':self.batches.locate(args['batch_id'],args['index'])
            elif action=='batch_refresh':self.batches.refresh(force=True)
            elif action=='batch_choices':return self.batches.configure_choices(args['batch_id'],args['index'],args['outputs'],args['prefer_subtitles'])
            elif action=='batch_choice':return self.batches.configure(args['batch_id'],args['index'],args['key'],args['value'])
            elif action=='batch_model':return self.batches.set_model(args['batch_id'],args['engine'])
            elif action=='batch_control':return self.batches.control(args['batch_id'],args['action'],args['indices'],args['selected'])
            elif action=='batch_page':self.batches.page(args['batch_id'],args['offset'])
            elif action=='batch_select':self.batches.select(args['batch_id'],args['index'],args['selected'])
            elif action=='batch_folder':self.batches.folder(args['batch_id'],args['index'])
            elif action=='batch_result':return self.batches.result(args['batch_id'],args['index'],args['key'])
            self.publish(force=True)
            return
        schemas={'cloud_batch':set(),'files':set(),'link':{'text'},'choice':{'ids','key','value'},'folder':{'kind','ids'},
            'record_control':{'op','bit'} if args.get('op')=='input' else {'op'},
            'sync':set(),
            'start':{'ids'},'cancel':{'ids'},'delete':{'ids'},'expanded':{'id','expanded'},
            'undo_delete':set(),'record_source':{'value'},'record':set(),'record_cancel':set(),'model':{'id'},
            'models':set(),'result':{'id','action'},'clear_skipped':{'id'}}
        if action not in schemas or set(args)!=schemas[action]:raise ValueError('界面操作无效')
        if action=='cloud_batch':
            self.open_cloud_batch()
        elif action=='sync': main._retry_task_queue_sync()
        elif action=='undo_delete': self._deleting.clear()
        elif action=='clear_skipped':
            group=next((g for g in main.task_groups if str(g.id)==args['id']),None)
            if group is None or any(m.task_id==t.id for m in group.members for t in main.tasks):raise ValueError('任务组已变化，请重新选择')
            main._delete_task_group(group.id)
        elif action=='files':main._pick_file()
        elif action=='link':
            from ...core.audio.extractor import extract_url
            if type(args['text']) is not str or len(args['text'])>16384 or not extract_url(args['text']):raise ValueError('请粘贴有效的作品链接')
            return main._grab_link(args['text'])
        elif action=='choice':
            key,value=args['key'],args['value']
            if key not in {'text','video','cover','subs'} or type(value) is not bool:raise ValueError('提取选项无效')
            for task in self.selected(args['ids'],editable=True):
                if task.kind!='link' or (task.execution_policy and task.execution_policy.origin!='single_link'):continue
                policy=task.execution_policy or self.initial_policy(task.source,task.kind)
                chosen=set(outputs(policy))
                if key!='subs':chosen.add(key) if value else chosen.discard(key)
                task.execution_policy=replace(policy,requested_outputs=tuple(k for k in ('text','video','cover') if k in chosen),
                    engine_name=None,prefer_subtitles=value if key=='subs' else policy.prefer_subtitles,
                    material_snapshot=MaterialPreferenceSnapshot('video' if 'video' in chosen else 'audio','video' in chosen,'cover' in chosen))
                if task.state in {TaskState.FAILED,TaskState.CANCELLED}:task.state=TaskState.PENDING
            main._persist_task_queue()
        elif action=='folder':
            if args['kind']=='record':main._pick_recording_dir()
            elif args['kind']=='task':
                selected=self.selected(args['ids'],editable=True)
                if not selected:return
                path=QFileDialog.getExistingDirectory(self,'选择视频与封面的保存位置',(selected[0].execution_policy.media_directory if selected[0].execution_policy else None) or main.cfg.media_dir)
                if path:
                    # Recheck after the nested native picker event loop.
                    for task in self.selected(args['ids'],editable=True):task.execution_policy=replace(task.execution_policy or self.initial_policy(task.source,task.kind),media_directory=path)
                    main._persist_task_queue()
            else:raise ValueError('保存位置类型无效')
        elif action=='start':
            if getattr(main,'_install_preparation_error',''):
                raise RuntimeError(main._install_preparation_error)
            for task in self.selected(args['ids']):
                if not outputs(task.execution_policy):continue
                if task.state in {TaskState.FAILED,TaskState.CANCELLED}:
                    if needs_result_save(task):
                        if task.execution_policy and task.execution_policy.requested_outputs is not None:
                            main._commit_extraction_result(task,task.transcript)
                        else:
                            main._retry_result_save(task.id)
                        continue
                    if task.execution_policy and task.execution_policy.requested_outputs is not None:
                        policy=task.execution_policy
                        # Older live tasks used this fixed title and policy before
                        # local_only existed. Tighten their retry without rewriting
                        # the admitted historical input or applying it to other files.
                        legacy_live=(task.kind=='file' and task.title=='直播录像转录'
                            and policy.origin=='single_link' and not policy.stable_key
                            and policy.requested_outputs==('text',)
                            and policy.media_destination=='none' and policy.prefer_subtitles is False
                            and policy.material_snapshot==MaterialPreferenceSnapshot('audio',False,False))
                        task.execution_policy=replace(policy,engine_name=None,
                            local_only=policy.local_only or legacy_live)
                    task.transcript=None
                    task._extraction_result_ref=None
                    task.state=TaskState.PENDING;task.error=None
                pending_start=(getattr(main,'_task_queue_store_failed',False)
                    and getattr(main,'current',None) is None
                    and task.id==getattr(main,'_core_starting_task_id',None))
                if task.state not in {TaskState.PENDING,TaskState.QUEUED} and not pending_start:continue
                main._paused_task_group_ids.discard(main._task_group_id_for_task(task.id))
                main._start_task(task.id)
        elif action in {'cancel','delete'}:
            selected=self.selected(args['ids'],allow_readonly=action=='delete')
            if any(getattr(t,'_core_view_only',False) and t.state not in {TaskState.DONE,TaskState.FAILED,TaskState.CANCELLED} for t in selected):
                raise ValueError('任务仍在其他入口处理中，结束后可以移除卡片')
            for task in selected:
                if action=='cancel':main._cancel_task(task.id)
                else:
                    self._deleting[task.id]=time.monotonic()+6
                    if task.is_active:main._cancel_task(task.id)
            if action=='delete': return {'undo':True}
        elif action=='expanded':
            task=self.selected([args['id']],allow_readonly=True)[0]
            for group in main.task_groups:
                if any(m.task_id==task.id for m in group.members):group.expanded=bool(args['expanded'])
            main._persist_task_queue()
        elif action=='record_control':
            deck = getattr(main, 'dual_recording', None)
            if deck is None or args.get('op') not in ('input','start','pause','resume','finish','discard','play'):
                raise ValueError('录音操作无效')
            deck.apply(args['op'], args.get('bit'))
        elif action=='record_source':
            values={'麦克风':'microphone','系统声音':'system_audio','混录':'mixed'}
            if (args['value'] not in values or getattr(main, '_recording_busy', '') or main._rec_elapsed_timer.isActive() or
                    getattr(main, '_recording_stop_retry', False) or getattr(main, '_mixed_pending_stop', False) or
                    bool(getattr(main, '_recorder_obj', None) and main._recorder_obj.is_recording())):
                raise ValueError('录音时不能更改来源')
            deck = getattr(main, 'dual_recording', None)
            if deck is not None:
                if deck.active: raise ValueError('请使用对应声源的录入开关')
                deck.mask = {'麦克风':1, '系统声音':2, '混录':3}[args['value']]
            main._on_rec_source_selected(values[args['value']])
        elif action in ('record','record_cancel'):
            deck = getattr(main, 'dual_recording', None)
            if deck is not None:
                deck.apply('discard' if action=='record_cancel' else 'finish' if deck.active else 'start')
            elif action=='record': main._toggle_record()
            else: main._cancel_recording()
        elif action=='model':
            item=next((m for m in self._models if m['id']==args['id']),None)
            if item is None:raise ValueError('模型不存在')
            if not item['cloud'] and not item['ready']:
                main._switch_page(1);return
            if item['cloud']:
                from .. import dialogs
                if not dialogs.confirm(main,'使用云端转录','音频会上传到所选服务商。是否使用此模型？'):return
            main.cfg.engine_name=args['id'];main.cfg.save()
        elif action=='models':main._switch_page(1)
        elif action=='result':
            task=self.selected([args['id']],allow_readonly=True)[0];kind=args['action']
            if kind == 'retry_missing':
                if getattr(task,'_core_view_only',False):raise ValueError('历史任务仅供查看，请重新加入任务')
                if task.state is not TaskState.DONE or not task.error: raise ValueError('此任务不需要重试')
                assets=(task.transcript.meta or {}).get('extraction_assets',{}) if task.transcript else {}
                missing=tuple(k for k in outputs(task.execution_policy) if not (task.library_id if k=='text' else assets.get(k)))
                if not missing: return
                policy=replace(task.execution_policy,requested_outputs=missing,engine_name=None,
                    material_snapshot=MaterialPreferenceSnapshot('video' if 'video' in missing else 'audio','video' in missing,'cover' in missing))
                main._add_task(task.source,task.kind,task.title,execution_policy=policy)
            elif kind in {'video','cover'}:
                path=(task.transcript.meta or {}).get('extraction_assets',{}).get(kind) if task.transcript else None
                if not path or not Path(path).is_file():raise FileNotFoundError('素材文件已移动或不存在')
                main._reveal(path)
            else:
                routes={'view':main._view_task,'copy':main._copy_task,'export':main._export_task,
                    'obsidian':main._obsidian_task,'feishu':main._feishu_task,'voice':main._voice_task}
                if kind not in routes or not has_document(task):raise ValueError('文稿暂时不可用')
                if main._ensure_task_transcript(task, routes[kind]):
                    routes[kind](task.id)
