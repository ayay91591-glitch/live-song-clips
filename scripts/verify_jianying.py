#!/usr/bin/env python3
"""Check a staged or natively saved live-song draft before opening/exporting it."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from export_jianying import Codec, SAFE, lyric_text, text_bounds, us
from lyric_timing import check_lyric_timing, draft_caption_events

CHINESE = '中文字幕'
ENGLISH = '英文字幕'
REAR = '歌词 · 暗红底字'


def text_scale_motion(item):
    return {channel['property_type']: [
        (frame.get('time_offset', 0), frame['values'][0])
        for frame in channel['keyframe_list']]
        for channel in item.get('common_keyframes', [])
        if channel['property_type'] in {'KFTypeScaleX', 'KFTypeScaleY'}}


def verify_lyric_plan(plan, title, duration, fps, ranges, texts):
    songs = [song for song in plan['songs'] if song['title'] == title]
    if len(songs) != 1:
        raise ValueError(f'剪辑表中应有唯一的同名工程：{title}')
    song = songs[0]
    opening = song.get('opening')
    lead = opening['end'] - opening['start'] if opening else 0
    length = round((song['end'] - song['start'] + lead) * fps) / fps
    if abs(us(length) - duration) > 2:
        raise ValueError('已打开的工程时长与剪辑表不符。')
    check_lyric_timing(song, title)

    expected = {CHINESE: [], ENGLISH: [], REAR: []}
    for cue, start, end in draft_caption_events(song, length, fps):
        frames = (round(start * fps), round(end * fps))
        expected[CHINESE].append((lyric_text(cue, song, 'text'), frames))
        if cue.get('english'):
            expected[ENGLISH].append((lyric_text(cue, song, 'english'), frames))
    if song.get('style') == 'redwhite':
        expected[REAR] = expected[CHINESE]

    for name, wanted in expected.items():
        actual = [(text, (round(start * fps / 1e6), round(end * fps / 1e6)))
                  for text, (start, end) in zip(texts.get(name, []), ranges.get(name, []))]
        if len(actual) != len(wanted):
            raise ValueError(f'{name}应有{len(wanted)}组，实际{len(actual)}组。请检查是否打开了旧版。')
        for index, (found, planned) in enumerate(zip(actual, wanted), 1):
            if found != planned:
                raise ValueError(f'{name}第{index}组「{planned[0]}」的文字或进退帧与剪辑表不符。')


def verify(folder, codec, plan=None):
    data = codec.load(folder / 'draft_info.json')
    meta = codec.load(folder / 'draft_meta_info.json')
    project = json.loads((folder / 'Timelines/project.json').read_bytes())
    layout = json.loads((folder / 'timeline_layout.json').read_bytes())
    timeline_id = data['id']
    folders = [p.name for p in (folder / 'Timelines').iterdir() if p.is_dir()]
    if folders != [timeline_id] or project['main_timeline_id'] != timeline_id:
        raise ValueError('主时间线不一致或存在旧时间线目录；请将旧时间线备份到草稿外。')
    if [t['id'] for t in project['timelines']] != [timeline_id]:
        raise ValueError('工程索引含重复或失效时间线。')
    if layout['activeTimeline'] != timeline_id or [x for item in layout['dockItems']
                                                 for x in item['timelineIds']] != [timeline_id]:
        raise ValueError('编辑器布局与主时间线不一致。')
    if codec.load(folder / 'Timelines' / timeline_id / 'draft_info.json') != data:
        raise ValueError('根目录与主时间线内容不同；先在剪映保存后重试。')
    final = Path(meta['draft_fold_path'])

    def local_path(value):
        if value.startswith('##_draftpath_placeholder_'):
            suffix = re.split(r'_##[/\\]', value, maxsplit=1)
            if len(suffix) != 2:
                raise ValueError(f'未知剪映素材占位路径：{value}')
            return folder / suffix[1]
        path = Path(value)
        return folder / path.relative_to(final) if path.is_relative_to(final) else path

    for kind in ('videos', 'audios'):
        for item in data['materials'].get(kind, []):
            if not local_path(item['path']).is_file():
                raise ValueError(f'素材离线：{item["path"]}')
    fps = data.get('fps', 30)
    duration = data['duration']
    ranges = {}
    paired_lyrics = {}
    paired_motion = {}
    videos = {m['id']: m for m in data['materials'].get('videos', [])}
    texts = {m['id']: m for m in data['materials'].get('texts', [])}
    primary_tracks = {t['name']: t for t in data['tracks']
                      if t['name'] in ('现场画面', '现场原声')}
    if set(primary_tracks) != {'现场画面', '现场原声'}:
        raise ValueError('缺少现场主画面或连续原声轨道。')
    for track in data['tracks']:
        ends = []
        for segment in track['segments']:
            if track['type'] == 'text' and segment.get('visible') is False:
                raise ValueError(f'文字片段被禁用，请在剪映中启用：{track["name"]}')
            tr = segment['target_timerange']
            start = tr.get('start', 0)
            end = start + tr['duration']
            if not 0 <= start < end <= duration + 2:
                raise ValueError(f'片段超出成片：{track["name"]}')
            if any(abs(t - round(t * fps / 1e6) * 1e6 / fps) > 2 for t in (start, end)):
                raise ValueError(f'切点未对齐项目帧：{track["name"]}')
            ends.append((start, end))
        photos = (track['type'] == 'video' and track['segments'] and
                  all(videos[s['material_id']].get('type') == 'photo'
                      for s in track['segments']))
        overlay = track['type'] == 'video' and track['name'] not in primary_tracks
        if track['type'] == 'audio' or (track['type'] == 'video' and not overlay):
            if not ends or ends[0][0] != 0 or ends[-1][1] != duration:
                raise ValueError(f'音画未覆盖成片：{track["name"]}')
            if any(a[1] != b[0] for a, b in zip(ends, ends[1:])):
                raise ValueError(f'音画存在间隙或重叠：{track["name"]}')
        if photos and track['name'] in primary_tracks:
            raise ValueError('现场主画面不能被静态包装图层替代。')
        if overlay:
            for item in track['segments']:
                material = videos[item['material_id']]
                tr = item['clip'].get('transform', {})
                scale = item['clip'].get('scale', {})
                x, y = (tr.get('x', 0)+1)/2, (1-tr.get('y', 0))/2
                aspect = material['width']/material['height']
                fitted_width = min(1, aspect*1920/1080)
                fitted_height = min(1, 1080/aspect/1920)
                w, h = fitted_width*scale.get('x', 1), fitted_height*scale.get('y', 1)
                if not (SAFE[0] <= x-w/2 <= x+w/2 <= SAFE[2]
                        and SAFE[1] <= y-h/2 <= y+h/2 <= SAFE[3]):
                    raise ValueError(f'图标超出共用安全框：{track["name"]}')
        if track['name'] in (CHINESE, ENGLISH, REAR):
            if any(a[1] > b[0] for a, b in zip(ends, ends[1:])):
                raise ValueError(f'字幕重叠或未按时间排序：{track["name"]}')
            if plan is not None and track['name'] in ranges:
                raise ValueError(f'工程含有重复命名的歌词轨道：{track["name"]}')
            ranges[track['name']] = ends
            paired_lyrics[track['name']] = [json.loads(texts[s['material_id']]['content'])['text']
                                           for s in track['segments']]
        if track['name'] in (CHINESE, REAR):
            paired_motion[track['name']] = [text_scale_motion(s) for s in track['segments']]
    if ENGLISH in ranges and not set(ranges[ENGLISH]).issubset(ranges.get(CHINESE, [])):
        raise ValueError('中英文字幕没有同帧进退。')
    if REAR in ranges and (ranges[REAR] != ranges.get(CHINESE) or
                           paired_lyrics[REAR] != paired_lyrics.get(CHINESE)):
        raise ValueError('红白两层歌词的文字或时码不一致。')
    if REAR in ranges and paired_motion[REAR] != paired_motion.get(CHINESE):
        raise ValueError('红白两层歌词的落字动效未同步。')
    if plan is not None:
        verify_lyric_plan(plan, meta['draft_name'], duration, fps, ranges, paired_lyrics)
    positions = {s['material_id']: s for t in data['tracks'] if t['type'] == 'text'
                 for s in t['segments']}
    for material in data['materials'].get('texts', []):
        content = json.loads(material['content'])
        style = content['styles'][0]
        font = local_path(style['font']['path'])
        if not font.is_file():
            raise ValueError(f'字体离线：{font}')
        if material.get('background_color') and not material.get('check_flag', 0) & 16:
            raise ValueError('文字设了底色但没有启用剪映背景开关。')
        segment = positions[material['id']]
        transform = segment['clip'].get('transform', {})
        x, y = (transform.get('x', 0)+1)/2, (1-transform.get('y', 0))/2
        _, bounds = text_bounds(content['text'], x, y, style['size'], font)
        if REAR in ranges:
            scale = max((value for channel in text_scale_motion(segment).values()
                         for _, value in channel), default=1.0)
            scale = max(1.0, scale)
            bounds = (x + (bounds[0] - x) * scale, y + (bounds[1] - y) * scale,
                      x + (bounds[2] - x) * scale, y + (bounds[3] - y) * scale)
        if not (SAFE[0] <= bounds[0] <= bounds[2] <= SAFE[2]
                and SAFE[1] <= bounds[1] <= bounds[3] <= SAFE[3]):
            raise ValueError(f'文字超出共用安全框：{content["text"]}')
    report = {'duration': duration / 1e6, 'fps': fps, 'timeline_count': len(folders),
              'tracks': {t['name']: len(t['segments']) for t in data['tracks']},
              'assets_and_fonts_online': True, 'bilingual_ranges_match': True,
              'frame_boundaries_checked': True, 'safe_area_checked': True,
              'native_open_and_export_still_required': True}
    if plan is not None:
        report['lyrics_match_plan'] = True
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('draft', type=Path)
    parser.add_argument('--plan', type=Path, help='对照同名草稿的歌词文字、分组、进退时间和时长')
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding='utf-8-sig')) if args.plan else None
        with tempfile.TemporaryDirectory(prefix='jianying-verify-') as scratch:
            print(json.dumps(verify(args.draft.resolve(strict=True), Codec(Path(scratch)), plan),
                             ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f'草稿检查失败：{error}')
