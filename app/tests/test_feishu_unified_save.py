"""Offline acceptance for user tables and shared saving; no system credentials/network."""
from __future__ import annotations
from dataclasses import replace
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from src.core import feishu, feishu_mapping as m, feishu_save as s, feishu_documents as docs
from src.core.feishu_storage import WorkArchiveRecord


def field(fid,name,kind=1,**kwargs):return {'field_id':fid,'field_name':name,'type':kind,**kwargs}
FIELDS=[field('a','视频名称'),field('b','点赞数',2),field('c','逐字稿文案'),field('d','主题'),field('e','话题/开头拆解'),field('f','收藏',2)]


class ApiSessionTests(unittest.TestCase):
    def test_scoped_connection_reused_and_closed_after_error(self):
        from unittest.mock import MagicMock
        session=MagicMock();response=MagicMock();response.json.return_value={'code':0,'data':{}}
        session.request.return_value=response
        with patch('requests.Session',return_value=session),patch('requests.request') as ordinary:
            with self.assertRaisesRegex(RuntimeError,'stop'):
                with feishu.api_session():
                    feishu._api('GET','/fake','fake')
                    with feishu.api_session():feishu._api('GET','/fake','fake')
                    raise RuntimeError('stop')
            self.assertEqual(session.request.call_count,2);session.close.assert_called_once()
            ordinary.return_value=response;feishu._api('GET','/fake','fake');ordinary.assert_called_once()


class MappingTests(unittest.TestCase):
    def test_collected_details_are_serialized_without_overwriting_manual_tags(self):
        keys=('platform','content_kind','author_verify','tags','original_transcript_text')
        fields=[field(key,m.SOURCE_BY_KEY[key].name,m.SOURCE_BY_KEY[key].types[0]) for key in keys]
        fields.append(field('manual','标签'))
        chosen,_=m.suggest_mapping(fields)
        record=WorkArchiveRecord(platform='douyin',content_kind='video',author_verify='认证',
            tags=('学习','创作'),original_transcript_text='原文')
        values=m.mapped_values(record,fields,chosen)
        self.assertEqual(values,{'来源平台':'抖音','作品类型':'视频','作者认证':'认证',
            '作品话题':'学习、创作','原始转录':'原文'})
        self.assertEqual(m.source_value(WorkArchiveRecord(),'content_kind'),'')
        self.assertEqual(m.source_value(WorkArchiveRecord(),'tags'),'')
    def test_excluded_metadata_is_not_automatched_even_from_saved_mapping(self):
        excluded={'work_id':('作品ID',1),'author_id':('作者平台号',1),
            'author_fans':('作者粉丝数',1),'author_total_likes':('作者总获赞',2),
            'author_works':('作者作品数',2),'language':('语种',1)}
        fields=[field('title','标题')]+[field(key,name,kind) for key,(name,kind) in excluded.items()]
        saved={key:{'field_id':key,'type':kind} for key,(_,kind) in excluded.items()}
        chosen,issues=m.suggest_mapping(fields,saved)
        self.assertFalse(set(excluded)&set(chosen))
        self.assertEqual(m.mapped_values(WorkArchiveRecord(title='保留作品',work_id='id',
            author_id='handle',author_fans=123,author_total_likes=45,author_works=6,language='zh'),
            fields,chosen),{'标题':'保留作品'})

    def test_aliases_and_manual_analysis(self):
        chosen,issues=m.suggest_mapping(FIELDS)
        self.assertEqual(issues,[])
        self.assertEqual(chosen['title']['field_id'],'a')
        payload=m.mapped_values(WorkArchiveRecord(title='一',like_count=0,transcript_text='完整正文'),FIELDS,chosen)
        self.assertEqual(payload,{'视频名称':'一','点赞数':0,'逐字稿文案':'完整正文'})
    def test_ambiguous_and_wrong_type_do_not_guess(self):
        chosen,issues=m.suggest_mapping([field('a','点赞数',2),field('b','点赞量',2),field('c','转录文稿',20)])
        self.assertIsNone(chosen['like_count']);self.assertIn('like_count',issues);self.assertIn('transcript_text',issues)
    def test_saved_id_survives_rename_not_delete_or_type_change(self):
        chosen,_=m.suggest_mapping(FIELDS)
        renamed=[dict(x,field_name='我的视频') if x['field_id']=='a' else x for x in FIELDS]
        resolved,issues=m.suggest_mapping(renamed,chosen)
        self.assertNotIn('title',issues);self.assertEqual(resolved['title']['field_id'],'a')
        renamed[0]['field_id']='new'
        self.assertIn('title',m.suggest_mapping(renamed,chosen)[1])
        renamed[0]=field('a','视频名称',2)
        self.assertIn('title',m.suggest_mapping(renamed,chosen)[1])
    def test_previously_skipped_field_not_automatically_added(self):
        chosen,_=m.suggest_mapping([field('a','标题')])
        result,_=m.suggest_mapping([field('a','标题'),field('b','点赞',2)],chosen)
        self.assertIsNone(result['like_count'])
    def test_protected_formula_duplicate_destinations_block(self):
        for f in (field('a','主题'),field('a','标题',1,is_computed=True)):
            with self.assertRaises(ValueError):m.validate_mapping([f],{'title':{'field_id':'a','type':1}})
        with self.assertRaises(ValueError):m.validate_mapping([field('a','标题')],{'title':{'field_id':'a','type':1},'description':{'field_id':'a','type':1}})
    def test_exact_name_type_conflict_never_silently_uses_alias(self):
        chosen,issues=m.suggest_mapping([field('a','点赞',1),field('b','点赞数',2)])
        self.assertIsNone(chosen['like_count']);self.assertIn('like_count',issues)

    def test_saved_column_renamed_as_manual_or_made_readonly_is_blocked(self):
        saved={'title':{'field_id':'a','type':1}}
        for f in (field('a','主题'),field('a','标题',is_readonly=True)):
            chosen,issues=m.suggest_mapping([f],saved)
            self.assertIsNone(chosen['title']);self.assertIn('title',issues)
            with self.assertRaises(ValueError):m.validate_mapping([f],saved)

    def test_empty_values_do_not_create_empty_rows(self):
        chosen,_=m.suggest_mapping(FIELDS)
        with self.assertRaises(ValueError):m.mapped_values(WorkArchiveRecord(),FIELDS,chosen)
    def test_user_templates_have_correct_order_and_manual_blanks(self):
        self.assertEqual([x[0] for x in m.template_fields('topic')],['标题','发布日期','时长','点赞','收藏','评论','分享','原作品链接','音视频直链','逐字稿文案','主题','话题/开头拆解','封面','标签','作者昵称','采集日期'])
        self.assertEqual([x[0] for x in m.template_fields('research')],['标题','作者昵称','发布日期','时长','点赞','收藏','评论','分享','原作品链接','音视频直链','转录文稿','封面','音视频附件','采集时间'])
        self.assertNotIn('recommend_count',m.SOURCE_BY_KEY)
        for kind in ('topic','research'):
            fields=[field(str(i),spec[0],spec[1]) for i,spec in enumerate(m.template_fields(kind))]
            chosen,_=m.suggest_mapping(fields)
            values=m.mapped_values(WorkArchiveRecord(title='作品',author_name='作者',published_at_ms=1700000000000,captured_at_ms=1800000000000),fields,chosen)
            self.assertEqual(values['作者昵称'],'作者')
            self.assertEqual(values['发布日期'],1700000000000)
            self.assertEqual(values['采集日期' if kind=='topic' else '采集时间'],1800000000000)
            self.assertFalse({'主题','话题/开头拆解','标签','推荐'} & values.keys())

    def test_template_number_properties_follow_native_feishu_contract(self):
        # Official app-table-field/guide: integer thousands is "1,000".
        # CLI's style.thousands_separator is a different representation.
        for kind in ('topic', 'research'):
            numeric=[feishu._bitable_field_payload(x) for x in m.template_fields(kind) if x[1]==2]
            self.assertEqual(len(numeric),4)
            for payload in numeric:
                self.assertEqual(payload['property'],{'formatter':'1,000'})

    def test_failed_template_setup_exposes_created_base_and_blocks_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            store=s.SaveStore(Path(folder));selection={'template_id':'topic','name':'测试','operation_id':'op'}
            with patch.object(feishu,'_user_token',return_value='fake'),patch.object(feishu,'_api',return_value={'app':{'app_token':'NEW','url':'https://feishu.cn/base/NEW'}}) as api,patch.object(feishu,'_prepare_initial_bitable_table',side_effect=feishu.FeishuApiError(1254001,'飞书接口报错(code 1254001)。')):
                with self.assertRaisesRegex(feishu.FeishuApiError,'已创建.*https://feishu.cn/base/NEW'):
                    s._create_table(selection,store,'user')
                self.assertEqual(store.read(s.digest(['user','new-table','op']))['state'],'created')
                with self.assertRaisesRegex(ValueError,'上次新建表格尚未确认'):
                    s._create_table(selection,store,'user')
                self.assertEqual(api.call_count,1)

    def test_builtin_templates_survive_source_unavailability(self):
        from src.core.feishu_templates import template_definition
        with tempfile.TemporaryDirectory() as folder:
            for kind in ('topic','research'):
                definition=template_definition(kind)
                actual=[field(str(i),spec[0],spec[1]) for i,spec in enumerate(definition['fields'])]
                calls=[]
                def api(method,path,token,**kwargs):
                    calls.append((method,path,kwargs))
                    if method=='POST' and path=='/bitable/v1/apps':return {'app':{'app_token':'NEW'}}
                    if method=='GET' and path=='/bitable/v1/apps/NEW/tables/T/views':return {'items':[{'view_id':'V'}]}
                    if method=='PATCH' and path=='/bitable/v1/apps/NEW/tables/T/views/V':return {}
                    raise AssertionError('Unexpected source access: '+path)
                with patch.object(feishu,'_api',side_effect=api),patch.object(feishu,'_user_token',return_value='fake'),patch.object(feishu,'_prepare_initial_bitable_table',return_value='T') as prepare,patch.object(s,'table_fields',return_value=actual):
                    s._create_table({'template_id':kind,'name':'新库','operation_id':kind},s.SaveStore(Path(folder)),'user')
                    self.assertEqual(prepare.call_args.args[1:3],(definition['table_name'],definition['fields']))
                    self.assertEqual(calls[-1][2]['json'],{'view_name':definition['view_name']})
                changed=template_definition(kind);changed['fields'].clear()
                self.assertTrue(template_definition(kind)['fields'])
    def test_folder_and_base_links_are_validated(self):
        self.assertEqual(s.parse_resource('https://my.feishu.cn/drive/folder/Abc',('folder','wiki'))[:2],('folder','Abc'))
        for url in ('http://my.feishu.cn/base/abc','https://feishu.cn.evil.test/base/abc','https://user@my.feishu.cn/base/abc'):
            with self.assertRaises(ValueError):s.parse_resource(url)


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=s.SaveStore(Path(self.tmp.name)/'receipts')
        self.calls=[];self.rows={};self.fail_title=None
        self.selection={'account_id':'ACCOUNT','format':'table','mode':'existing','app_token':'APP','table_id':'TABLE','name':'我的表','url':'https://my.feishu.cn/base/APP?table=TABLE','field_map':m.suggest_mapping(FIELDS)[0],'repeat_mode':'update','operation_id':'one'}
        self.patches=[patch.object(s,'account_info',return_value={'account_id':'ACCOUNT'}),patch.object(s,'table_fields',return_value=FIELDS),patch.object(feishu,'_user_token',return_value='fake'),patch.object(feishu,'_api',side_effect=self.api)]
        for p in self.patches:p.start();self.addCleanup(p.stop)
    def api(self,method,path,token,**kw):
        self.calls.append((method,path,kw))
        if method=='GET' and '/records/' in path:
            rid=path.rsplit('/',1)[-1]
            if rid not in self.rows:raise feishu.FeishuApiError(1254043,'记录不存在')
            return {'record':{'record_id':rid,'fields':self.rows[rid]}}
        if 'batch_create' in path or 'batch_update' in path:
            row=kw['json']['records'][0]
            if row['fields'].get('视频名称')==self.fail_title:raise feishu.FeishuApiError(1254000,'写入失败')
            rid=row.get('record_id') or 'rec'+str(len(self.rows)+1)
            self.rows.setdefault(rid,{}).update(row['fields'])
            return {'records':[{'record_id':rid}]}
        if '/records/search' in path:return {'items':[]}
        raise AssertionError((method,path,kw))
    def save(self,*records):return s.save_records(tuple(records),self.selection,store=self.store)

    def managed_cover(self):
        from PIL import Image
        root = Path(self.tmp.name) / 'data'
        self.enterContext(patch('src.core.models_manager.app_data_dir', return_value=root))
        fields = FIELDS + [field('cover', '封面', 17)]
        self.enterContext(patch.object(s, 'table_fields', return_value=fields))
        self.selection['field_map'] = m.suggest_mapping(fields)[0]
        self.fail_title = '明确拒收的标题'
        path = root / 'collection/covers/douyin/original.png'
        path.parent.mkdir(parents=True)
        Image.new('RGB', (2, 2), 'red').save(path)
        record = WorkArchiveRecord(source_id='local-cover', title='作品', cover_local_path='douyin/original.png')
        return path, record

    def test_changed_path_after_cover_check_never_uploads_the_replacement(self):
        from PIL import Image
        from src.core.collect import export
        path, record = self.managed_cover()
        original = path.read_bytes()
        replacement = path.with_name('other.png')
        Image.new('RGB', (2, 2), 'blue').save(replacement)
        checked_read = export._managed_cover_file
        def replace_after_check(*args, **kwargs):
            checked = checked_read(*args, **kwargs)
            replacement.replace(path)
            return checked
        with patch.object(export, '_managed_cover_file', side_effect=replace_after_check), \
                patch.object(feishu, '_upload_bitable_image_once', return_value='original-file') as upload:
            self.assertTrue(self.save(record).complete)
            upload.assert_called_once()
            self.assertEqual(upload.call_args.args[-1], original)
            self.assertNotEqual(upload.call_args.args[-1], path.read_bytes())

    def test_cover_link_retry_reuses_uploaded_bytes_and_the_original_row(self):
        path, record = self.managed_cover()
        writes = []
        def api(method, endpoint, token, **kwargs):
            if method == 'POST' and 'batch_update' in endpoint:
                row = kwargs['json']['records'][0]
                if '封面' in row['fields']:
                    writes.append((endpoint, row))
                    if len(writes) == 1:
                        raise feishu.FeishuApiError(1254000, '测试写表失败')
            return self.api(method, endpoint, token, **kwargs)
        with patch.object(feishu, '_api', side_effect=api), \
                patch.object(feishu, '_upload_bitable_image_once', return_value='original-file') as upload:
            first = self.save(record)
            self.assertEqual((first.row_success, first.attachment_failed), (1, 1))
            self.assertNotIn('封面', self.rows['rec1'])
            self.store = s.SaveStore(self.store.root)
            self.selection['operation_id'] = 'manual-retry'
            self.assertTrue(self.save(record).complete)
            self.assertTrue(self.save(record).complete)
            upload.assert_called_once()
            self.assertEqual(upload.call_args.args[-1], path.read_bytes())
            self.assertEqual(len(self.rows), 1)
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[0], writes[1])
            self.assertEqual(writes[1][1], {'record_id':'rec1', 'fields':{'封面':[{'file_token':'original-file'}]}})

    def test_reopened_dialog_links_the_original_even_if_local_cover_is_gone(self):
        path, record = self.managed_cover()
        with patch.object(feishu, '_upload_bitable_image_once', return_value='original-file') as upload:
            with patch.object(feishu, 'batch_update_records', side_effect=ValueError('写表中断')):
                self.assertEqual(self.save(record).attachment_failed, 1)
            path.unlink()
            self.selection['operation_id'] = 'reopened-dialog'
            self.assertTrue(self.save(record).complete)
            self.assertTrue(self.save(record).complete)
            upload.assert_called_once()
            self.assertEqual(self.rows['rec1']['封面'], [{'file_token':'original-file'}])

    def test_uncertain_cover_upload_is_not_replayed_and_invalid_files_never_reach_feishu(self):
        from src.core.collect import export
        path, record = self.managed_cover()
        lost = feishu.FeishuTransportError(retryable_not_sent=False, uncertain=True, message='回包中断')
        with patch.object(feishu, '_upload_bitable_image_once', side_effect=lost) as upload:
            self.assertEqual(self.save(record).attachment_failed, 1)
            result = self.save(record)
            self.assertEqual(result.attachment_failed, 1)
            self.assertIn('待核对', result.errors[0])
            upload.assert_called_once()
        self.selection['operation_id'] = 'another-save'
        with patch.object(feishu, 'upload_bitable_image') as upload:
            path.write_bytes(b'not a PNG')
            self.assertEqual(self.save(record).attachment_failed, 1)
            with path.open('wb') as stream:
                stream.truncate(export._BITABLE_COVER_MAX_BYTES + 1)
            with patch('src.core.collect.export.os.read', side_effect=AssertionError('不应读取超限封面')) as read:
                self.assertEqual(self.save(record).attachment_failed, 1)
                read.assert_not_called()
            upload.assert_not_called()

    def test_malformed_success_response_requires_confirmation_and_truncated_image_is_rejected(self):
        path, record = self.managed_cover()
        response = Mock(status_code=200)
        response.json.return_value = {'code':0, 'data':[{}]}
        with patch('requests.post', return_value=response) as send:
            for _ in range(2):
                result = self.save(record)
                self.assertEqual(result.attachment_failed, 1)
                self.assertIn('待核对', result.errors[0])
            self.assertEqual(send.call_count, 1)
            path.write_bytes(b'\x89PNG\r\n\x1a\n')
            self.selection['operation_id'] = 'new-attempt'
            self.assertEqual(self.save(record).attachment_failed, 1)
            self.assertEqual(send.call_count, 1)

    def test_cover_column_changes_during_upload_do_not_overwrite_another_cell(self):
        _, record = self.managed_cover()
        def uploaded(*args, **kwargs):
            self.rows['rec1']['封面'] = [{'file_token':'manual'}]
            s.table_fields.return_value = FIELDS + [field('cover','原始封面',17), field('other','封面',17)]
            return 'our-file'
        with patch.object(feishu, '_upload_bitable_image_once', side_effect=uploaded) as send:
            self.assertEqual(self.save(record).attachment_failed, 1)
            self.assertTrue(self.save(record).complete)
            self.assertEqual(self.rows['rec1']['封面'], [{'file_token':'manual'}])
            self.assertEqual(self.rows['rec1']['原始封面'], [{'file_token':'our-file'}])
            send.assert_called_once()

    def test_gateway_error_after_upload_cannot_be_replayed(self):
        _, record = self.managed_cover()
        response = Mock(status_code=502)
        response.json.return_value = {'code':502, 'msg':'gateway error'}
        with patch('requests.post', return_value=response) as send:
            for _ in range(2):
                self.assertIn('待核对', self.save(record).errors[0])
            send.assert_called_once()
            self.assertNotIn('封面', self.rows['rec1'])

    def test_stopping_after_image_read_or_while_waiting_for_upload_slot(self):
        from src.core.collect import export
        _, record = self.managed_cover()
        read = export.read_bitable_cover
        for stop_at in ('read', 'slot'):
            stopped = False
            def read_image(path):
                nonlocal stopped
                data = read(path)
                stopped = stop_at == 'read'
                return data
            def enter_slot(send):
                nonlocal stopped
                stopped = True
                return send()
            with patch.object(export, 'read_bitable_cover', side_effect=read_image), \
                    patch.object(feishu, '_bitable_media_request', side_effect=enter_slot), \
                    patch('requests.post') as post:
                result = s.save_records((record,), self.selection, store=self.store, cancelled=lambda:stopped)
                self.assertEqual(result.attachment_failed, 1)
                post.assert_not_called()
        with patch.object(feishu, '_upload_bitable_image_once', return_value='after-retry') as upload:
            self.assertTrue(self.save(record).complete)
            upload.assert_called_once()

    def test_recreated_column_with_same_name_gets_a_fresh_update_without_reupload(self):
        _, record = self.managed_cover()
        writes = []
        def api(method, endpoint, token, **kwargs):
            if endpoint in writes:
                return {'records':[{'record_id':'rec1'}]}
            reply = self.api(method, endpoint, token, **kwargs)
            if method == 'POST' and 'batch_update' in endpoint and '封面' in kwargs['json']['records'][0]['fields']:
                writes.append(endpoint)
                if len(writes) == 1:
                    raise feishu.FeishuTransportError(retryable_not_sent=False, uncertain=True, message='写表回包丢失')
            return reply
        with patch.object(feishu, '_api', side_effect=api), \
                patch.object(feishu, '_upload_bitable_image_once', return_value='original-file') as upload:
            self.assertEqual(self.save(record).attachment_failed, 1)
            del self.rows['rec1']['封面']
            fields = FIELDS + [field('new-cover-column', '封面', 17)]
            self.selection['field_map'] = m.suggest_mapping(fields)[0]
            with patch.object(s, 'table_fields', return_value=fields):
                retried = self.save(record)
                self.assertTrue(retried.complete, (retried.errors, writes))
            self.assertEqual(len(set(writes)), 2)
            upload.assert_called_once()
            self.assertEqual(self.rows['rec1']['封面'], [{'file_token':'original-file'}])

    def test_updates_preserve_manual_fields_and_missing_values(self):
        record=WorkArchiveRecord(source_id='local1',title='A',like_count=9)
        self.assertTrue(self.save(record).complete)
        self.rows['rec1'].update({'主题':'用户分析','收藏':88})
        self.selection['operation_id']='two'
        self.assertTrue(self.save(replace(record,like_count=12)).complete)
        self.assertEqual(len(self.rows),1);self.assertEqual(self.rows['rec1']['主题'],'用户分析');self.assertEqual(self.rows['rec1']['收藏'],88)

    def test_single_row_stop_during_lookup_preserves_existing_row_and_allows_retry(self):
        record = WorkArchiveRecord(source_id='local1', title='原文')
        self.assertTrue(self.save(record).complete)
        self.selection['operation_id'] = 'second'
        stopped = False
        self.calls.clear()
        changes = (replace(record, title='新版'), WorkArchiveRecord(source_id='local2', title='后续'))

        def stop_after_lookup(method, path, token, **kwargs):
            nonlocal stopped
            response = self.api(method, path, token, **kwargs)
            if method == 'GET' and path.endswith('/records/rec1'):
                stopped = True
            return response

        with patch.object(feishu, '_api', side_effect=stop_after_lookup):
            result = s.save_records(changes, self.selection, store=self.store, cancelled=lambda: stopped)
        self.assertEqual((result.row_success, result.row_failed, result.row_unconfirmed, result.row_cancelled),
                         (0, 0, 0, 2))
        self.assertEqual([method for method, _, _ in self.calls], ['GET'])
        self.assertEqual({key: row['视频名称'] for key, row in self.rows.items()}, {'rec1': '原文'})
        self.assertTrue(self.save(*changes).complete)
        self.assertEqual({key: row['视频名称'] for key, row in self.rows.items()}, {'rec1': '新版', 'rec2': '后续'})

    def test_single_row_stop_before_dispatch_cancels_copy_without_losing_original(self):
        record = WorkArchiveRecord(source_id='local1', title='原文')
        self.assertTrue(self.save(record).complete)
        self.selection.update(operation_id='copy', repeat_mode='copy')
        stopped = False
        write_receipt = self.store.write

        def stop_after_preparing_receipt(key, receipt):
            nonlocal stopped
            write_receipt(key, receipt)
            if receipt['state'] == 'pending':
                stopped = True

        self.calls.clear()
        with patch.object(self.store, 'write', side_effect=stop_after_preparing_receipt):
            result = s.save_records((record,), self.selection, store=self.store, cancelled=lambda: stopped)
        self.assertEqual(result.row_cancelled, 1)
        self.assertEqual(self.calls, [])
        self.selection.update(operation_id='update-after-stop', repeat_mode='update')
        self.assertTrue(self.save(replace(record, title='新版')).complete)
        self.assertEqual({key: row['视频名称'] for key, row in self.rows.items()}, {'rec1': '新版'})

    def test_single_row_stop_after_dispatch_keeps_an_uncertain_write_blocked(self):
        record = WorkArchiveRecord(source_id='local1', title='作品')
        stopped = False

        def lose_response_after_write(method, path, token, **kwargs):
            nonlocal stopped
            response = self.api(method, path, token, **kwargs)
            if 'batch_create?' in path:
                stopped = True
                raise feishu.FeishuTransportError(retryable_not_sent=False, uncertain=True)
            return response

        with patch.object(feishu, '_api', side_effect=lose_response_after_write):
            result = s.save_records((record,), self.selection, store=self.store, cancelled=lambda: stopped)
        self.assertEqual((result.row_unconfirmed, result.row_cancelled), (1, 0))
        self.calls.clear()
        self.assertEqual(self.save(record).row_unconfirmed, 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.rows), 1)
    def test_copy_creates_one_then_retry_does_not_duplicate(self):
        record=WorkArchiveRecord(source_id='local1',title='A')
        self.save(record);self.selection.update(operation_id='two',repeat_mode='copy')
        self.save(record);self.save(record)
        self.assertEqual(len(self.rows),2)
    def test_batch_partial_retry_only_unfinished_rows(self):
        records=[WorkArchiveRecord(source_id='a',title='A'),WorkArchiveRecord(source_id='b',title='B')]
        self.fail_title='B';result=self.save(*records)
        self.assertEqual((result.row_success,result.row_failed),(1,1))
        self.fail_title=None;result=self.save(*records)
        self.assertTrue(result.complete);self.assertEqual(len(self.rows),2)
        self.assertEqual(sum('batch_create' in p for _,p,_ in self.calls),3)
    def test_account_change_zero_write(self):
        self.selection['account_id']='OTHER'
        with self.assertRaises(ValueError):self.save(WorkArchiveRecord(title='A'))
        self.assertEqual(self.calls,[])
    def test_unknown_response_blocks_repeated_create(self):
        original=self.api
        def lost(method,path,token,**kw):
            result=original(method,path,token,**kw)
            if 'batch_create' in path:raise feishu.FeishuTransportError(retryable_not_sent=False,uncertain=True,message='超时')
            return result
        with patch.object(feishu,'_api',side_effect=lost):
            result=self.save(WorkArchiveRecord(source_id='a',title='A'))
        self.assertEqual(result.row_unconfirmed,1)
        result=self.save(WorkArchiveRecord(source_id='a',title='A'))
        self.assertEqual(result.row_unconfirmed,1);self.assertEqual(len(self.rows),1)
    def test_deleted_record_never_silently_recreated(self):
        record=WorkArchiveRecord(source_id='a',title='A');self.save(record);self.rows.clear()
        self.selection['operation_id']='two';result=self.save(record)
        self.assertEqual(result.row_failed,1);self.assertEqual(len(self.rows),0)
    def test_two_local_manuscripts_same_work_keep_separate_identity(self):
        self.save(WorkArchiveRecord(source_id='a',title='A',work_url='https://www.douyin.com/video/123456'),WorkArchiveRecord(source_id='b',title='B',work_url='https://www.douyin.com/video/123456'))
        self.assertEqual(len(self.rows),2)
    def test_all_rows_preflight_before_any_row_write(self):
        with self.assertRaises(ValueError):self.save(WorkArchiveRecord(title='A'),WorkArchiveRecord())
        self.assertEqual(self.calls,[])
    def test_cancel_empty_management_does_not_claim_created(self):
        with self.assertRaisesRegex(ValueError,'已停止'):
            s.save_records((),self.selection,store=self.store,cancelled=lambda:True)
        self.assertEqual(self.calls,[])

    def test_cancel_zero_write(self):
        result=s.save_records((WorkArchiveRecord(title='A'),),self.selection,store=self.store,cancelled=lambda:True)
        self.assertEqual(result.row_cancelled,1);self.assertEqual(self.calls,[])


class HomepageBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=s.SaveStore(Path(self.tmp.name)/'receipts')
        self.fields=[field('title','标题'),field('url','原作品链接',15),field('like','点赞',2)]
        self.target=dict(app_token='APP',table_id='TABLE',url='https://my.feishu.cn/base/APP',field_map=m.suggest_mapping(self.fields)[0])
        self.selection=dict(self.target,account_id='A',format='table',mode='new',template_id='research',repeat_mode='update',operation_id='op')
        self.records=tuple(WorkArchiveRecord(platform='douyin',work_id=str(i),work_url=f'https://example.com/{i}',title=str(i),like_count=i) for i in range(62))
        self.calls=[];self.remote={};self.fail=None;self.reverse=False;self.incomplete=False
        self.cancel=False
        for patcher in [patch.object(s,'account_info',return_value={'account_id':'A'}),patch.object(s,'table_fields',return_value=self.fields),patch.object(s,'_create_table',return_value=dict(self.target,_fresh=True)),patch.object(feishu,'_user_token',return_value='fake'),patch.object(feishu,'_api',side_effect=self.api)]:
            patcher.start();self.addCleanup(patcher.stop)
    def api(self,method,path,token,**kw):
        self.calls.append((method,path,kw))
        if path.endswith('/records/search'):
            wanted={x['value'][0] for x in kw['json']['filter']['conditions']}
            return {'items':[dict(record_id=k,fields=v) for k,v in self.remote.items() if v['原作品链接']['link'] in wanted]}
        if path.endswith('/records/batch_get'):
            return {'records':[dict(record_id=k,fields=self.remote[k]) for k in kw['json']['record_ids'] if k in self.remote]}
        if method=='GET':
            rid=path.rsplit('/',1)[-1]
            if rid not in self.remote:raise feishu.FeishuApiError(1254043,'记录不存在')
            return {'record':dict(record_id=rid,fields=self.remote[rid])}
        if self.fail:raise self.fail
        rows=[]
        for row in kw['json']['records']:
            rid=row.get('record_id') or 'r'+str(len(self.remote))
            self.remote.setdefault(rid,{}).update(row['fields'])
            rows.append(dict(record_id=rid,fields=dict(row['fields'])))
        if self.reverse:rows.reverse()
        if self.incomplete:rows=rows[:-1]
        return {'records':rows}
    def save(self,records=None):
        return s.save_records(records or self.records,self.selection,store=self.store,cancelled=lambda:self.cancel)
    def test_new_62_no_search_one_batch(self):
        result=self.save();self.assertTrue(result.complete)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(len(self.calls[0][2]['json']['records']),62)
    def test_reordered_batch_links_each_image_to_its_work_and_retries_only_the_failed_cell(self):
        from PIL import Image
        root = Path(self.tmp.name) / 'data'
        images = root / 'collection/covers/douyin'
        images.mkdir(parents=True)
        self.fields.append(field('cover', '封面', 17))
        self.target['field_map'].update(m.suggest_mapping(self.fields)[0])
        self.reverse = True
        records, uploads = [], {}
        for original, color in zip(self.records, ('red', 'blue')):
            path = images / (color + '.png')
            Image.new('RGB', (2, 2), color).save(path)
            uploads[path.read_bytes()] = color
            records.append(replace(original, cover_local_path='douyin/' + path.name))
        linked = []
        def api(method, endpoint, token, **kwargs):
            if 'batch_update?' in endpoint:
                row = kwargs['json']['records'][0]
                linked.append(row)
                if len(linked) == 2:
                    raise feishu.FeishuApiError(1254000, '模拟写表失败')
            return self.api(method, endpoint, token, **kwargs)
        with patch('src.core.models_manager.app_data_dir', return_value=root), \
                patch.object(feishu, '_upload_bitable_image_once', side_effect=lambda *args, **kwargs:uploads[args[-1]]) as upload, \
                patch.object(feishu, '_api', side_effect=api):
            self.assertEqual(self.save(records).attachment_failed, 1)
            self.assertTrue(self.save(records).complete)
            self.assertEqual(upload.call_count, 2)
            self.assertEqual(len(linked), 3)
            self.assertEqual(linked[1], linked[2])
            colors = {row['原作品链接']['link']:row['封面'][0]['file_token'] for row in self.remote.values()}
            self.assertEqual(colors, {records[0].work_url:'red', records[1].work_url:'blue'})
    def test_existing_bulk_search_updates_and_preserves_manual_cells(self):
        self.selection['mode']='existing'
        self.remote['old']={'原作品链接':{'link':self.records[0].work_url},'主题':'manual'}
        result=self.save();self.assertTrue(result.complete);self.assertEqual(result.updated,1)
        self.assertEqual(self.remote['old']['主题'],'manual');self.assertEqual(len(self.remote),62)
        self.assertEqual(sum(p.endswith('/records/search') for _,p,_ in self.calls),2)
        self.assertEqual(sum('batch_' in p for _,p,_ in self.calls),2)
    def test_reordered_create_response_maps_by_work_link(self):
        self.reverse=True;self.save()
        for record in self.records:
            receipt=self.store.read(s._receipt_key('A','APP/TABLE',record))
            self.assertEqual(self.remote[receipt['record_id']]['标题'],record.title)
    def test_missing_response_marks_whole_batch_uncertain_no_repeat(self):
        self.incomplete=True;result=self.save()
        self.assertEqual(result.row_unconfirmed,62);count=len(self.calls)
        self.save();self.assertEqual(len(self.calls),count)
    def test_definite_failure_can_retry(self):
        self.fail=feishu.FeishuApiError(1254000,'写入失败')
        self.assertEqual(self.save().row_failed,62)
        self.fail=None;self.assertTrue(self.save().complete);self.assertEqual(len(self.remote),62)
    def test_copy_retry_never_duplicates(self):
        self.selection['repeat_mode']='copy';self.save();self.save()
        self.assertEqual(len(self.remote),62)
    def test_resumed_new_target_must_search(self):
        with patch.object(s,'_create_table',return_value=self.target):self.save()
        self.assertEqual(sum(p.endswith('/records/search') for _,p,_ in self.calls),2)
    def test_duplicate_remote_work_not_overwritten(self):
        self.selection['mode']='existing'
        for rid in ['x','y']:self.remote[rid]={'原作品链接':{'link':self.records[0].work_url},'主题':'manual'}
        result=self.save();self.assertEqual(result.row_failed,1)
        self.assertEqual(self.remote['x']['主题'],'manual');self.assertNotIn('标题',self.remote['x'])
    def test_repeated_update_uses_batch_read_and_one_write(self):
        self.save();self.calls.clear();self.selection['operation_id']='two'
        result=self.save(tuple(replace(r,like_count=999) for r in self.records))
        self.assertTrue(result.complete);self.assertEqual(result.updated,62)
        self.assertEqual(len(self.calls),2)
    def test_deleted_saved_row_not_recreated(self):
        self.save();del self.remote['r0'];self.selection['operation_id']='two'
        result=self.save();self.assertEqual(result.row_failed,1);self.assertEqual(len(self.remote),61)
    def test_cancel_between_batches_preserves_completed(self):
        from src.core import feishu_save_batch as batch
        original=self.api
        def cancel(*a,**kw):
            result=original(*a,**kw)
            if 'batch_create' in a[1]:self.cancel=True
            return result
        with patch.object(batch,'BATCH_SIZE',30),patch.object(feishu,'_api',side_effect=cancel):result=self.save()
        self.assertEqual((result.row_success,result.row_cancelled),(30,32))
    def test_failed_second_batch_retry_does_not_repeat_first(self):
        from src.core import feishu_save_batch as batch
        original=self.api
        def fail(*a,**kw):
            if 'batch_create' in a[1] and len(self.remote)>=30:raise feishu.FeishuApiError(1254000,'失败')
            return original(*a,**kw)
        with patch.object(batch,'BATCH_SIZE',30),patch.object(feishu,'_api',side_effect=fail):result=self.save()
        self.assertEqual((result.row_success,result.row_failed),(30,32))
        self.assertTrue(self.save().complete);self.assertEqual(len(self.remote),62)
    def test_search_pagination_loop_stops_before_writes(self):
        self.selection['mode']='existing'
        with patch.object(feishu,'_api',return_value={'items':[],'has_more':True,'page_token':'same'}):
            with self.assertRaisesRegex(ValueError,'分页异常'):self.save()
        self.assertEqual(len(self.remote),0)
    def test_cancel_after_search_writes_nothing(self):
        self.selection['mode']='existing';original=self.api
        def cancel(*a,**kw):
            result=original(*a,**kw);self.cancel=True;return result
        with patch.object(feishu,'_api',side_effect=cancel):result=self.save()
        self.assertEqual(result.row_cancelled,62);self.assertEqual(len(self.remote),0)

    def test_stopped_batch_copy_keeps_saved_row_ids_for_the_next_update(self):
        records = self.records[:2]
        self.assertTrue(self.save(records).complete)
        self.selection.update(operation_id='copy', repeat_mode='copy', mode='existing')
        write_receipt = self.store.write

        def stop_after_preparing_receipt(key, receipt):
            write_receipt(key, receipt)
            if receipt['state'] == 'pending':
                self.cancel = True

        self.calls.clear()
        with patch.object(self.store, 'write', side_effect=stop_after_preparing_receipt):
            result = self.save(records)
        self.assertEqual(result.row_cancelled, 2)
        self.assertEqual(self.calls, [])

        # Another row now shares the source URL. The previous receipt still
        # identifies the exact row to update without adopting the manual copy.
        self.remote['manual'] = dict(self.remote['r0'], 标题='手动副本')
        self.cancel = False
        self.selection.update(operation_id='update-after-stop', repeat_mode='update')
        self.assertTrue(self.save(tuple(replace(record, like_count=999) for record in records)).complete)
        self.assertEqual({key: row['点赞'] for key, row in self.remote.items()}, {'r0': 999, 'r1': 999, 'manual': 0})


class DocumentTests(unittest.TestCase):
    def test_long_body_is_not_truncated_and_lists_headings_links(self):
        text='# 标题\n- 要点\n正文'+('甲'*10000)+'\n[链接](https://example.com)'
        blocks=docs.document_blocks(WorkArchiveRecord(transcript_text=text))
        self.assertEqual(blocks[0]['block_type'],3);self.assertEqual(blocks[1]['block_type'],12)
        content=''.join(el['text_run']['content'] for b in blocks for k,v in b.items() if isinstance(v,dict) for el in v.get('elements',[]))
        self.assertEqual(content.count('甲'),10000)
        self.assertEqual(blocks[-1]['text']['elements'][0]['text_run']['text_element_style']['link']['url'],'https://example.com')
    def test_no_transcript_no_blank_doc(self):
        with self.assertRaises(ValueError):docs.document_blocks(WorkArchiveRecord(title='A'))
    def test_remote_edits_are_zero_write(self):
        with tempfile.TemporaryDirectory() as root:
            store=s.SaveStore(Path(root)/'receipts');record=WorkArchiveRecord(source_id='local',title='A',transcript_text='正文')
            selection={'destination_kind':'drive','folder_token':'','operation_id':'next','repeat_mode':'update'}
            location=s.digest(['drive','',None,None]);key=s._receipt_key('ACCOUNT','doc:'+location,record)
            store.write(key,{'state':'done','doc_id':'DOC','url':'https://my.feishu.cn/docx/DOC','remote_hash':'old','operation_id':'old'})
            with patch.object(feishu,'_user_token',return_value='fake'),patch.object(docs,'snapshot',return_value=(3,[{'text':'用户修改'}])),patch.object(feishu,'_api') as api:
                with self.assertRaisesRegex(ValueError,'已被编辑'):docs._save_document(record,selection,'ACCOUNT',store,lambda:False)
                api.assert_not_called()



class SaveBoundaryTests(unittest.TestCase):
    setUp = SaveTests.setUp
    api = SaveTests.api
    save = SaveTests.save
    def test_new_table_invalid_row_does_not_create_base(self):
        self.selection.update(mode='new',template_id='topic')
        with patch.object(s,'_create_table') as create:
            with self.assertRaises(ValueError):self.save(WorkArchiveRecord())
            create.assert_not_called()
    def test_add_columns_invalid_row_does_not_change_schema(self):
        self.selection.update(add_fields=['description'],schema_fingerprint=m.schema_fingerprint(FIELDS))
        with self.assertRaises(ValueError):self.save(WorkArchiveRecord())
        self.assertEqual(self.calls,[])
    def test_not_sent_can_retry(self):
        record=WorkArchiveRecord(source_id='a',title='A')
        with patch.object(feishu,'_api',side_effect=feishu.FeishuTransportError(retryable_not_sent=True,uncertain=False,message='未发出')):
            self.assertEqual(self.save(record).row_failed,1)
        self.assertTrue(self.save(record).complete);self.assertEqual(len(self.rows),1)
    def test_cancelled_attachment_cannot_report_complete(self):
        fields=FIELDS+[field('media','音视频附件',17)]
        self.selection['field_map']=m.suggest_mapping(fields)[0]
        with patch.object(s,'table_fields',return_value=fields):
            result=s.save_records((WorkArchiveRecord(title='A',media_local_path='/fake/managed.mp4'),),self.selection,store=self.store,cancelled=lambda:bool(self.rows))
        self.assertEqual(result.row_success,1);self.assertEqual(result.attachment_failed,1);self.assertFalse(result.complete)
    def test_account_targets_roundtrip_separately(self):
        from src.config import _normalize_feishu_storage
        data={'feishu_table_targets':[dict(target_id='one',name='A',url='https://my.feishu.cn/base/A?table=T',account_id='first',field_map={'title':{'field_id':'f','type':1}}),dict(target_id='two',name='B',url='https://my.feishu.cn/base/A?table=T',account_id='second')]}
        _normalize_feishu_storage(data)
        self.assertEqual(len(data['feishu_table_targets']),2)
        self.assertEqual(data['feishu_table_targets'][0]['field_map']['title']['field_id'],'f')


class NewTableStopTests(unittest.TestCase):
    base_url = 'https://feishu.cn/base/APP'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = s.SaveStore(Path(temporary.name) / 'receipts')
        self.selection = dict(account_id='account', operation_id='new', mode='new',
                              format='table', template_id='topic', name='作品库')
        self.fields = {'primary': field('primary', '默认字段'), 'extra': field('extra', '默认列')}
        self.records = {'blank': {}}
        self.table_name = '数据表'
        self.view_name = '表格'
        self.writes = []
        self.stopped = False
        self.stop_after = ''
        self.fail_field = False
        for mock in (patch.object(s, 'account_info', return_value={'account_id':'account'}),
                     patch.object(feishu, '_user_token', return_value='offline'),
                     patch.object(feishu, '_api', side_effect=self.api)):
            mock.start()
            self.addCleanup(mock.stop)

    def api(self, method, path, token, **kwargs):
        path = path.split('?', 1)[0]
        body = kwargs.get('json', {})
        if method == 'GET':
            if path.endswith('/tables'):
                return {'items': [{'table_id': 'T', 'name': self.table_name}]}
            if path.endswith('/fields'):
                return {'items': list(self.fields.values())}
            if path.endswith('/records'):
                return {'items': [{'record_id': key, 'fields': value} for key, value in self.records.items()]}
            if path.endswith('/views'):
                return {'items': [{'view_id': 'V', 'view_name': self.view_name}]}
            self.fail(f'Unexpected read: {path}')

        self.assertFalse(self.stopped, f'Write dispatched after Stop: {method} {path}')
        label = path.rsplit('/', 1)[-1]
        self.writes.append((method, label))
        if label == self.stop_after:
            self.stopped = True
        if path == '/bitable/v1/apps':
            return {'app': {'app_token': 'APP', 'url': self.base_url}}
        if path == '/wiki/v2/spaces/SPACE/nodes':
            return {'node': {'obj_token': 'APP', 'node_token': 'NODE'}}
        if label == 'T':
            self.table_name = body['name']
        elif method == 'PUT':
            self.fields[label] = dict(body, field_id=label)
        elif method == 'DELETE':
            del self.fields[label]
        elif label == 'fields':
            new_id = f'added-{len(self.writes)}'
            self.fields[new_id] = dict(body, field_id=new_id)
            if self.fail_field:
                self.stopped = True
                raise feishu.FeishuTransportError(retryable_not_sent=False, uncertain=True, message='回执丢失')
            return {'field': self.fields[new_id]}
        elif label == 'batch_delete':
            for record_id in body['records']:
                del self.records[record_id]
        elif label == 'batch_create':
            self.records['work'] = body['records'][0]['fields']
            return {'records': [{'record_id': 'work'}]}
        elif label == 'V':
            self.view_name = body['view_name']
        else:
            self.fail(f'Unexpected write: {method} {path}')
        return {}

    def save(self, *records):
        return s.save_records(records, self.selection, store=self.store, cancelled=lambda: self.stopped)

    def continue_save(self, *records):
        self.stop_after = ''
        self.stopped = False
        return self.save(*records)

    def test_stop_after_base_creation_keeps_link_and_resumes_same_library(self):
        self.stop_after = 'apps'
        stopped = self.save()
        self.assertFalse(stopped.complete)
        self.assertTrue(stopped.setup_stopped)
        self.assertEqual(stopped.url, self.base_url)
        self.assertEqual(self.writes, [('POST', 'apps')])
        stopped_again = self.save()
        self.assertTrue(stopped_again.setup_stopped)
        self.assertEqual(stopped_again.url, self.base_url)
        self.assertEqual(self.writes, [('POST', 'apps')])
        self.assertTrue(self.continue_save().complete)
        self.assertEqual(self.writes.count(('POST', 'apps')), 1)

    def test_stop_before_creation_leaves_no_library_to_recover(self):
        self.stopped = True
        stopped = self.save()
        self.assertTrue(stopped.setup_stopped)
        self.assertFalse(stopped.complete)
        self.assertEqual(stopped.url, '')
        self.assertEqual(self.writes, [])
        self.assertTrue(self.continue_save().complete)
        self.assertEqual(self.writes.count(('POST', 'apps')), 1)

    def test_stop_in_wiki_preserves_the_knowledge_base_link(self):
        self.selection.update(destination_kind='wiki', space_id='SPACE', node_token='PARENT')
        self.stop_after = 'nodes'
        stopped = self.save()
        self.assertTrue(stopped.setup_stopped)
        self.assertEqual(stopped.url, 'https://feishu.cn/wiki/NODE')
        self.assertEqual(self.writes, [('POST', 'nodes')])
        self.assertTrue(self.continue_save().complete)
        self.assertEqual(self.writes.count(('POST', 'nodes')), 1)

    def test_stop_after_creation_leaves_selected_work_for_resume(self):
        self.stop_after = 'apps'
        work = WorkArchiveRecord(source_id='fixture', title='保留这条作品', transcript_text='正文')
        stopped = self.save(work)
        self.assertEqual((stopped.row_success, stopped.row_cancelled), (0, 1))
        self.assertNotIn('work', self.records)
        self.assertTrue(self.continue_save(work).complete)
        self.assertEqual(self.writes.count(('POST', 'batch_create')), 1)
        self.assertIn('保留这条作品', self.records['work'].values())

    def test_stop_after_column_preserves_completed_setup_steps(self):
        self.stop_after = 'fields'
        self.assertTrue(self.save().setup_stopped)
        original_id = next(key for key in self.fields if key.startswith('added-'))
        self.assertTrue(self.continue_save().complete)
        added_names = [value['field_name'] for value in self.fields.values()]
        self.assertEqual(len(added_names), len(set(added_names)))
        self.assertIn(original_id, self.fields)
        for request in (('POST', 'apps'), ('PATCH', 'T'), ('PUT', 'primary'), ('DELETE', 'extra')):
            self.assertEqual(self.writes.count(request), 1)

    def test_stop_after_blank_cleanup_does_not_rename_view_or_repeat_cleanup(self):
        self.stop_after = 'batch_delete'
        self.assertTrue(self.save().setup_stopped)
        self.assertNotIn(('PATCH', 'V'), self.writes)
        self.assertTrue(self.continue_save().complete)
        self.assertEqual(self.writes.count(('POST', 'batch_delete')), 1)

    def test_resume_does_not_overwrite_changes_made_in_feishu(self):
        self.stop_after = 'apps'
        self.assertTrue(self.save().setup_stopped)
        self.fields['extra']['field_name'] = '我自己加的内容'
        result = self.continue_save()
        self.assertTrue(result.setup_needs_review)
        self.assertEqual(result.url, self.base_url)
        self.assertEqual(self.writes, [('POST', 'apps')])

    def test_resume_does_not_remove_blank_rows_added_by_user(self):
        self.stop_after = 'fields'
        self.assertTrue(self.save().setup_stopped)
        self.records['user-blank'] = {}
        writes = self.writes.copy()
        result = self.continue_save()
        self.assertTrue(result.setup_needs_review)
        self.assertEqual(result.url, self.base_url)
        self.assertIn('user-blank', self.records)
        self.assertEqual(self.writes, writes)

    def test_uncertain_column_write_cannot_be_replayed_after_stop(self):
        self.fail_field = True
        stopped = self.save()
        self.assertTrue(stopped.setup_needs_review)
        self.assertFalse(stopped.complete)
        self.assertEqual(stopped.url, self.base_url)
        writes = self.writes.copy()
        with self.assertRaisesRegex(ValueError, '上次新建表格尚未确认'):
            self.continue_save()
        self.assertEqual(self.writes, writes)


class DocumentWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=s.SaveStore(Path(self.tmp.name)/'receipts');self.rows=[];self.rev=1;self.calls=[];self.title=''
        self.selection={'destination_kind':'drive','folder_token':'FOLDER','operation_id':'first','repeat_mode':'update','single_document':True,'name':'自定义文稿'}
        self.record=WorkArchiveRecord(source_id='entry',title='A',transcript_text='第一段\n第二段')
        for p in (patch.object(feishu,'_user_token',return_value='fake'),patch.object(feishu,'_api',side_effect=self.api)):
            p.start();self.addCleanup(p.stop)
    def api(self,method,path,token,**kw):
        self.calls.append((method,path,kw))
        if method=='POST' and path=='/docx/v1/documents':
            self.title=kw['json']['title']
            return {'document':{'document_id':'DOC','revision_id':self.rev}}
        if method=='GET' and path.endswith('/blocks'):return {'items':[{'block_id':'DOC','children':['b'+str(i) for i in range(len(self.rows))], 'page':{'elements':[{'text_run':{'content':self.title}}]}}]+self.rows}
        if method=='GET':return {'document':{'revision_id':self.rev}}
        self.assertEqual(kw['params']['document_revision_id'],self.rev)
        if method=='POST':self.rows.extend(kw['json']['children'])
        elif method=='DELETE':del self.rows[kw['json']['start_index']:kw['json']['end_index']]
        elif method=='PATCH':self.title=kw['json']['update_text_elements']['elements'][0]['text_run']['content']
        self.rev+=1;return {'document_revision_id':self.rev}
    def save(self,records=None):return docs.save_documents(records or (self.record,),self.selection,'ACCOUNT',self.store,lambda:False,lambda _:None)
    def test_create_folder_update_revision_and_retry(self):
        self.assertTrue(self.save().complete)
        self.assertEqual(self.calls[0][2]['json'],{'title':'自定义文稿','folder_token':'FOLDER'})
        self.assertTrue(self.save().complete)
        self.assertEqual(sum(p=='/docx/v1/documents' and m=='POST' for m,p,_ in self.calls),1)
        self.selection['operation_id']='second';self.record=replace(self.record,transcript_text='修改后正文')
        result=self.save();self.assertTrue(result.complete);self.assertEqual(result.updated,1)
        writes=[(m,p) for m,p,_ in self.calls if m!='GET']
        self.assertTrue(writes[-2][1].endswith('/children'));self.assertEqual(writes[-1][0],'DELETE')
        self.assertEqual(len(self.rows),1);self.assertEqual(self.rows[0]['text']['elements'][0]['text_run']['content'],'修改后正文')
    def test_partial_doc_has_link_and_stops_batch(self):
        original=self.api
        def lost(method,path,token,**kw):
            if path.endswith('/children'):raise feishu.FeishuTransportError(retryable_not_sent=False,uncertain=True,message='写入待确认')
            return original(method,path,token,**kw)
        with patch.object(feishu,'_api',side_effect=lost):result=self.save((self.record,replace(self.record,source_id='second')))
        self.assertEqual((result.row_unconfirmed,result.row_cancelled),(1,1));self.assertEqual(result.url,'https://feishu.cn/docx/DOC')
        count=len(self.calls);self.assertEqual(self.save().row_unconfirmed,1);self.assertEqual(len(self.calls),count)
    def test_rejected_creation_is_retryable(self):
        with patch.object(feishu,'_api',side_effect=feishu.FeishuApiError(999,'无权限')):self.assertEqual(self.save().row_failed,1)
        self.assertTrue(self.save().complete)
    def test_concurrent_edit_never_deletes_original(self):
        self.save();self.selection['operation_id']='second';self.record=replace(self.record,transcript_text='新正文')
        original=self.api
        def changed(method,path,token,**kw):
            if method=='POST' and path.endswith('/children'):raise feishu.FeishuApiError(1770035,'版本已变化')
            return original(method,path,token,**kw)
        with patch.object(feishu,'_api',side_effect=changed):result=self.save()
        self.assertEqual(result.row_unconfirmed,1);self.assertFalse(any(m=='DELETE' for m,_,_ in self.calls));self.assertEqual(len(self.rows),2)

    def test_update_applies_changed_name_and_retry_keeps_one_exact_document(self):
        self.record=replace(self.record,transcript_text='第一段\n\n第二段')
        self.assertTrue(self.save().complete)
        # The same operation ID must not hide a changed requested title.
        self.selection['name']='验收新名称 **保留字面符号**'
        result=self.save()
        self.assertTrue(result.complete);self.assertEqual(result.updated,1)
        self.assertEqual(self.title,self.selection['name'])
        self.assertEqual(len(self.rows),3)
        self.assertEqual(self.rows[1]['text']['elements'][0]['text_run']['content'],'')
        calls=len(self.calls);self.assertTrue(self.save().complete);self.assertEqual(len(self.calls),calls)
        self.assertEqual(sum(m=='POST' and p=='/docx/v1/documents' for m,p,_ in self.calls),1)

    def test_rejected_title_update_keeps_original_body_and_reports_unconfirmed(self):
        self.save();before=list(self.rows);self.calls.clear()
        self.selection.update(operation_id='renamed',name='新名称')
        original=self.api
        def rejected(method,path,token,**kw):
            if method=='PATCH':raise feishu.FeishuApiError(1770035,'版本已变化')
            return original(method,path,token,**kw)
        with patch.object(feishu,'_api',side_effect=rejected):result=self.save()
        self.assertFalse(result.complete);self.assertEqual(result.row_unconfirmed,1)
        self.assertEqual(self.rows,before);self.assertFalse(any(m in {'POST','DELETE'} for m,_,_ in self.calls))

    def test_success_response_without_actual_title_change_is_not_complete(self):
        self.save();self.selection.update(operation_id='renamed',name='新名称')
        original=self.api
        def ignored(method,path,token,**kw):
            if method=='PATCH':return {'document_revision_id':self.rev}
            return original(method,path,token,**kw)
        with patch.object(feishu,'_api',side_effect=ignored):result=self.save()
        self.assertFalse(result.complete);self.assertEqual(result.row_unconfirmed,1)

if __name__=='__main__':unittest.main()
