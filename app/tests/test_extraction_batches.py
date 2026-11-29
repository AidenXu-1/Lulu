"""Shared GUI/CLI extraction state; temporary library and fake media/model only."""
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

from src.core import library
from src.core.models import Transcript
from src.core.agent_workspace.batches import BatchService
from tests import test_agent_workspace as workspace_fixtures
from tests import test_cli_expansion as cli_fixtures
from tests.test_live_recording import until


class ExtractionBatchTests(unittest.TestCase):
    def test_received_cloud_text_without_checkpoint_requires_explicit_resend(self):
        calls = []
        def runner(item, batch, *args):
            calls.append(item['index'])
            return Transcript('核对后重新识别', [], engine=batch['engine'])
        service = BatchService(None, runner=runner)
        plan = self.stage(service, engine='dashscope')
        batch = service._read(plan['batch_id'])
        item = batch['items'][0]
        item.update(state='running', attempt_id='first', attempt_selection=item['selection'],
                    cloud_attempt={'state':'received'})
        item['assets']['text']['state'] = 'pending_save'
        service._save(batch, item)
        recovered = BatchService(None, runner=runner)
        status = recovered.show(plan['batch_id'])['items'][0]
        self.assertEqual((status['state'],status['assets']['text']['state']), ('recovery_required','unknown'))
        consent = dict(network_consent=True, cloud_upload_consent=True)
        for action in ('start', 'retry', 'check'):
            self.control(recovered, plan, action, [0], **consent)
            until(lambda: not recovered.workers)
        with self.assertRaises(ValueError):
            self.control(recovered, plan, 'retry_unknown', [0], **consent)
        self.assertEqual(calls, [])
        self.control(recovered, plan, 'retry_unknown', [0], retry_unknown_confirmed=True, **consent)
        until(lambda: not recovered.workers)
        self.assertEqual(calls, [0])

    def test_damaged_record_does_not_block_unrelated_tasks_or_override_cloud_budget(self):
        from types import SimpleNamespace
        from src.core.engines.cloud_limits import RateGate, policy_for
        from src.core.agent_workspace.extraction_batches import UsageHistoryUnavailable
        service = BatchService(None, runner=lambda item,batch,*args: Transcript('好', [], engine=batch['engine']))
        broken = self.stage(service)
        path = service._path(broken['batch_id'])
        path.write_bytes(b'{')
        plan = service.stage_extraction('healthy', [dict(source='https://example.com/new.mp4')])
        self.control(service, plan, 'start', [0], network_consent=True)
        until(lambda: not service.workers)
        rows = {r['batch_id']:r for r in service.poll()['batches']}
        self.assertTrue(rows[broken['batch_id']]['unavailable'])
        self.assertEqual(rows[plan['batch_id']]['counts']['succeeded'], 1)
        gate = RateGate()
        engine = SimpleNamespace(gate=gate, model='fixture')
        service._seed_extraction_usage(engine, 'dashscope')
        gate.attach(policy_for('dashscope', overrides={'requests_per_day':10}))
        with self.assertRaises(UsageHistoryUnavailable):
            service._seed_extraction_usage(engine, 'dashscope')
        self.assertEqual(path.read_bytes(), b'{')

    def test_retranscription_checks_the_original_bytes_during_admission(self):
        source = self.root/'recording.wav'
        source.write_bytes(b'old take')
        service = BatchService(None)
        original = service.stage_extraction('originalaudio', [dict(source=str(source))])
        source_hash = original['items'][0]['local_source']['sha256']
        row = dict(source=str(source), new_text=True, expected_source_sha256=source_hash)
        fresh = service.stage_extraction('newaudio', [row], engine='local_whisper_mlx')
        self.assertEqual(fresh['items'][0]['state'], 'draft')
        source.write_bytes(b'new take')
        with self.assertRaisesRegex(ValueError, '原文件已被替换'):
            service.stage_extraction('replacedtake', [row])
        self.assertFalse(service._path('extract-replacedtake').exists())

    def test_replaced_local_file_can_be_added_while_old_snapshot_is_pending(self):
        path = self.root/'interview.wav'
        path.write_bytes(b'first')
        calls = []
        def runner(item,batch,*args):
            calls.append(path.read_bytes())
            return Transcript('新录音', [], engine=batch['engine'])
        service = BatchService(None, runner=runner)
        stage = lambda key: service.stage_extraction(key,[dict(source=str(path))])
        original = stage('original')
        self.assertEqual(stage('unchanged')['items'][0]['state'], 'duplicate')
        path.write_bytes(b'later')
        replacement = stage('replacement')
        self.assertEqual(replacement['items'][0]['state'], 'draft')
        for plan in (original, replacement):
            self.control(service,plan,'start',[0])
            until(lambda: not service.workers)
        self.assertEqual(calls, [b'later'])
        self.assertEqual(service.show(original['batch_id'])['items'][0]['state'], 'failed')

    def test_remounted_original_asset_recovers_without_accepting_a_replacement(self):
        directory = self.root/'media'
        directory.mkdir()
        video = directory/'saved.mp4'
        def runner(item,batch,*args):
            video.write_bytes(b'movie')
            return Transcript('', [], meta={'extraction_assets':{'video':str(video)}})
        service = BatchService(None, runner=runner)
        plan = service.stage_extraction('remount',[dict(source='https://example.com/a.mp4',
            outputs=['video'], media_directory=str(directory))])
        self.control(service,plan,'start',[0],network_consent=True)
        until(lambda: not service.workers)
        detached = directory.rename(self.root/'detached')
        state = lambda: service.show(plan['batch_id'])['items'][0]['state']
        self.assertEqual(state(), 'failed')
        directory.mkdir()
        video.write_bytes(b'other')
        self.assertEqual(state(), 'failed')
        directory.rename(self.root/'replacement')
        detached.rename(directory)
        self.assertEqual(state(), 'succeeded')

    def test_disabled_link_download_blocks_links_and_allows_local_files(self):
        from src.config import AppConfig
        calls = []
        def runner(item,batch,*args):
            calls.append(item['source'])
            return Transcript('本地录音', [], engine=batch['engine'])
        with patch('src.config._CONFIG_PATH',self.root/'preferences'/'config.json'):
            self.assertTrue(AppConfig(enable_link_download=False).save())
            service = BatchService(None, runner=runner)
            link = self.stage(service)
            with self.assertRaisesRegex(ValueError,'链接'):
                self.control(service,link,'start',[0],network_consent=True)
            file = self.root/'local.wav'
            file.write_bytes(b'test')
            local = service.stage_extraction('local',[dict(source=str(file))])
            self.control(service,local,'start',[0])
            until(lambda: not service.workers)
            self.assertEqual(calls, [str(file)])

    def test_metadata_only_change_preserves_video_but_changed_bytes_do_not(self):
        import os
        video = self.root/'video.mp4'
        video.write_bytes(b'original')
        service = BatchService(None,runner=lambda *args:Transcript('', [], meta={
            'extraction_assets':{'video':str(video)}}))
        plan = service.stage_extraction('timestamp',[dict(source='https://example.com/a.mp4',
            outputs=['video'],media_directory=str(self.root))])
        self.control(service,plan,'start',[0],network_consent=True)
        until(lambda:not service.workers)
        item = lambda:service.show(plan['batch_id'])['items'][0]
        old = video.stat()
        os.utime(video,ns=(old.st_atime_ns,old.st_mtime_ns+5_000_000_000))
        self.assertEqual(item()['state'],'succeeded')
        video.write_bytes(b'replaced')
        self.assertEqual(item()['state'],'failed')
        video.write_bytes(b'original')
        self.assertEqual(item()['state'],'succeeded')

    def test_old_ready_media_remains_visible_when_metadata_upgrade_cannot_be_written(self):
        video = self.root/'old.mp4'
        video.write_bytes(b'old video')
        service = BatchService(None,runner=lambda *a:None)
        plan = service.stage_extraction('old-format',[dict(source='https://example.com/a.mp4',
            outputs=['video'],media_directory=str(self.root))])
        batch = service._read(plan['batch_id'])
        batch['state'] = batch['items'][0]['state'] = 'succeeded'
        batch['items'][0]['assets']['video'] = dict(state='ready',path=str(video))
        service._save(batch)
        previous = service._path(plan['batch_id']).read_bytes()
        with patch.object(service,'_save',side_effect=OSError('disk full')), \
                patch('src.core.agent_workspace.extraction_batches._file_checksum',
                      side_effect=AssertionError('查询旧任务不应从头读取视频')):
            row = service.poll()['batches'][0]
        self.assertFalse(row.get('unavailable'))
        self.assertEqual(row['items'][0]['assets']['video']['state'],'ready')
        self.assertEqual(service._path(plan['batch_id']).read_bytes(),previous)

    def test_combined_poll_reads_each_batch_once_and_keeps_requested_page(self):
        service=BatchService(None)
        first=service.stage_extraction('poll-first',[dict(source=f'https://example.com/{i}.mp4',outputs=['text']) for i in range(120)],group=True)
        second=service.stage_extraction('poll-second',[dict(source='https://example.com/second.mp4',outputs=['text'])])
        with patch.object(service,'show',wraps=service.show) as read:
            rows=service.poll({first['batch_id']:75})['batches']
        self.assertEqual(read.call_count,2)
        row=next(row for row in rows if row['batch_id']==first['batch_id'])
        self.assertEqual(row['offset'],75)
        self.assertEqual([i['index'] for i in row['items']],list(range(75,120)))
        self.assertEqual(row['total'],120)
        self.assertEqual(next(row for row in rows if row['batch_id']==second['batch_id'])['items'][0]['index'],0)
        self.assertFalse(service.workers)
        with self.assertRaises(ValueError):service.poll({first['batch_id']:True})

    def test_combined_poll_bounds_transport_size_without_losing_later_batches(self):
        import json
        service=BatchService(None)
        expected=set()
        for batch in range(40):
            reply=service.stage_extraction(f'large-poll-{batch}',[dict(
                source=f'https://example.com/{batch}/{i}.mp4',title='中文'*200,outputs=['text'])
                for i in range(50)],group=True)
            expected.add(reply['batch_id'])
        seen=[];after='';chunks=0
        while True:
            reply=service.poll(after=after);chunks+=1
            self.assertLess(len(json.dumps({'result':reply}).encode()),600*1024)
            for row in reply['batches']:
                self.assertEqual(len(row['items']),50)
                seen.append(row['batch_id'])
            after=reply['next_after']
            if not after:break
            self.assertLess(chunks,40)
        self.assertGreater(chunks,1)
        self.assertEqual(set(seen),expected)
        self.assertEqual(len(seen),40)
        self.assertFalse(service.workers)

    def setUp(self):
        workspace_fixtures.AgentWorkspaceTests.setUp(self)
        data_patch=patch('src.core.models_manager.app_data_dir', return_value=self.root/'appdata')
        data_patch.start();self.addCleanup(data_patch.stop)
        self.sequence = 0

    def stage(self, service, count=1, **kwargs):
        return service.stage_extraction('test-stage', [dict(source=f'https://example.com/{i}.mp4',
            title=f'作品{i}', outputs=['text']) for i in range(count)], **kwargs)

    def control(self, service, plan, action, indices=None, **kwargs):
        self.sequence += 1
        current = service.show(plan['batch_id'])
        versions = {str(i):current['items'][i]['version'] for i in indices} if indices is not None else None
        return service.control_extraction(f'control-{self.sequence}', current['batch_id'],
            current['plan_hash'], action, indices, versions, **kwargs)

    def test_same_card_repeat_preserves_committed_results_and_requires_cloud_consent(self):
        calls = []
        video = self.root / '作品.mp4'
        def runner(item, batch, *args):
            outputs = item['requested_outputs']
            calls.append((outputs, item['attempt_selection']['prefer_subtitles']))
            if len(calls) == 2:
                raise ValueError('模型未能读取音频')
            assets = {}
            if 'video' in outputs:
                video.write_bytes(b'original')
                assets['video'] = str(video)
            return Transcript('第一稿' if len(calls) == 1 else '第二稿', [], engine=batch['engine'],
                              meta={'extraction_assets': assets})
        service = BatchService(None, runner=runner)
        plan = service.stage_extraction('same-card', [dict(source='https://example.com/work',
            outputs=['text','video'], prefer_subtitles=True)], media_directory=str(self.root))
        def run(action):
            self.control(service, plan, action, [0], network_consent=True)
            until(lambda: not service.workers)
            return service.show(plan['batch_id'])['items'][0]
        original = run('start')
        eid = original['document_id']
        self.assertTrue(eid)
        service.configure_extraction('switch', plan['batch_id'], plan['plan_hash'], engine='dashscope')
        with self.assertRaisesRegex(ValueError,'上传'):
            self.control(service, plan, 'reextract', [0], network_consent=True)
        self.assertEqual(len(calls), 1)
        service.configure_extraction('local', plan['batch_id'], service.show(plan['batch_id'])['plan_hash'],
                                     engine='local_whisper_mlx')
        failed = run('reextract')
        self.assertEqual((failed['state'], failed['document_id']), ('failed', eid))
        self.assertEqual(failed['assets']['video'], original['assets']['video'])
        self.assertIn('第一稿', library.load_markdown(eid))
        # Reload the service to exercise the saved card, including its previous result.
        service = BatchService(None, runner=runner)
        second = run('reextract')
        self.assertEqual((second['state'], second['document_id']), ('succeeded', eid))
        self.assertEqual(calls, [(['text','video'], True), (['text'], False), (['text'], False)])
        self.assertEqual(video.read_bytes(), b'original')
        self.assertIn('第二稿', library.load_markdown(eid))
        self.assertEqual(library.load(eid).meta['extraction_assets']['video'], str(video))

    def test_cli_stage_discovery_and_mixed_per_item_roundtrip(self):
        runtime = cli_fixtures.ExpansionTests.runtime(self, lambda item,*args:Transcript('正文',[],engine='local_sensevoice_q8'))
        invoke = lambda command,args:cli_fixtures.ExpansionTests.call(self, command,args,runtime)
        catalog = invoke('tools.catalog', {})
        self.assertTrue({'batches.stage','batches.configure','batches.control'} <= {c['command'] for c in catalog['commands']})
        plan = invoke('batches.stage', dict(request_id='cli-choices', engine='local_sensevoice_q8', group=True,
            items=[dict(source='https://example.com/a.mp4',outputs=['text'],prefer_subtitles=True),
                   dict(source='https://example.com/b.mp4',outputs=['video','cover'],prefer_subtitles=False,media_directory=str(self.root))]))
        self.assertEqual(plan['items'][0]['selection']['outputs'],['text'])
        self.assertEqual(plan['items'][1]['selection']['outputs'],['video','cover'])
        self.assertFalse(plan['items'][1]['selection']['prefer_subtitles'])
        self.assertFalse(runtime.expansion_batches().workers)

    def test_collected_batch_reuses_one_repository_read_for_identity_and_assets(self):
        from src.core.collect.models import CollectedItem
        from src.core.collect.repository import CollectionRepository

        media = self.root / 'saved.mp4'
        media.write_bytes(b'fixture video')
        items = [CollectedItem(str(12345+i), title=f'作品 {i}',
                               media_local_path=str(media), media_status='downloaded')
                 for i in range(64)]
        self.assertTrue(CollectionRepository().upsert_collected(items).success)
        service = BatchService(None)
        load = CollectionRepository.load
        with patch.object(CollectionRepository, 'load', autospec=True, side_effect=load) as read:
            result = service.stage_extraction('one-read', [
                dict(source=item.work_url, stable_key=item.stable_key, outputs=['text'])
                for item in items
            ], group=True)
        read.assert_called_once()
        self.assertEqual(result['total'], 64)
        self.assertEqual(result['items'][0]['assets']['video']['path'], str(media))
        self.assertFalse(service.workers)

    invoke = cli_fixtures.ExpansionTests.invoke

    def test_failed_text_preserves_successful_assets_and_only_missing_is_retried(self):
        video = self.root/'saved.mp4';video.write_bytes(b'video')
        calls = []
        def runner(item,batch,*args):
            calls.append(item['requested_outputs'])
            if len(calls)==1:
                return Transcript('',[],engine='',meta={'extraction_assets':{'video':str(video)},'extraction_errors':['文字提取失败']})
            return Transcript('完整文案',[],engine=batch['engine'])
        service = BatchService(None,runner=runner)
        plan = service.stage_extraction('partial', [dict(source='https://example.com/a.mp4',outputs=['text','video'],media_directory=str(self.root))])
        self.control(service,plan,'start',[0],network_consent=True)
        until(lambda:not service.workers)
        item = service.show(plan['batch_id'])['items'][0]
        self.assertEqual(item['assets']['video']['state'],'ready')
        self.assertEqual(item['assets']['text']['state'],'failed')
        self.control(service,plan,'retry',[0],network_consent=True)
        until(lambda:not service.workers)
        item = service.show(plan['batch_id'])['items'][0]
        self.assertEqual(calls,[['text','video'],['text']])
        self.assertTrue(library.load(item['document_id']).text.endswith('完整文案\n'))
        self.assertEqual(item['assets']['video']['path'],str(video))

    def test_missing_saved_asset_becomes_retryable_without_repeating_text(self):
        video=self.root/'saved.mp4';video.write_bytes(b'video')
        calls=[]
        def runner(item,batch,*args):
            calls.append(item['requested_outputs'])
            if 'video' in item['requested_outputs']:
                video.write_bytes(b'video')
            return Transcript('保留文案',[],engine=batch['engine'],meta={'extraction_assets':{'video':str(video)}})
        service=BatchService(None,runner=runner)
        plan=service.stage_extraction('missing-asset',[dict(source='https://example.com/a.mp4',outputs=['text','video'],media_directory=str(self.root))])
        self.control(service,plan,'start',[0],network_consent=True)
        until(lambda:not service.workers)
        video.unlink()
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(item['assets']['video']['state'],'failed')
        self.assertEqual(item['assets']['text']['state'],'ready')
        self.assertEqual(item['state'],'failed')
        self.control(service,plan,'retry',[0],network_consent=True)
        until(lambda:not service.workers)
        self.assertEqual(calls,[['text','video'],['video']])
        self.assertEqual(service.show(plan['batch_id'])['items'][0]['assets']['video']['state'],'ready')

    def test_deleted_document_can_be_supplemented_without_repeating_saved_media(self):
        video=self.root/'retained.mp4';video.write_bytes(b'video')
        calls=[]
        def runner(item,batch,*args):
            calls.append(item['requested_outputs'])
            return Transcript('补充的文案',[],engine=batch['engine'],
                              meta={'extraction_assets':{'video':str(video)}})
        service=BatchService(None,runner=runner)
        plan=service.stage_extraction('missing-text',[dict(source='https://example.com/a.mp4',
            outputs=['text','video'],media_directory=str(self.root))])
        self.control(service,plan,'start',[0],network_consent=True)
        until(lambda:not service.workers)
        original=service.show(plan['batch_id'])['items'][0]['document_id']
        library.delete(original)
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(item['assets']['text']['state'],'failed')
        self.assertIsNone(item.get('document_id'))
        self.assertEqual(item['assets']['video']['state'],'ready')
        # Missing text is an invitation to act, never an automatic new request.
        self.assertEqual(len(calls),1)
        self.control(service,plan,'retry',[0],network_consent=True)
        until(lambda:not service.workers)
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(calls,[['text','video'],['text']])
        self.assertNotEqual(item['document_id'],original)
        self.assertIsNone(library.load(original))
        self.assertEqual(item['assets']['text']['state'],'ready')

    def test_resume_with_existing_manuscript_only_fills_missing_cover(self):
        url = 'https://example.com/paused.mp4'
        eid = library.save(Transcript('已有文稿', [], source=url), '旧稿')
        cover = self.root / 'resumed.jpg'
        calls = []
        def runner(item, batch, *args):
            calls.append(item['requested_outputs'])
            cover.write_bytes(b'cover')
            return Transcript('', [], meta={'extraction_assets': {'cover': str(cover)}})
        service = BatchService(None, runner=runner)
        plan = service.stage_extraction('paused-cover', [dict(source=url, outputs=['text', 'cover'],
            media_directory=str(self.root))], engine='dashscope')
        self.control(service, plan, 'pause', [0])
        self.control(service, plan, 'resume', [0], network_consent=True)
        until(lambda: not service.workers)
        item = service.show(plan['batch_id'])['items'][0]
        self.assertEqual((item['state'], item['document_id']), ('succeeded', eid))
        self.assertEqual(calls, [['cover']])

    def test_gui_cover_retry_cannot_authorize_text_after_library_change(self):
        from types import SimpleNamespace
        from src.ui.extraction.batches import WorkspaceBatches

        cover = self.root / 'cover.jpg'
        runs = []
        def runner(item, batch, *args):
            outputs = item['requested_outputs']
            runs.append(outputs)
            cover.write_bytes(b'cover')
            return Transcript('测试文稿' if 'text' in outputs else '', [], engine=batch['engine'],
                              meta={'extraction_assets': {'cover': str(cover)}})
        service = BatchService(None, runner=runner)
        plan = service.stage_extraction('cover-race', [dict(source='https://example.com/video.mp4',
            outputs=['text', 'cover'], media_directory=str(self.root))], engine='dashscope')
        bid = plan['batch_id']
        self.control(service, plan, 'start', [0], network_consent=True, cloud_upload_consent=True)
        until(lambda: not service.workers)
        cover.unlink()
        view = service.show(bid)
        self.assertEqual(view['items'][0]['assets']['text']['state'], 'ready')
        ui = SimpleNamespace(main=None, views={bid: view},
            _row=lambda bid, i: (ui.views[bid], ui.views[bid]['items'][i]),
            _submit=lambda op, args, *rest, **kw: service.control_extraction(**args))
        with patch('src.ui.dialogs.confirm') as confirm:
            WorkspaceBatches.control(ui, bid, 'retry', [0])
            until(lambda: not service.workers)
            self.assertEqual(runs[-1], ['cover'])
            cover.unlink()
            ui.views[bid] = service.show(bid)
            library.delete(ui.views[bid]['items'][0]['document_id'])
            with self.assertRaisesRegex(ValueError, '请明确确认'):
                WorkspaceBatches.control(ui, bid, 'retry', [0])
            confirm.assert_not_called()
            self.assertFalse(service.workers)
            ui.views[bid] = service.show(bid)
            confirm.return_value = False
            WorkspaceBatches.control(ui, bid, 'retry', [0])
            self.assertEqual(len(runs), 2)
            confirm.return_value = True
            WorkspaceBatches.control(ui, bid, 'retry', [0])
            until(lambda: not service.workers)
            self.assertEqual(confirm.call_count, 2)
            self.assertEqual(runs, [['text', 'cover'], ['cover'], ['text', 'cover']])


    def test_configuration_is_per_work_stale_edits_and_queued_edits_fail(self):
        entered,release = threading.Event(),threading.Event()
        self.addCleanup(release.set)
        def runner(item,batch,*args):
            entered.set();release.wait(4)
            return Transcript('完成',[],engine=batch['engine'])
        service=BatchService(None,runner=runner);plan=self.stage(service,2)
        self.control(service,plan,'start',[0],network_consent=True)
        self.assertTrue(entered.wait(2))
        current=service.show(plan['batch_id']);row=current['items'][1]
        updated=service.configure_extraction('change-1',plan['batch_id'],plan['plan_hash'],
            [dict(index=1,version=row['version'],outputs=['video'],prefer_subtitles=True,media_directory=str(self.root))])
        self.assertEqual(updated['items'][0]['selection']['outputs'],['text'])
        self.assertEqual(updated['items'][1]['selection']['outputs'],['video'])
        with self.assertRaises(library.RevisionConflict):
            service.configure_extraction('change-stale',plan['batch_id'],plan['plan_hash'],
                [dict(index=1,version=row['version'],outputs=['cover'])])
        with self.assertRaises(ValueError):
            service.configure_extraction('change-running',plan['batch_id'],plan['plan_hash'],
                [dict(index=0,version=updated['items'][0]['version'],outputs=['cover'])])
        release.set();until(lambda:not service.workers)

    def test_no_fixed_count_limit_and_paged_results_preserve_identity(self):
        service=BatchService(None,runner=lambda *a:self.fail('准备和查询不能执行'))
        plan=self.stage(service,1201,group=True)
        with patch.object(service,'_read',wraps=service._read) as manifest, \
                patch.object(service,'_state_path',wraps=service._state_path) as journals:
            page=service.show(plan['batch_id'],offset=1198,limit=3)
        manifest.assert_called_once()
        journals.assert_not_called()
        self.assertEqual(page['total'],1201)
        self.assertEqual([i['index'] for i in page['items']],[1198,1199,1200])
        self.assertFalse(page['has_more'])
        self.assertEqual(service.list()[0]['total'],1201)

    def test_model_freezes_but_other_drafts_remain_editable_and_local_is_serial(self):
        lock=threading.Lock();active=[0];peak=[0]
        def runner(item,batch,*args):
            with lock:active[0]+=1;peak[0]=max(peak[0],active[0])
            time.sleep(.03)
            with lock:active[0]-=1
            return Transcript('正文',[],engine=batch['engine'])
        service=BatchService(None,runner=runner);plan=self.stage(service,7)
        self.control(service,plan,'start',network_consent=True)
        until(lambda:not service.workers)
        self.assertEqual(peak[0],1)
        with self.assertRaises(ValueError):
            service.configure_extraction('engine-change',plan['batch_id'],plan['plan_hash'],engine='dashscope')

    def test_cloud_parallelism_unknown_results_never_enter_normal_retry(self):
        active=[0];peak=[0];lock=threading.Lock();calls=[]
        def runner(item,batch,*args):
            from src.core.engines.cloud_http import CloudFailure
            with lock:active[0]+=1;peak[0]=max(peak[0],active[0]);calls.append(item['index'])
            time.sleep(.03)
            with lock:active[0]-=1
            if item['index']==0:raise CloudFailure('unknown')
            return Transcript('云端正文',[],engine='dashscope')
        service=BatchService(None,runner=runner);plan=self.stage(service,9,engine='dashscope')
        self.control(service,plan,'start',network_consent=True,cloud_upload_consent=True)
        until(lambda:not service.workers)
        self.assertGreater(peak[0],1)
        self.assertEqual(service.show(plan['batch_id'])['items'][0]['assets']['text']['state'],'unknown')
        before=list(calls)
        self.control(service,plan,'retry',network_consent=True,cloud_upload_consent=True)
        until(lambda:not service.workers)
        self.assertEqual(calls,before)

    def test_unknown_text_does_not_block_an_explicit_media_only_supplement(self):
        from types import SimpleNamespace
        from src.ui.extraction.batches import WorkspaceBatches
        from src.core.engines.cloud_http import CloudFailure
        video=self.root/'supplement.mp4';video.write_bytes(b'video')
        cover=self.root/'supplement.jpg';cover.write_bytes(b'cover')
        calls=[]
        def runner(item,batch,*args):
            calls.append(item['requested_outputs'])
            if len(calls)==1:raise CloudFailure('unknown')
            if 'text' in item['requested_outputs']:
                return Transcript('再次确认后的文案', [])
            return Transcript('',[],meta={'extraction_assets':{'video':str(video),'cover':str(cover)}})
        service=BatchService(None,runner=runner)
        plan=service.stage_extraction('unknown-audio', [dict(source='https://example.com/work.mp4',
            outputs=['text'], media_directory=str(self.root))], engine='dashscope')
        self.control(service,plan,'start',[0],network_consent=True,cloud_upload_consent=True)
        until(lambda:not service.workers)
        item=service.show(plan['batch_id'])['items'][0]
        ui = SimpleNamespace(_row=lambda *_: (plan, item), _accept=None,
                             _submit=lambda op, args, *_, **kw: service.configure_extraction(**args()))
        original = item['selection']['prefer_subtitles']
        with self.assertRaisesRegex(ValueError, '字幕策略'):
            WorkspaceBatches.configure_choices(ui, plan['batch_id'], 0, ['video'], not original)
        WorkspaceBatches.configure_choices(ui, plan['batch_id'], 0, ['video', 'cover'], original)
        self.control(service,plan,'start',[0],network_consent=True)
        until(lambda:not service.workers)
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(len(calls), 2)
        self.assertEqual(set(calls[-1]), {'video', 'cover'})
        self.assertEqual(item['assets']['text']['state'],'unknown')
        self.assertEqual(item['assets']['video']['state'],'ready')
        self.assertEqual(item['assets']['cover']['state'],'ready')
        ui.main = None
        ui.views = {plan['batch_id']: service.show(plan['batch_id'])}
        ui._submit = lambda op, args, *_, **kw: service.control_extraction(**args)
        with patch('src.ui.dialogs.confirm', side_effect=[True, False]):
            WorkspaceBatches.control(ui, plan['batch_id'], 'retry_unknown', [0])
        self.assertEqual(len(calls), 2)
        with patch('src.ui.dialogs.confirm', side_effect=[True, True]):
            WorkspaceBatches.control(ui, plan['batch_id'], 'retry_unknown', [0])
        until(lambda:not service.workers)
        self.assertEqual(calls[2:], [['text']])

    def test_media_only_uses_no_asr_key_and_empty_choice_is_not_completed(self):
        video=self.root/'saved-video.mp4';video.write_bytes(b'video')
        service=BatchService(None)
        plan=service.stage_extraction('media-only',[dict(source='https://example.com/a.mp4',outputs=['video'],media_directory=str(self.root))],engine='dashscope')
        result=Transcript('',[],meta={'extraction_assets':{'video':str(video)}})
        with patch.object(service,'_prepare_cloud_engine',side_effect=AssertionError('不能读密钥')),patch('src.core.extraction.acquire_source',return_value=result):
            self.control(service,plan,'start',[0],network_consent=True)
            until(lambda:not service.workers)
        self.assertEqual(service.show(plan['batch_id'])['items'][0]['assets']['video']['state'],'ready')
        empty=service.stage_extraction('empty',[dict(source='https://example.com/empty.mp4',outputs=[])])
        self.assertEqual(empty['items'][0]['state'],'draft')

    def test_result_save_failure_recovers_cache_without_second_recognition(self):
        calls=[]
        def runner(item,batch,*args):
            calls.append(item['index']);return Transcript('不可重复收费的正文',[],engine='dashscope')
        service=BatchService(None,runner=runner);plan=self.stage(service,engine='dashscope')
        with patch.object(library,'finish_transcript_document',side_effect=OSError('fixture disk busy')):
            self.control(service,plan,'start',[0],network_consent=True,cloud_upload_consent=True)
            until(lambda:not service.workers)
        self.assertTrue(service.show(plan['batch_id'])['items'][0]['save_pending'])
        self.control(service,plan,'check',[0])
        until(lambda:not service.workers)
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(calls,[0])
        self.assertEqual(item['state'],'succeeded')
        self.assertIn('不可重复收费的正文',library.load(item['document_id']).text)

    def test_readding_unfinished_work_locates_original_and_new_text_is_explicit(self):
        service=BatchService(None,runner=lambda *a:self.fail('创建任务不能执行'))
        first=self.stage(service)
        again=service.stage_extraction('readd',[dict(source=first['items'][0]['source'])])
        item=again['items'][0]
        self.assertEqual(item['state'],'duplicate')
        self.assertEqual(item['existing_task'],dict(batch_id=first['batch_id'],index=0))
        explicit=service.stage_extraction('explicit',[dict(source=item['source'],new_text=True)])
        self.assertEqual(explicit['items'][0]['state'],'draft')

    def test_model_change_replay_is_idempotent_and_bad_choices_do_not_mutate(self):
        service=BatchService(None,runner=lambda *a:self.fail('设置不能执行'))
        plan=self.stage(service)
        args=('model-command',plan['batch_id'],plan['plan_hash'])
        changed=service.configure_extraction(*args,engine='local_whisper_mlx_4bit')
        replay=service.configure_extraction(*args,engine='local_whisper_mlx_4bit')
        self.assertEqual(replay['plan_hash'],changed['plan_hash'])
        for outputs in ([{}],['text','text'],True,'text'):
            with self.assertRaises(ValueError):
                service.configure_extraction('invalid',changed['batch_id'],changed['plan_hash'],
                    [dict(index=0,version=changed['items'][0]['version'],outputs=outputs)])
        self.assertEqual(service.show(plan['batch_id'])['items'][0]['selection']['outputs'],['text'])

    def test_individual_pause_survives_batch_resume_and_removal_undo_keeps_identity(self):
        entered,release=threading.Event(),threading.Event();self.addCleanup(release.set)
        calls=[]
        def runner(item,batch,*args):
            calls.append(item['index']);entered.set();release.wait(3)
            return Transcript('正文',[],engine=batch['engine'])
        service=BatchService(None,runner=runner);plan=self.stage(service,4)
        self.control(service,plan,'start',network_consent=True)
        self.assertTrue(entered.wait(2))
        self.control(service,plan,'pause',[1])
        self.control(service,plan,'pause')
        release.set();until(lambda:not service.workers)
        self.control(service,plan,'resume',network_consent=True)
        until(lambda:not service.workers)
        self.assertEqual(calls,[0,2,3])

        before=service.show(plan['batch_id'])
        removed=self.control(service,plan,'dismiss')
        self.assertEqual(removed['visible_total'],0)
        self.assertEqual(removed['total'],0)
        restored=service.control_extraction('undo',plan['batch_id'],plan['plan_hash'],'restore',
            [int(n) for n in removed['dismissed']],removed['dismissed'])
        self.assertEqual(restored['total'],4)
        self.assertEqual([i['document_id'] for i in before['items']],[i['document_id'] for i in restored['items']])
        self.assertEqual(calls,[0,2,3])

    def test_pause_before_first_start_can_resume_after_reopening(self):
        calls=[]
        service=BatchService(None,runner=lambda *a:self.fail('暂停不能执行'))
        plan=self.stage(service)
        self.control(service,plan,'pause',[0])
        reopened=BatchService(None,runner=lambda item,batch,*a:(calls.append(item['index']) or
            Transcript('恢复后正文',[],engine=batch['engine'])))
        self.control(reopened,plan,'resume',[0],network_consent=True)
        until(lambda:not reopened.workers)
        self.assertEqual(calls,[0])
        self.assertEqual(reopened.show(plan['batch_id'])['items'][0]['state'],'succeeded')

    def test_long_valid_request_id_still_saves_a_readable_document(self):
        service=BatchService(None,runner=lambda item,batch,*a:Transcript('完整长编号正文',[],engine=batch['engine']))
        plan=service.stage_extraction('r'*100,[dict(source='https://example.com/long-id.mp4')])
        self.control(service,plan,'start',network_consent=True)
        until(lambda:not service.workers)
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(item['state'],'succeeded',item)
        self.assertLessEqual(len(item['document_id']),160)
        self.assertIn('完整长编号正文',library.load(item['document_id']).text)

    def test_restart_sent_request_becomes_unknown_and_never_replays(self):
        service=BatchService(None,runner=lambda *a:self.fail('未知请求不能自动执行'))
        plan=self.stage(service,engine='dashscope')
        batch=service._read(plan['batch_id']);item=batch['items'][0]
        item.update(state='interrupted',attempt_id='sent-once',attempt_selection=item['selection'],
                    cloud_attempt={'state':'sending'})
        item['assets']['text']['state']='pending'
        service._save(batch)
        restarted=BatchService(None,runner=lambda *a:self.fail('未知请求不能重放'))
        checked=restarted.show(plan['batch_id'])
        self.assertEqual(checked['items'][0]['assets']['text']['state'],'unknown')
        self.control(restarted,plan,'retry',network_consent=True,cloud_upload_consent=True)
        self.assertFalse(restarted.workers)

    def test_two_local_batches_wait_for_the_same_actual_resource(self):
        from src.core.engines.asr_resource import model_use
        active=[0];peak=[0];lock=threading.Lock()
        def runner(item,batch,*args):
            with model_use('fake-model',retain=True,root=self.root/'model-lock'):
                with lock:active[0]+=1;peak[0]=max(peak[0],active[0])
                time.sleep(.04)
                with lock:active[0]-=1
            return Transcript('串行结果',[],engine=batch['engine'])
        service=BatchService(None,runner=runner);first=self.stage(service,3)
        second=service.stage_extraction('second',[dict(source='https://example.com/second.mp4')])
        self.control(service,first,'start',network_consent=True)
        self.control(service,second,'start',network_consent=True)
        until(lambda:not service.workers)
        self.assertEqual(peak[0],1)
        self.assertEqual(service.show(first['batch_id'])['counts']['succeeded'],3)
        self.assertEqual(service.show(second['batch_id'])['counts']['succeeded'],1)

    def test_cli_private_manifest_admits_large_batch_and_checksum_refuses_changes(self):
        import hashlib,json,os
        runtime=cli_fixtures.ExpansionTests.runtime(self,lambda *a:self.fail('清单准备不能执行'))
        manifest=self.root/'works.jsonl'
        payload=''.join(json.dumps(dict(source=f'https://example.com/manifest/{n}.mp4',title='长标题'*50))+'\n'
                        for n in range(2601)).encode()
        manifest.write_bytes(payload);os.chmod(manifest,0o600)
        args=dict(request_id='manifest',items_file=str(manifest),items_sha256=hashlib.sha256(payload).hexdigest(),group=True)
        plan=cli_fixtures.ExpansionTests.call(self,'batches.stage',args,runtime)
        self.assertEqual(plan['total'],2601)
        self.assertLessEqual(len(plan['items']),50)
        manifest.write_bytes(payload+b'{}\n')
        code,reply=self.invoke('batches.stage',dict(args,request_id='changed'),runtime)
        self.assertNotEqual(code,0)
        self.assertEqual(len(runtime.expansion_batches().list()),1)

    def test_homepage_share_and_work_links_stage_the_same_saved_identity(self):
        from src.core.collect.models import CollectedItem
        from src.core.collect.repository import CollectionRepository
        collected = CollectedItem('12345', title='同一个作品')
        self.assertTrue(CollectionRepository().upsert_collected([collected]).success)
        service = BatchService(None, runner=lambda *a:self.fail('准备任务不能下载或转录'))
        sources = [collected.work_url, 'https://www.iesdouyin.com/share/video/12345/',
                   'https://www.douyin.com/video/12345/?from=share#detail']
        plan = service.stage_extraction('share-aliases', [dict(source=s, stable_key=collected.stable_key)
                                                        for s in sources], group=True)
        self.assertEqual({r['source'] for r in plan['items']}, {collected.work_url})
        self.assertEqual({r['stable_key'] for r in plan['items']}, {collected.stable_key})
        reopened = BatchService(None).show(plan['batch_id'])
        self.assertEqual(reopened['total'], 3)
        self.assertEqual(len([r for r in reopened['items'] if r['state'] != 'duplicate']), 1)
        self.assertFalse(service.workers)

    def test_homepage_mismatched_identity_still_rejects_without_a_partial_batch(self):
        from src.core.collect.models import CollectedItem
        from src.core.collect.repository import CollectionRepository
        collected = CollectedItem('12345', title='必须对应本人作品')
        CollectionRepository().upsert_collected([collected])
        service = BatchService(None, runner=lambda *a:self.fail('错误身份不能执行'))
        for n, source in enumerate(['https://www.iesdouyin.com/share/video/99999/',
                'https://www.douyin.com.evil.example/video/12345',
                'https://example.com/?url=https://www.douyin.com/video/12345',
                'https://www.douyin.com/user/12345', 'https://v.douyin.com/unknown/']):
            with self.subTest(source=source), self.assertRaises(ValueError):
                service.stage_extraction('bad-identity-'+str(n), [
                    dict(source=collected.work_url, stable_key=collected.stable_key),
                    dict(source=source, stable_key=collected.stable_key)], group=True)
        self.assertEqual(service.list(), [])

    def test_homepage_identity_reuses_existing_input_pipeline_and_saves_history_status(self):
        import subprocess
        from types import SimpleNamespace
        from src.core.collect.models import CollectedItem
        from src.core.collect.repository import CollectionRepository
        from src.core.live_recording.media import bundled_ffmpeg
        collected=CollectedItem('12345',title='已采集作品',work_url='https://www.douyin.com/video/12345')
        sample=self.root/'sample.mp4'
        subprocess.run([bundled_ffmpeg(),'-v','error','-f','lavfi','-i','color=c=blue:s=160x90:r=10',
            '-f','lavfi','-i','sine=frequency=440:sample_rate=16000','-t','1','-c:v','libx264','-c:a','aac',str(sample)],check=True)
        fetched=[]
        def fetch(stable_key,destination,progress,meta):
            fetched.append(stable_key)
            output=Path(destination)/'video.mp4';output.write_bytes(sample.read_bytes());return output
        engine=SimpleNamespace(display_name='隔离模型',transcribe=lambda *a,**kw:Transcript('采集完整正文',[],engine='local_sensevoice_q8'))
        repository=CollectionRepository();repository.upsert_collected([collected])
        with patch('src.core.collect.transcription_input.download_collected_input',side_effect=fetch), \
                patch('src.core.pipeline.resolve_source',side_effect=AssertionError('禁止联网回退')), \
                patch('src.core.pipeline.get_engine',return_value=engine):
            service=BatchService(None)
            plan=service.stage_extraction('collected',[dict(source='https://www.iesdouyin.com/share/video/12345/',stable_key=collected.stable_key)])
            self.control(service,plan,'start',network_consent=True)
            until(lambda:not service.workers)
        item=service.show(plan['batch_id'])['items'][0]
        self.assertEqual(item['state'],'succeeded',item)
        self.assertEqual(fetched,[collected.stable_key])
        self.assertEqual(repository.load().items[0].transcript_status,'completed')
        self.assertIn('采集完整正文',library.load(item['document_id']).text)


if __name__=='__main__':unittest.main()
