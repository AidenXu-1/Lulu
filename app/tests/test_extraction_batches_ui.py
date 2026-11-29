"""Actual Qt page against an isolated Core service; no real App or network."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_extraction_workspace as gui_fixtures
from tests import test_cli_expansion as cli_fixtures
from src.core import library
from src.core.models import Transcript
from src.core.agent_workspace.service import WorkspaceService


class ExtractionBatchUITests(gui_fixtures.ExtractionWorkspaceFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root=self.root.resolve()
        self.main.cfg.media_dir=str(self.root)
        self.main.cfg.recording_dir=str(self.root)
        self.patches=[]
        for name,value in [('LIBRARY_DIR',self.root/'library'),('FOLDERS_FILE',self.root/'library'/'folders.json')]:
            p=patch.object(library,name,value);p.start();self.patches.append(p)
        p=patch('src.core.models_manager.app_data_dir',return_value=self.root/'appdata');p.start();self.patches.append(p)
        self.run_calls=[]
        def runner(item,batch,*args):
            chosen=item['requested_outputs'];self.run_calls.append((item['index'],chosen))
            assets={}
            for key in ('video','cover'):
                if key in chosen:
                    file=self.root/(str(item['index'])+'-'+key+'.bin');file.write_bytes(key.encode());assets[key]=str(file)
            return Transcript('完整的测试文稿' if 'text' in chosen else '',[],engine=batch['engine'],
                              meta={'extraction_assets':assets, 'stats':{'like':33389,'favorite':4007,'comment':0}})
        self.runtime=cli_fixtures.ExpansionTests.runtime(self,runner)
        self.core=WorkspaceService(runtime=self.runtime)
        self.main._workspace_batch_dispatcher=lambda op,**args:getattr(self.core,op)(**args)
        self.main._view_entry=lambda eid:self.main.calls.append(('view',eid))
        self.main._reveal=lambda path:self.main.calls.append(('reveal',path))
        self.notices=[]
        self.widget.bridge.notice.connect(self.notices.append)
        self.widget.batches.refresh(force=True)

    def tearDown(self):
        self.widget.batches.closing=True
        self.until(lambda:self.widget.batches.worker is None)
        for worker in list(self.runtime.expansion_batches().workers.values()):worker.join(5)
        for p in reversed(self.patches):p.stop()
        super().tearDown()

    def stage(self,count=12,group=True):
        self.js(f"filter='{'batch' if group else 'single'}'")
        self.widget.batches.stage([dict(source=f'https://example.com/{n}.mp4',title=f'作品{n}',
            outputs=['text'],prefer_subtitles=False) for n in range(count)],name='主页采集测试',group=group)
        self.until(lambda:len(self.widget.batches.views)==1 or self.notices)
        self.assertFalse(self.notices, self.notices)
        self.bid=next(iter(self.widget.batches.views))
        try:
            self.until(lambda:self.js('Boolean(document.querySelector("[data-native-batch]"))'),seconds=3)
        except AssertionError:
            diagnostic=self.js('JSON.stringify({batches:workspaceBatches.length,cards:document.querySelectorAll("[data-native-batch]").length,render:(()=>{try{return nativeBatchCard(workspaceBatches[0]).slice(0,100)}catch(e){return e.stack}})()})')
            self.fail(str(diagnostic))
        self.until(lambda:self.widget.batches.worker is None and not self.widget.batches.commands)

    def settle(self):
        self.until(lambda:self.widget.batches.worker is None and not self.widget.batches.commands)
        self.widget.batches.refresh(force=True)
        self.until(lambda:self.widget.batches.worker is None and not self.widget.batches.reads)

    def click(self, selector):
        self.js(f'document.querySelector({json.dumps(selector)}).click()')

    def test_pause_during_file_import_is_saved_before_import_finishes(self):
        from threading import Event
        from src.core.live_recording.media import fingerprint
        entered, release = Event(), Event()
        self.stage(2)
        path = self.root/'slow.wav'
        path.write_bytes(b'audio')
        def slow(source):
            entered.set()
            if not release.wait(8):
                raise TimeoutError('测试未释放文件')
            return fingerprint(source)
        with patch('src.core.live_recording.media.fingerprint',side_effect=slow):
            try:
                self.widget.add_files([str(path)])
                self.until(entered.is_set)
                paused = self.widget.batches.control(self.bid, 'pause', [0])
                self.until(paused.done, seconds=3)
                paused.result()
                self.assertEqual(self.runtime.expansion_batches().show(self.bid)['items'][0]['state'],'paused')
            finally:
                release.set()
            self.until(lambda:len(self.widget.batches.views)==2)
        self.settle()
        self.assertFalse(self.notices)

    def test_idle_ticks_skip_full_snapshots_and_recording_change_is_published(self):
        self.stage(2)
        self.widget.timer.stop()
        self.settle()
        self.widget.publish(force=True)
        adapter = self.widget.batches
        with patch.object(adapter,'snapshot',wraps=adapter.snapshot) as full:
            for _ in range(10):
                self.widget.publish(timer_tick=True)
            full.assert_not_called()
            self.main._rec_elapsed_timer.start(1000)
            self.widget.publish(timer_tick=True)
            full.assert_called_once()
            full.reset_mock()
            self.main._rec_elapsed += 1
            self.widget.publish(timer_tick=True)
            full.assert_not_called()
            self.assertEqual(self.widget.bridge.recordingLevels()[2], self.main._rec_elapsed)
            self.main._rec_elapsed_timer.stop()
            self.widget.publish(timer_tick=True)
            full.assert_called_once()

    def test_unreadable_record_keeps_healthy_cards_visible_and_clears_warning_after_restoration(self):
        self.stage(2)
        service = self.runtime.expansion_batches()
        path = service._path('extract-damaged')
        path.write_bytes(b'{')
        self.settle()
        self.assertIn('extract-damaged',self.widget.batches.history_error)
        self.assertIn(self.bid,self.widget.batches.views)
        self.assertTrue(self.js('Boolean(document.querySelector("[data-native-batch]"))'))
        path.unlink()
        self.settle()
        self.assertEqual(self.widget.batches.history_error,'')

    def test_homepage_button_stages_single_and_group_with_the_saved_work_identity(self):
        from types import MethodType
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from src.core.collect.models import CollectedItem
        from src.core.collect.repository import CollectionRepository
        from src.ui.collection_page import CollectionPage
        from src.ui.main_window import MainWindow
        items = [CollectedItem(str(12345+n), title=f'主页作品{n}', author_name='作者') for n in range(3)]
        image = CollectedItem('12348', title='图文应跳过', content_kind='image')
        repository = CollectionRepository()
        repository.upsert_collected(items + [image])
        self.main.extraction_workspace = self.widget
        self.main._switch_page = lambda index:self.main.calls.append(('page', index))
        self.main._toast = self.notices.append
        self.main._collect_transcribe_group = MethodType(MainWindow._collect_transcribe_group, self.main)
        callback = MethodType(MainWindow._collect_transcribe, self.main)
        with patch('src.ui.collection_page.is_logged_in', return_value=False):
            page = CollectionPage(self.main.cfg, on_transcribe=callback, records_repository=repository)
        try:
            for chosen in [items[:1], items[1:]+[image]]:
                page._items = chosen
                page._selected_keys = {i.stable_key for i in chosen}
                page.transcribe_btn.setEnabled(True)
                QTest.mouseClick(page.transcribe_btn, Qt.LeftButton)
                self.until(lambda:self.widget.batches.worker is None and not self.widget.batches.commands)
                self.assertFalse(self.notices, self.notices)
            views = list(self.widget.batches.views.values())
            self.assertEqual(sorted(v['total'] for v in views), [1, 2])
            self.assertEqual({row['source'] for v in views for row in v['items']}, {i.work_url for i in items})
            self.assertTrue(all(v['workspace']['group'] for v in views))
            self.assertEqual(len(next(v for v in views if v['total']==2)['workspace']['skipped']), 1)
            self.assertEqual(self.run_calls, [])
            self.assertIn(('page', 0), self.main.calls)
            self.until(lambda:self.js('document.querySelectorAll("[data-native-batch]").length')==2)
        finally:
            page.shutdown_workers()
            page.deleteLater()
            self.app.processEvents()

    def test_rejected_homepage_identity_clears_preview_and_valid_retry_is_usable(self):
        from src.core.collect.models import CollectedItem
        from src.core.collect.repository import CollectionRepository
        item = CollectedItem('12345', title='重新选择的作品')
        CollectionRepository().upsert_collected([item])
        self.widget.batches.stage([dict(source='https://www.douyin.com/video/99999',
            stable_key=item.stable_key)], group=True)
        self.until(lambda:bool(self.notices))
        self.settle()
        self.until(lambda:self.js('pendingIntakes.size')==0)
        self.until(lambda:not self.js('Boolean(document.querySelector("[data-native-batch]"))'))
        self.assertEqual(self.runtime.expansion_batches().list(), [])
        self.notices.clear()
        self.widget.batches.stage([dict(source=item.work_url, title=item.title,
            stable_key=item.stable_key)], group=True)
        self.until(lambda:len(self.widget.batches.views)==1)
        self.settle()
        self.until(lambda:self.js('Boolean(document.querySelector("[data-native-row] .nx-action"))'))
        self.click('[data-native-row="0"] .nx-action')
        self.until(lambda:len(self.run_calls)==1 and not self.runtime.expansion_batches().workers)
        self.settle()
        view=next(iter(self.widget.batches.views.values()))
        self.assertEqual(view['items'][0]['assets']['text']['state'], 'ready')
        self.assertIn('完整的测试文稿', library.load(view['items'][0]['document_id']).text)
        self.assertFalse(self.notices, self.notices)

    def test_each_work_can_choose_media_destination_before_extraction(self):
        self.main.cfg.media_dir = ''
        self.stage(2)
        self.click('[aria-label="提取视频：作品0"]');self.settle()
        button = '[aria-label="设置素材保存位置：作品0"]'
        self.assertTrue(self.js(f'Boolean(document.querySelector({json.dumps(button)}))'))
        with patch('src.ui.extraction.batches.QFileDialog.getExistingDirectory', return_value=str(self.root)):
            self.click(button);self.settle()
        items = self.widget.batches.views[self.bid]['items']
        self.assertEqual(items[0]['selection']['media_directory'], str(self.root))
        self.assertIsNone(items[1]['selection']['media_directory'])
        self.assertEqual(self.run_calls, [])

    def test_single_failure_explains_cause_and_cached_active_work_still_cancels(self):
        self.stage(1, group=False)
        service = self.runtime.expansion_batches()
        batch = service._read(self.bid)
        batch['items'][0].update(state='failed', error='原文件已变化，请重新添加', message='提取未完成')
        service._save(batch);self.settle()
        self.assertIn('原文件已变化', self.js('document.querySelector(".nx-single").textContent'))
        self.assertEqual(self.js("nativeAction({...workspaceBatches[0].items[0],state:'running',save_pending:true})[0]"), 'cancel')

    def test_five_visible_rows_total_unlimited_and_scroll_survives_refresh(self):
        self.stage()
        geometry=json.loads(self.js('JSON.stringify((()=>{const v=document.querySelector(".nx-member-viewport"),r=v.querySelector(".nx-row");return [v.clientHeight,r.offsetHeight,workspaceBatches[0].total,v.scrollHeight]})())'))
        self.assertEqual(geometry[0],5*geometry[1])
        self.assertEqual(geometry[2],12)
        self.assertGreater(geometry[3],geometry[0])
        self.js('document.querySelector(".nx-member-viewport").scrollTop=366')
        self.settle()
        self.assertEqual(self.js('document.querySelector(".nx-member-viewport").scrollTop'),366)
        self.assertEqual(self.js('getComputedStyle(document.querySelector("#model-picker")).display'),'none')

    def test_each_work_owns_options_and_supplement_preserves_text(self):
        self.stage(2)
        self.click('[aria-label="优先字幕：作品0"]')
        self.until(lambda:self.widget.batches.views[self.bid]['items'][0]['selection']['prefer_subtitles'])
        self.settle()
        view=self.widget.batches.views[self.bid]
        self.assertTrue(view['items'][0]['selection']['prefer_subtitles'])
        self.assertFalse(view['items'][1]['selection']['prefer_subtitles'])
        self.click('[data-native-row="0"] .nx-action')
        self.until(lambda:len(self.run_calls)==1);self.settle()
        self.until(lambda:not self.runtime.expansion_batches().workers)
        self.settle()
        first=self.widget.batches.views[self.bid]['items'][0]
        old=first['assets']['text']['document_id'];text=library.load_markdown(old)
        self.click('[aria-label="提取视频：作品0"]')
        self.until(lambda:'video' in self.widget.batches.views[self.bid]['items'][0]['selection']['outputs']);self.settle()
        self.click('[data-native-row="0"] .nx-action')
        self.until(lambda:len(self.run_calls)==2);self.settle()
        self.until(lambda:not self.runtime.expansion_batches().workers);self.settle()
        first=self.widget.batches.views[self.bid]['items'][0]
        self.assertEqual(self.run_calls,[(0,['text']),(0,['video'])])
        self.assertEqual(first['assets']['text']['document_id'],old)
        self.assertEqual(library.load_markdown(old),text)
        self.assertTrue(Path(first['assets']['video']['path']).is_file())
        self.assertEqual(self.widget.batches.views[self.bid]['items'][1]['selection']['outputs'],['text'])

    def test_virtual_pages_are_not_task_limits(self):
        self.stage(140)
        row_height=self.js('document.querySelector(".nx-row").offsetHeight')
        self.js(f'document.querySelector(".nx-member-viewport").scrollTop={row_height}*118')
        self.until(lambda:self.widget.batches.pages.get(self.bid)==75)
        self.until(lambda:self.js('workspaceBatches[0].offset')==75)
        self.assertEqual(self.js('workspaceBatches[0].total'),140)
        self.assertEqual(self.js('document.querySelector(".nx-member-viewport").scrollTop'),row_height*118)
        self.assertLessEqual(self.js('document.querySelectorAll(".nx-row").length'),50)
        self.assertEqual(self.js('document.querySelector(".nx-member-viewport").clientHeight'),row_height*5)

    def test_single_cards_select_their_own_model_without_a_page_default(self):
        for name in ('A','B'):
            self.widget.batches.stage([dict(source=f'https://example.com/{name}.mp4',title=name)],name=name)
        self.until(lambda:len(self.widget.batches.views)==2)
        self.until(lambda:self.js('document.querySelectorAll(".nx-single").length')==2)
        self.settle()
        bid=next(k for k,v in self.widget.batches.views.items() if v['workspace']['name']=='A')
        other=next(k for k in self.widget.batches.views if k!=bid)
        trigger=f'document.querySelector("[data-native-batch=\\"{bid}\\"] .nx-model")'
        original_width=self.js(f'{trigger}.offsetWidth')
        self.js(f'nativeModels({json.dumps(bid)})')
        self.until(lambda:self.js('Boolean(document.querySelector("#nx-model-popover"))'))
        self.assertTrue(self.js('document.querySelector("#modalback").hidden'))
        self.assertEqual(self.js('document.querySelector(".nx-model-note").textContent'),'逐条识别，按顺序排队；音频不上传')
        self.assertLessEqual(self.js('document.querySelector(".nx-model-note").scrollWidth'),self.js('document.querySelector(".nx-model-note").clientWidth'))
        self.assertEqual(self.js(f'{trigger}.offsetWidth'),original_width)
        local_pop=self.js('document.querySelector("#nx-model-popover").offsetHeight')
        self.js(f'nativeModels({json.dumps(bid)},"cloud")')
        self.assertEqual(self.js('document.querySelector(".nx-model-note").textContent'),'并行识别，无需本地排队；音频上传并计费')
        self.assertLessEqual(self.js('document.querySelector(".nx-model-note").scrollWidth'),self.js('document.querySelector(".nx-model-note").clientWidth'))
        self.assertEqual(self.js('document.querySelector("#nx-model-popover").offsetHeight'),local_pop)
        self.js(f'nativeModels({json.dumps(bid)},"local")')
        self.js('[...document.querySelectorAll(".nx-model-options button")].find(b=>b.getAttribute("onclick").includes("local_whisper_mlx_4bit")).click()')
        self.until(lambda:self.widget.batches.views[bid]['engine']=='local_whisper_mlx_4bit')
        self.assertFalse(self.js('Boolean(document.querySelector("#nx-model-popover"))'))
        self.assertEqual(self.js(f'{trigger}.offsetWidth'),original_width)
        self.js(f'nativeModels({json.dumps(bid)})')
        self.until(lambda:self.js('Boolean(document.querySelector("#nx-model-popover"))'))
        self.js('document.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true}))')
        self.assertFalse(self.js('Boolean(document.querySelector("#nx-model-popover"))'))
        self.assertEqual(self.widget.batches.views[other]['engine'],'local_sensevoice_q8')
        self.assertEqual(self.main.cfg.engine_name,'local_sensevoice_q8')
        for width in (1463,900,720,540):
            self.widget.resize(width,900);self.tick()
            geometry=json.loads(self.js('JSON.stringify((()=>{const c=document.querySelector(".nx-single"),s=c.querySelector(".nx-single-setting").getBoundingClientRect(),f=c.querySelector(".nx-single-footer").getBoundingClientRect(),b=c.querySelector(".nx-single-footer .primary").getBoundingClientRect(),r=c.getBoundingClientRect();return {cardBottom:r.bottom,settingBottom:s.bottom,footerTop:f.top,footerBottom:f.bottom,buttonBottom:b.bottom,scrollWidth:c.scrollWidth,clientWidth:c.clientWidth}})())'))
            self.assertLessEqual(geometry['settingBottom'],geometry['footerTop'])
            self.assertLessEqual(geometry['footerBottom'],geometry['cardBottom']-10)
            self.assertLessEqual(geometry['buttonBottom'],geometry['cardBottom']-10)
            self.assertLessEqual(geometry['scrollWidth'],geometry['clientWidth']+1)

    def test_completed_task_info_original_source_and_model_rerun(self):
        self.stage(1, group=False)
        original = self.bid
        item = self.widget.batches.views[original]['items'][0]
        self.main._open_source_url = lambda value:self.main.calls.append(('url', value))
        self.click('.nx-source-action')
        self.until(lambda:('url', item['source']) in self.main.calls)
        self.click('.nx-single-footer .primary')
        self.until(lambda:len(self.run_calls)==1)
        self.until(lambda:not self.runtime.expansion_batches().workers)
        self.settle()
        saved = self.widget.batches.views[original]['items'][0]['assets']['text']['document_id']
        self.assertEqual(self.js('document.querySelector(".nx-single-footer .primary").textContent'), '重新提取')
        self.click('.nx-single-footer .nx-info')
        self.until(lambda:self.js('Boolean(document.querySelector(".result-document-tools"))'))
        self.assertEqual(self.js('document.querySelector("#modal-title").textContent'), item['title'])
        self.assertFalse(self.js('Boolean(document.querySelector(".nx-info-details"))'))
        self.assertEqual(self.js('Array.from(document.querySelectorAll("[data-result-count]"), el=>el.textContent).join("|")'),
                         '33,389|4,007|0|-')
        self.assertEqual(self.js('document.querySelectorAll(".result-file:disabled").length'), 2)
        from unittest.mock import Mock
        from PySide6.QtGui import QGuiApplication
        library_page = Mock()
        self.main._ensure_page_loaded = lambda index:library_page
        with patch.object(QGuiApplication, 'clipboard') as clipboard:
            self.click('.result-document-tools button')
            self.until(lambda:clipboard.return_value.setText.called)
            self.assertIn('完整的测试文稿',clipboard.return_value.setText.call_args.args[0])
        for action in ('export','obsidian','feishu'):
            self.click(f'#modal-content button[onclick*="{action}"]')
            self.until(lambda:library_page.native.call_args is not None and library_page.native.call_args.args == (action,{'document_id':saved}))
        self.assertFalse(self.js('Boolean(document.querySelector(".result-redo"))'))
        self.assertEqual(self.js('getComputedStyle(document.querySelector(".result-metrics dd")).textAlign'), 'center')
        self.js('closeModal()')
        self.click('.nx-model')
        self.js('[...document.querySelectorAll(".nx-model-options button")].find(b=>b.getAttribute("onclick").includes("local_whisper_mlx_4bit")).click()')
        self.until(lambda:self.widget.batches.views[original]['engine']=='local_whisper_mlx_4bit')
        self.settle()
        self.assertEqual(list(self.widget.batches.views), [original])
        self.assertEqual(len(self.run_calls), 1)
        self.click('.nx-output.ready')
        self.until(lambda:('view',saved) in self.main.calls)
        library.save_markdown(saved, '我手工改过的上一稿')
        self.click('.nx-single-footer .primary')
        self.until(lambda:len(self.run_calls)==2)
        self.until(lambda:not self.runtime.expansion_batches().workers)
        self.settle()
        self.assertEqual(list(self.widget.batches.views), [original])
        self.assertEqual(self.widget.batches.views[original]['items'][0]['document_id'], saved)
        self.assertEqual(library.load(saved).engine, 'local_whisper_mlx_4bit')
        self.assertTrue(any(library.read_version(saved, v['name'])=='我手工改过的上一稿' for v in library.list_versions(saved)))

    def test_media_only_result_reads_saved_interactions_from_old_task(self):
        self.stage(1,group=False)
        self.click('[aria-label="提取视频：作品0"]')
        self.until(lambda:'video' in self.widget.batches.views[self.bid]['items'][0]['selection']['outputs'])
        self.click('[aria-label="提取文案：作品0"]')
        self.until(lambda:self.widget.batches.views[self.bid]['items'][0]['selection']['outputs']==['video'])
        self.click('.nx-single-footer .primary')
        self.until(lambda:len(self.run_calls)==1)
        self.until(lambda:not self.runtime.expansion_batches().workers)
        self.settle()
        service=self.runtime.expansion_batches()
        batch=service._read(self.bid)
        item=batch['items'][0]
        self.assertEqual(item.pop('interaction_stats')['comment'],0)
        service._save(batch)
        self.settle()
        self.click('.nx-single-footer .nx-info')
        self.until(lambda:self.js('document.querySelector("[data-result-count=like]")?.textContent')=='33,389')
        self.assertEqual(self.js('document.querySelectorAll(".result-file:enabled").length'),1)
        self.assertEqual(self.js('document.querySelectorAll(".result-document button:disabled,.result-destinations button:disabled").length'),6)
        self.click('.result-document-head .primary')
        self.assertFalse(any(call[0]=='view' for call in self.main.calls))
        self.assertEqual(len(self.run_calls),1)

    def test_missing_files_keep_single_card_size_and_put_reason_in_info(self):
        self.stage(1, group=False)
        for label, key in [('视频', 'video'), ('封面', 'cover')]:
            self.click(f'[aria-label="提取{label}：作品0"]')
            self.until(lambda: key in self.widget.batches.views[self.bid]['items'][0]['selection']['outputs'])
        self.click('.nx-single-footer .primary')
        self.until(lambda: bool(self.run_calls) and not self.runtime.expansion_batches().workers)
        self.settle()
        def geometry(width):
            self.widget.resize(width, 850)
            self.until(lambda: self.js('innerWidth') == width)
            self.until(lambda: self.js("document.querySelector('.nx-single').getAnimations().every(a=>a.playState!=='running')"))
            return json.loads(self.js("""JSON.stringify((()=>{
                const card=document.querySelector('.nx-single'), r=card.getBoundingClientRect();
                return [r.width,r.height,...['.nx-single-setting','.nx-model','.nx-info','.nx-single-actions .primary'].map(
                    s=>card.querySelector(s).getBoundingClientRect().top-r.top)];
            })())"""))
        widths = (1440, 390)
        before = [geometry(width) for width in widths]
        item = self.widget.batches.views[self.bid]['items'][0]
        for key in ('video','cover'):
            Path(item['assets'][key]['path']).rename(self.root / f'moved-{key}')
        self.settle()
        self.until(lambda: self.js('document.querySelector(".nx-status-pill").textContent') == '部分未完成')
        self.assertEqual([geometry(width) for width in widths], before)
        self.assertNotIn('已移出或删除', self.js('document.querySelector(".nx-single").innerText'))
        self.click('.nx-info')
        self.until(lambda: '已移出或删除' in (self.js('document.querySelector(".result-warning")?.innerText') or ''))
        self.assertEqual(self.js('document.querySelectorAll(".result-file:disabled").length'), 2)
        self.assertEqual(self.js('document.querySelector(".result-document-head .primary").disabled'), False)

    def test_local_source_reveals_original_and_missing_file_is_reported(self):
        source = self.root/'原录音.m4a'
        source.write_bytes(b'local audio fixture')
        self.widget.add_files([str(source)])
        self.until(lambda:len(self.widget.batches.views)==1)
        self.settle()
        self.click('.nx-source-action')
        self.until(lambda:('reveal',str(source)) in self.main.calls)
        bid = next(iter(self.widget.batches.views))
        source.unlink()
        with self.assertRaisesRegex(FileNotFoundError, '已移动'):
            self.widget.batches.source(bid, 0)

    def test_asset_folder_handles_shared_and_distinct_directories(self):
        self.stage(1,group=False)
        self.assertFalse(self.js('Boolean(document.querySelector(".nx-asset-folder"))'))
        self.assertTrue(self.js('Boolean(document.querySelector(".nx-source-action"))'))
        choice_text=self.js('document.querySelector(".nx-single-outputs").textContent')
        self.assertNotIn('将提取',choice_text);self.assertNotIn('可选',choice_text)
        for key,label in (('video','视频'),('cover','封面')):
            self.click(f'[aria-label="提取{label}：作品0"]')
            self.until(lambda key=key:key in self.widget.batches.views[self.bid]['items'][0]['selection']['outputs'])
        self.settle()
        self.click('.nx-single-footer .primary')
        self.until(lambda:len(self.run_calls)==1);self.settle()
        self.until(lambda:not self.runtime.expansion_batches().workers);self.settle()
        item=self.widget.batches.views[self.bid]['items'][0]
        self.assertEqual(item['assets']['video']['state'],'ready')
        self.assertEqual(item['assets']['cover']['state'],'ready')
        self.assertNotIn('已提取',self.js('document.querySelector(".nx-single-outputs").textContent'))
        self.click('.nx-asset-folder')
        self.until(lambda:('reveal',item['assets']['video']['path']) in self.main.calls)
        self.assertFalse(self.js('Boolean(document.querySelector("#nx-action-popover"))'))

        other=self.root/'other';other.mkdir()
        other_cover=Path(item['assets']['cover']['path']).rename(other/'cover.bin')
        service=self.runtime.expansion_batches();batch=service._read(self.bid)
        batch['items'][0]['assets']['cover']['path']=str(other_cover);service._save(batch,batch['items'][0])
        self.settle()
        self.click('.nx-asset-folder')
        self.until(lambda:self.js('Boolean(document.querySelector("#nx-action-popover"))'))
        self.assertTrue(self.js('document.querySelector("#modalback").hidden'))
        text=self.js('document.querySelector("#nx-action-popover").textContent')
        self.assertIn('视频所在位置',text);self.assertIn('封面所在位置',text);self.assertNotIn('移出本批',text)
        self.js('[...document.querySelectorAll(".nx-action-item")].find(b=>b.textContent.includes("封面所在位置")).click()')
        self.until(lambda:('reveal',str(other_cover)) in self.main.calls)
        self.click('.nx-asset-folder')
        self.until(lambda:self.js('Boolean(document.querySelector("#nx-action-popover"))'))
        self.js('document.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true}))')
        self.assertFalse(self.js('Boolean(document.querySelector("#nx-action-popover"))'))

        # Replace the file between the last Core reply and a Finder click.
        self.widget.timer.stop()
        other_cover.write_bytes(b'unrelated file')
        with self.assertRaisesRegex(ValueError,'核对'):
            self.widget.batches.result(self.bid,0,'cover')
        self.assertEqual(self.main.calls.count(('reveal',str(other_cover))),1)

    def test_batch_expand_collapse_animates_and_preserves_focus_rules(self):
        self.stage(2)
        self.assertIn('max-height',self.js('getComputedStyle(document.querySelector(".nx-batch-body")).transitionProperty'))
        self.assertIn('cubic-bezier(0.22, 1, 0.36, 1)',self.js('getComputedStyle(document.querySelector(".nx-batch-body")).transitionTimingFunction'))
        self.assertEqual(self.js('document.querySelector(".nx-collapse span").textContent'),'收起')
        self.click('.nx-collapse')
        self.assertIn('cubic-bezier(0.4, 0, 0.2, 1)',self.js('getComputedStyle(document.querySelector(".nx-batch-body")).transitionTimingFunction'))
        self.assertEqual(self.js('document.querySelector(".nx-collapse span").textContent'),'展开')
        self.assertTrue(self.js('document.querySelector(".nx-batch-body").classList.contains("is-collapsed")'))
        self.assertTrue(self.js('document.querySelector(".nx-batch-body").inert'))
        self.until(lambda:self.js('document.querySelector(".nx-batch-body").getBoundingClientRect().height')==0,seconds=2)
        self.assertEqual(self.js('document.querySelector(".nx-collapse").getAttribute("aria-expanded")'),'false')
        self.click('.nx-collapse')
        self.assertFalse(self.js('document.querySelector(".nx-batch-body").classList.contains("is-collapsed")'))
        self.assertFalse(self.js('document.querySelector(".nx-batch-body").inert'))
        self.until(lambda:self.js('document.querySelector(".nx-batch-body").getBoundingClientRect().height')>=self.js('document.querySelector(".nx-row").offsetHeight*2'),seconds=2)
        self.assertEqual(self.js('document.querySelector(".nx-collapse").getAttribute("aria-expanded")'),'true')

    def test_task_type_tabs_slide_without_replacing_tablist(self):
        self.js("filter='batch'")
        self.stage(2)
        self.widget.batches.stage([dict(source='https://example.com/single.mp4',title='独立作品')])
        self.until(lambda:len(self.widget.batches.views)==2);self.settle()
        self.until(lambda:self.js('document.querySelectorAll(".task-enter").length')==0)
        self.js('window.taskTypeTabs=document.querySelector(".boardbar .filters")')
        self.assertIn('cubic-bezier(0.22, 1, 0.36, 1)',self.js('getComputedStyle(document.querySelector(".boardbar .filters"),"::before").transitionTimingFunction'))
        self.click('[data-filter-value="single"]')
        self.assertEqual(self.js('document.querySelectorAll(".nx-single:not(.task-exit)").length'),1)
        self.assertEqual(self.js('document.querySelectorAll(".nx-batch:not(.task-exit)").length'),0)
        self.assertEqual(self.js('document.querySelectorAll(".task-enter").length'),0)
        self.assertTrue(self.js('taskTypeTabs===document.querySelector(".boardbar .filters")'))
        self.click('[data-filter-value="batch"]')
        self.assertEqual(self.js('document.querySelectorAll(".nx-single:not(.task-exit)").length'),0)
        self.assertEqual(self.js('document.querySelectorAll(".nx-batch:not(.task-exit)").length'),1)
        self.assertEqual(self.js('document.querySelectorAll(".task-enter").length'),0)
        self.assertTrue(self.js('taskTypeTabs===document.querySelector(".boardbar .filters")'))

    def test_rapid_dismiss_commands_are_queued_not_rejected(self):
        self.stage(3)
        self.widget.batches.control(self.bid,'dismiss',[0])
        self.widget.batches.control(self.bid,'dismiss',[1])
        self.until(lambda:self.widget.batches.views[self.bid]['visible_total']==1)
        self.assertFalse(self.notices)
        self.assertEqual(self.widget.batches.views[self.bid]['items'][0]['index'],2)

    def test_pointer_refresh_does_not_remove_the_click_target(self):
        self.stage(1,group=False)
        self.js('document.querySelector(".nx-remove").dispatchEvent(new PointerEvent("pointerdown",{bubbles:true}))')
        self.js('renderBoard()')
        self.assertTrue(self.js('boardRenderPending'))
        self.assertTrue(self.js('document.querySelector(".nx-remove").isConnected'))
        self.js('document.querySelector(".nx-remove").dispatchEvent(new PointerEvent("pointerup",{bubbles:true}))')
        self.until(lambda:not self.js('boardRenderPending'))
        self.click('.nx-remove')
        self.until(lambda:self.widget.batches.views[self.bid]['visible_total']==0)

    def test_native_cards_have_quiet_enter_and_exit_motion(self):
        self.stage(1,group=False)
        self.assertTrue(self.js('document.querySelector(".nx-single").classList.contains("task-enter")'))
        self.assertEqual(self.js('getComputedStyle(document.querySelector(".nx-single")).animationDuration'),'0.36s')
        self.click('.nx-remove')
        self.until(lambda:self.js('document.querySelector(".nx-single").classList.contains("task-exit")'))
        self.until(lambda:self.js('document.querySelector(".nx-single")===null'))
        self.until(lambda:self.js('document.querySelector("#board").hidden'))

    def test_progress_updates_preserve_native_row_dom(self):
        self.stage(1)
        self.widget.timer.stop()
        self.js('workspaceBatches[0].items[0].state="running";workspaceBatches[0].items[0].progress=.1;workspaceBatches[0].items[0].message="准备音频";workspaceBatches[0].counts.running=1;renderBoard()')
        self.until(lambda:self.js('document.querySelector(".nx-row-message").textContent')=='准备音频')
        self.js('window.stableRow=document.querySelector(".nx-row");window.stableOutputs=document.querySelector(".nx-outputs")')
        self.js('workspaceBatches[0].items[0].progress=.2;workspaceBatches[0].items[0].message="正在识别";renderBoard()')
        self.until(lambda:self.js('document.querySelector(".nx-row-message").textContent')=='正在识别')
        self.assertTrue(self.js('window.stableRow===document.querySelector(".nx-row")'))
        self.assertTrue(self.js('window.stableOutputs===document.querySelector(".nx-outputs")'))

    def test_exit_animation_is_continuous_across_additional_renders(self):
        self.stage(1,group=False)
        self.until(lambda:self.js('document.querySelectorAll(".task-enter").length')==0)
        self.js('window.exitNode=document.querySelector(".nx-single");window.exitWidth=exitNode.offsetWidth;window.exitHeight=exitNode.offsetHeight;workspaceBatches=[];renderBoard()')
        self.assertEqual(self.js('getComputedStyle(window.exitNode).position'),'absolute')
        self.assertEqual(self.js('window.exitNode._exitAnimation.effect.getTiming().duration'),160)
        self.assertFalse(self.js('Object.hasOwn(window.exitNode._exitAnimation.effect.getKeyframes()[0],"height")'))
        self.js('window.exitNode._exitAnimation.pause();window.exitNode._exitAnimation.currentTime=80;renderBoard();renderBoard()')
        self.assertEqual(self.js('window.exitNode.offsetWidth'),self.js('window.exitWidth'))
        self.assertEqual(self.js('window.exitNode.offsetHeight'),self.js('window.exitHeight'))
        self.assertTrue(self.js('window.exitNode.isConnected'))
        self.js('window.exitNode._exitAnimation.play()')
        self.until(lambda:not self.js('window.exitNode.isConnected'))

    def test_pending_control_is_immediate_and_cannot_double_submit(self):
        self.stage(1,group=False)
        self.widget.timer.stop()
        self.js('window.originalCall=call;window.controlCalls=0;call=()=>{window.controlCalls++;return new Promise(resolve=>{window.pendingResolve=resolve})};nativeControl(workspaceBatches[0].batch_id,"start",0);nativeControl(workspaceBatches[0].batch_id,"start",0)')
        self.assertTrue(self.js('document.querySelector(".nx-single-footer .primary").disabled'))
        self.assertEqual(self.js('document.querySelector(".nx-single-footer .primary").textContent'),'处理中…')
        self.assertEqual(self.js('nativePending.size'),1)
        self.assertEqual(self.js('window.controlCalls'),1)
        self.js('window.pendingResolve()')
        self.until(lambda:self.js('nativePending.size')==0)
        self.assertFalse(self.js('document.querySelector(".nx-single-footer .primary").disabled'))
        self.js('call=window.originalCall')

    def test_exit_is_cleaned_up_when_reduced_motion_changes(self):
        self.stage(1,group=False)
        self.click('.nx-remove')
        self.until(lambda:self.js('document.querySelector(".nx-single").classList.contains("task-exit")'))
        self.js("Object.defineProperty(motionPreference,'matches',{value:true,configurable:true});motionPreference.dispatchEvent(new Event('change'))")
        self.assertTrue(self.js('document.querySelector(".nx-single")===null'))
        self.assertTrue(self.js('document.querySelector("#board").hidden'))

    def test_group_remove_and_undo_restore_all_rows_without_running(self):
        self.stage(63)
        with patch('src.ui.dialogs.confirm',return_value=True):
            self.widget.batches.control(self.bid,'dismiss')
        self.until(lambda:self.widget.batches.undo_notice() is not None)
        self.assertEqual(self.widget.batches.undo_notice()['count'],63)
        self.until(lambda:self.js('document.querySelectorAll(".nx-batch").length')==0)
        token=self.widget.batches.undo_notice()['token']
        self.widget.batches.restore(token)
        self.until(lambda:self.widget.batches.views[self.bid]['visible_total']==63)
        self.settle()
        self.assertFalse(self.run_calls)
        self.assertEqual(self.js('workspaceBatches[0].total'),63)

    def test_narrow_layout_has_five_rows_and_visible_controls(self):
        self.stage(6)
        for width in (900,720,540):
            self.widget.resize(width,900)
            self.until(lambda:self.js('innerWidth')==self.widget.view.width())
            # Read one rendered frame. Separate JS calls could compare the old
            # scroll width with the next resize's client width under CPU load.
            geometry=json.loads(self.js('JSON.stringify((()=>{const b=document.querySelector(".nx-batch"),v=document.querySelector(".nx-member-viewport"),r=v.querySelector(".nx-row"),o=r.querySelector(".nx-outputs").getBoundingClientRect(),a=r.querySelector(".nx-action").getBoundingClientRect();return [v.clientHeight,r.offsetHeight,v.scrollWidth,v.clientWidth,o.right,a.right,r.getBoundingClientRect().right,b.scrollWidth,b.clientWidth]})())'))
            self.assertEqual(geometry[0],geometry[1]*5)
            self.assertLessEqual(geometry[2],geometry[3]+1)
            self.assertLessEqual(geometry[4],geometry[6]+1)
            self.assertLessEqual(geometry[5],geometry[6]+1)
            self.assertLessEqual(geometry[7],geometry[8]+1)

    def test_large_gui_submission_uses_a_manifest_without_count_truncation(self):
        self.stage(2601)
        self.assertEqual(self.widget.batches.views[self.bid]['total'],2601)
        self.assertEqual(self.js('workspaceBatches[0].total'),2601)
        self.assertFalse(self.run_calls)

    def test_old_cloud_history_remains_reachable_without_becoming_a_new_task(self):
        self.runtime.expansion_batches().prepare('old-history',[dict(source='https://example.com/old.mp4')],'dashscope')
        self.widget.batches.refresh(force=True)
        self.until(lambda:self.widget.batches.legacy_count==1)
        self.stage(2)
        self.assertEqual(len(self.widget.batches.views),1)
        self.assertFalse(self.js('document.querySelector(".boardbar").textContent.includes("旧版批次记录")'))
        self.assertTrue(any(b['batch_id']!=self.bid for b in self.runtime.expansion_batches().list()))
        self.assertFalse(self.run_calls)

    def test_workspace_activation_requires_product_identity_and_ready_core(self):
        from types import SimpleNamespace
        import sys
        dispatcher=self.main._workspace_batch_dispatcher
        del self.main._workspace_batch_dispatcher
        self.main._task_queue_store=SimpleNamespace(async_write=True)
        try:
            self.assertFalse(self.widget.batches.enabled)
            with patch.object(sys,'frozen',True,create=True),patch.object(sys,'executable','/fixture/Lulu.app/Contents/MacOS/Lulu'):
                self.main._install_preparation_pending=True
                self.assertFalse(self.widget.batches.enabled)
                self.main._install_preparation_pending=False
                self.assertTrue(self.widget.batches.enabled)
        finally:
            self.main._workspace_batch_dispatcher=dispatcher

    def test_remove_selected_row_updates_selection_and_remaining_work_can_start(self):
        self.stage(3)
        self.widget.batches.select(self.bid,0,True);self.widget.batches.select(self.bid,1,True)
        self.widget.batches.control(self.bid,'dismiss',[0]);self.settle()
        self.assertEqual(self.widget.batches.snapshot()[0]['selectedCount'],1)
        self.assertEqual(self.widget.batches.snapshot()[0]['selection'],[1])
        self.widget.batches.control(self.bid,'start',selected=True)
        self.until(lambda:bool(self.run_calls));self.settle()
        self.assertEqual(self.run_calls,[(1,['text'])])
        self.assertEqual(self.widget.batches.snapshot()[0]['selectedCount'],0)
        self.assertFalse(self.notices)

    def test_long_batch_title_does_not_increase_card_height(self):
        self.stage(6)
        original=self.js('document.querySelector(".nx-batch").offsetHeight')
        self.widget.batches.views[self.bid]['workspace']['name']='很长的任务名称'*70
        self.widget.publish(force=True)
        self.until(lambda:self.js('document.querySelector(".nx-title h3").textContent.length')>400)
        self.assertEqual(self.js('document.querySelector(".nx-batch").offsetHeight'),original)

    def test_manually_paused_work_does_not_block_starting_other_drafts(self):
        self.stage(2)
        self.widget.batches.control(self.bid,'pause',[1]);self.settle()
        self.assertIn('提取待处理',self.js('document.querySelector(".nx-footer .primary").textContent'))
        self.click('.nx-footer .primary')
        self.until(lambda:bool(self.run_calls));self.settle()
        self.until(lambda:not self.runtime.expansion_batches().workers);self.settle()
        self.assertEqual(self.run_calls,[(0,['text'])])
        self.assertEqual(self.widget.batches.views[self.bid]['items'][1]['state'],'paused')
        self.assertTrue(self.js('document.querySelector(".nx-footer .primary").disabled'))
        self.assertIn('逐条继续',self.js('document.querySelector(".nx-footer .primary").textContent'))
        self.click('[data-native-row="1"] .nx-action')
        self.until(lambda:len(self.run_calls)==2);self.settle()
        self.assertEqual(self.run_calls,[(0,['text']),(1,['text'])])

    def test_batch_pause_keeps_a_working_batch_resume_button(self):
        self.stage(3)
        self.widget.batches.control(self.bid,'pause');self.settle()
        self.assertEqual(self.widget.batches.views[self.bid]['auto_paused_count'],3)
        self.assertIn('继续本批',self.js('document.querySelector(".nx-footer .primary").textContent'))
        self.click('.nx-footer .primary')
        self.until(lambda:len(self.run_calls)==3);self.settle()
        self.assertEqual([index for index,_ in self.run_calls],[0,1,2])


if __name__=='__main__':unittest.main()
