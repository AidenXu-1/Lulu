"""Single-work comment snapshots for the packaged workspace CLI."""
import csv
import hashlib
import io
import json

from .. import library
from ..collect.comment_pages import CommentReadError, comment_rank_key
from ..collect.douyin_comments import collect_comments
from ..collect.browser_shell import detected_browsers
from .store import encode


def _snapshot_path(service, batch_id):
    path = service._path(batch_id).with_suffix('.comments')
    if path.is_symlink():
        raise ValueError('评论结果路径已变化')
    return path


def run_collection(service, batch, cancel):
    def progress(message):
        with service.lock:
            batch['message'] = message
            service._save(batch)

    halt = service.halts[batch['batch_id']]
    def roots_ready():
        with service.lock:
            batch['roots_ready'] = True
            service._save(batch)

    try:
        result = collect_comments(batch['source'], browser_path=detected_browsers()[0][1], progress=progress,
                                  cancelled=cancel.is_set, roots_ready=roots_ready,
                                  finish_replies=lambda: not batch['include_replies'] or halt.is_set())
    except (CommentReadError, InterruptedError) as exc:
        with service.lock:
            batch.update(state='cancelled' if cancel.is_set() else 'failed', message=str(exc))
            service._save(batch)
        return
    except Exception as exc:
        busy = getattr(exc, 'code', '') in {'profile_busy', 'profile_in_use', 'browser_port_busy'}
        with service.lock:
            batch.update(state='failed', message='抖音专用浏览器正在使用' if busy else '未能读取，请检查专用浏览器和抖音登录')
            service._save(batch)
        return

    rows = sorted(result['rows'], key=comment_rank_key)
    for rank, row in enumerate(rows, 1):
        row['rank'] = rank
        if not batch['include_replies']:
            row['thread'] = []
            row['thread_complete'] = None
    replies = 'not_requested'
    if batch['include_replies']:
        replies = 'complete' if result['repliesComplete'] else 'partial'
    with service.lock:
        service._same_library()
        if cancel.is_set():
            batch.update(state='cancelled', message='已取消采集')
        else:
            meta = dict(work_id=result['id'], title=result['title'], captured=result['captured'],
                        page_count=result['pageCount'], website_total=result.get('websiteTotal'),
                        root_count=len(rows), roots_complete=True,
                        reply_count=sum(len(r['thread']) for r in rows), reply_status=replies)
            if 'workPublishedAt' in result:
                meta['work_published_at'] = result['workPublishedAt']
            notice = result.get('replyNotice') if replies == 'partial' else None
            if notice:
                meta['reply_notice'] = notice
            payload = encode(dict(meta=meta, rows=rows))
            library._write_atomic_text(_snapshot_path(service, batch['batch_id']), payload)
            batch.update(state='partial' if replies == 'partial' else 'succeeded', summary=meta,
                         snapshot_sha256=hashlib.sha256(payload.encode()).hexdigest(),
                         message=notice or ('一级评论已读全，部分楼内回复未能读全' if replies == 'partial' else '采集完成'))
        service._save(batch)


def saved_capture(service, batch_id):
    with service.lock:
        batch = service._read(batch_id)
        if batch['kind'] != 'comments' or batch['state'] not in ('succeeded', 'partial'):
            raise ValueError('这项任务尚无可核对的评论结果')
        raw = _snapshot_path(service, batch_id).read_bytes()
        if hashlib.sha256(raw).hexdigest() != batch.get('snapshot_sha256'):
            raise ValueError('保存的评论结果发生变化，请重新采集')
        result = json.loads(raw)
    return batch['source'], result['meta'], result['rows']


def snapshot(service, batch_id):
    _, meta, rows = saved_capture(service, batch_id)
    return meta, rows


def rank_range(rows, start, end):
    if type(start) is not int or start < 1 or (end is not None and (type(end) is not int or end < start)):
        raise ValueError('请输入从 1 开始、首尾均包含的名次区间')
    return rows[start - 1:end]


def page(items, offset, limit):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('分页数量应在 1 到 200 之间')
    # Allow for JSON escaping and the native service envelope.
    size = 0
    visible = []
    for item in items[offset:offset + limit]:
        length = len(json.dumps(item))
        if length > 1024 * 1024:
            raise ValueError('单条内容超过显示长度，请使用文件导出')
        if size + length > 1024 * 1024:
            break
        visible.append(item)
        size += length
    return dict(items=visible, total=len(items), offset=offset, has_more=offset + len(visible) < len(items))


def selected_rows(rows, reply_status, root_ids, reply_ids, include_replies):
    if type(include_replies) is not bool:
        raise ValueError('请选择是否包含回复')
    for ids in (root_ids, reply_ids):
        if ids is not None and (not isinstance(ids, list) or any(type(i) is not str for i in ids)
                                or len(set(ids)) != len(ids)):
            raise ValueError('请提供本次范围内不重复的评论或回复编号')
    if reply_status == 'not_requested' and (include_replies or reply_ids):
        raise ValueError('本次未读取楼内回复')
    chosen = {r['id'] for r in rows} if root_ids is None else set(root_ids)
    wanted = set(reply_ids or ())
    if chosen.difference(r['id'] for r in rows) or wanted.difference(t['id'] for r in rows for t in r['thread']):
        raise ValueError('所选编号不在本次名次范围内')
    groups = []
    for root in rows:
        selected = root['id'] in chosen
        thread = [t for t in root['thread'] if (selected and include_replies) or t['id'] in wanted]
        if selected or thread:
            groups.append({**root, 'selected':selected, 'thread':thread})
    if not groups:
        raise ValueError('所选范围内没有可导出的评论或回复')
    return groups


def export_bytes(meta, groups, fmt, mixed):
    if fmt == 'json':
        items = []
        for row in groups:
            parent = {k:row[k] for k in ('rank','id')}
            if row['selected']:
                parent.update({k:row[k] for k in ('text','likes','kind','replies')})
            items.append({**parent, 'selected':row['selected'], 'thread':row['thread']})
        return encode({**meta, 'items':items}).encode()
    output = io.StringIO(newline='')
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    header = (['一级评论名次','层级','正文','点赞数','类型','平台标注回复数','一级评论编号','本条编号','直接回复的楼内编号']
              if mixed else ['名次','点赞数','一级评论内容','类型','平台标注回复数'])
    writer.writerow(header + ['作品编号','采集时间','一级评论读取情况','回复读取情况'])
    reply_state = {'complete':'已核齐','partial':'部分未核齐','not_requested':'未请求回复'}[meta['reply_status']]
    provenance = ["'" + meta['work_id'], meta['captured'], '已读到末页', reply_state]

    def cell(text):
        if text.startswith(('\t','\r','\n')) or text.lstrip().startswith(('=','+','-','@')):
            return "'" + text
        return text

    for row in groups:
        parent = "'" + row['id']
        if row['selected']:
            fields = ([row['rank'],'一级评论',cell(row['text']),row['likes'],row['kind'],row['replies'],parent,parent,'']
                            if mixed else [row['rank'],row['likes'],cell(row['text']),row['kind'],row['replies']])
            writer.writerow(fields + provenance)
        for reply in row['thread']:
            writer.writerow([row['rank'],'楼中楼回复',cell(reply['text']),reply['likes'],reply['kind'],'',parent,
                             "'" + reply['id'], "'" + reply['to'] if reply['to'] else ''] + provenance)
    return output.getvalue().encode('utf-8-sig')
