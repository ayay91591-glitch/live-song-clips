#!/usr/bin/env python3
"""Build editable macOS Jianying drafts from a reviewed live-song edit list."""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from render_clips import PORTRAIT_SAFE_AREA as SAFE, probe, validate_coverage, validate_plan
from lyric_timing import (DEFAULT_CAPTION_FADE, draft_caption_events, eased_fade,
                          fade_length, reading_issues)
from serif_style import serif_text
from handwritten_style import handwritten_text, prepare_fonts as handwritten_fonts, apply_echo, CREAM

ROOT = Path.home() / 'Movies/JianyingPro/User Data/Projects/com.lveditor.draft'
APP = Path('/Applications/VideoFusion-macOS.app')
CN_FONT = Path('/System/Library/Fonts/Supplemental/Songti.ttc')
EN_FONT = Path('/System/Library/Fonts/Avenir Next.ttc')
WIDTH, HEIGHT = 1080, 1920


def uid():
    return str(uuid.uuid4()).upper()


def us(seconds):
    return round(seconds * 1_000_000)


def command(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()


class Codec:
    def __init__(self, scratch):
        self.binary = scratch / 'jianying-codec'
        env = dict(os.environ, CLANG_MODULE_CACHE_PATH=str(scratch / 'clang'))
        command('swiftc', Path(__file__).with_name('jianying_codec.swift'), '-o', self.binary, env=env)

    def load(self, path):
        data = path.read_bytes()
        if not data.lstrip().startswith(b'{'):
            data = command(self.binary, 'decode', input=data, stdout=subprocess.PIPE).stdout
        return json.loads(data)

    def encrypted(self, data):
        return command(self.binary, 'encode', input=json_bytes(data), stdout=subprocess.PIPE).stdout


def media_track(kind, name, segments):
    return {'id': uid(), 'type': kind, 'name': name, 'is_default_name': False,
            'segments': segments}


def segment(material, start, end, source_start=None, clip=None, volume=None, refs=()):
    data = {
        'id': uid(), 'material_id': material['id'], 'extra_material_refs': list(refs),
        'target_timerange': {'start': us(start), 'duration': us(end) - us(start)},
        'render_timerange': {}, 'source': 'segmentsourcenormal',
        'responsive_layout': {}, 'enable_adjust_mask': False,
    }
    if source_start is not None:
        data['source_timerange'] = {'start': us(source_start), 'duration': us(end) - us(start)}
    if clip is not None:
        data['clip'] = clip
        data['uniform_scale'] = {}
    if volume is not None:
        data['volume'] = volume
    return data


def transform(x=0, y=0, scale=1):
    return {'scale': {'x': scale, 'y': scale}, 'transform': {'x': x, 'y': y}, 'flip': {}}


def keyframes(property_type, points):
    return {'id': uid(), 'material_id': '', 'property_type': property_type,
            'keyframe_list': [{'id': uid(), 'time_offset': us(t),
                               'values': [value], 'left_control': {'x': 0.0, 'y': 0.0},
                               'right_control': {'x': 0.0, 'y': 0.0}}
                              for t, value in points]}


def fades(length, enter, leave):
    # Sample the same ease curve used by the MP4 renderer.
    points = [(enter * step / 5, eased_fade(step / 5)) for step in range(6)]
    points += [(length - leave * step / 5, eased_fade(step / 5))
               for step in range(5, -1, -1)]
    return [keyframes('KFTypeGlobalAlpha', points)]


def add_text_scale(item, points):
    item.setdefault('common_keyframes', []).append(keyframes('KFTypeScaleX', points))


class Timeline:
    def __init__(self, template):
        # Keep native schema defaults from a project saved by this installation.
        self.data = copy.deepcopy(template)
        self.data.update(id=uid(), canvas_config={'ratio': '9:16', 'width': WIDTH,
                         'height': HEIGHT}, tracks=[], keyframes={}, config={}, path='')
        self.materials = self.data['materials'] = {
            k: [] for k in template['materials']
        }
        for kind in ('videos', 'audios', 'texts', 'speeds', 'placeholder_infos',
                     'canvases', 'material_animations', 'sound_channel_mappings',
                     'realtime_denoises', 'material_colors', 'loudnesses',
                     'vocal_separations', 'beats', 'audio_fades'):
            self.materials.setdefault(kind, [])
        self.video_refs = self.refs({
            'speeds': {'type': 'speed'}, 'placeholder_infos': {'type': 'placeholder_info', 'meta_type': 'none'},
            'canvases': {'type': 'canvas_color'}, 'material_animations': {'type': 'sticker_animation'},
            'sound_channel_mappings': {'type': 'none'}, 'realtime_denoises': {'type': 'realtime_denoise'},
            'material_colors': {}, 'loudnesses': {}, 'vocal_separations': {'type': 'vocal_separation'},
        })
        self.audio_refs = self.refs({
            'speeds': {'type': 'speed'}, 'placeholder_infos': {'type': 'placeholder_info', 'meta_type': 'none'},
            'beats': {'type': 'beats'}, 'sound_channel_mappings': {'type': 'none'},
            'loudnesses': {}, 'vocal_separations': {'type': 'vocal_separation'},
        })

    def add(self, key, **data):
        data.setdefault('id', uid())
        self.materials[key].append(data)
        return data

    def refs(self, refs):
        return [self.add(key, **item)['id'] for key, item in refs.items()]

    def track(self, kind, name, segments):
        if not segments:
            return
        order = len(self.data['tracks'])
        for index, item in enumerate(segments):
            item['track_render_index'] = order
            if kind == 'text':
                item['render_index'] = 14000 + order * 100 + index
        self.data['tracks'].append(media_track(kind, name, segments))

    def text(self, text, start, end, x, y, size, color, font, bounds, fade=None, bold=False,
             background=None, shadow_alpha=.68):
        if not (SAFE[0] <= bounds[0] <= bounds[2] <= SAFE[2]
                and SAFE[1] <= bounds[1] <= bounds[3] <= SAFE[3]):
            raise ValueError(f'包装超出三平台共用安全框：{text}')
        rgb = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        shadow = {'content': {'solid': {'color': [0, 0, 0]}, 'render_type': 'solid'},
                  'alpha': shadow_alpha, 'diffuse': .045, 'distance': 2.5, 'angle': -45}
        style = {'range': [0, len(text.encode('utf-16-le')) // 2], 'size': size,
                 'font': {'path': str(font), 'id': ''}, 'bold': bold,
                 'fill': {'content': {'solid': {'color': rgb}, 'render_type': 'solid'}},
                 'shadows': [shadow] if shadow_alpha else []}
        content = json_bytes({'text': text, 'styles': [style]}).decode()
        material = self.add('texts', type='text', content=content, words={}, current_words={},
                            combo_info={}, layer_weight=1, font_size=size, font_path=str(font),
                            text_color='#'+color, initial_scale=1.0, check_flag=39,
                            has_shadow=bool(shadow_alpha), shadow_color='#000000', shadow_alpha=shadow_alpha,
                            shadow_distance=2.5, shadow_smoothing=.45, shadow_angle=-45.0,
                            shadow_point={'x': .64, 'y': -.64}, force_apply_line_max_width=True)
        if background:
            material.update(background_color='#'+background, background_alpha=1.0,
                            background_style=1, background_round_radius=0.0)
            material['check_flag'] |= 16
        item = segment(material, start, end, clip=transform(2*x-1, 1-2*y), refs=self.refs({
            'material_animations': {'type': 'sticker_animation'}
        }))
        if fade and end - start > sum(fade):
            item['common_keyframes'] = fades(end-start, *fade)
        return item


def font_path(preferred):
    if preferred.is_file():
        return preferred
    fallback = APP / 'Contents/Resources/Font/SystemFont/zh-hans.ttf'
    if fallback.is_file():
        return fallback
    raise ValueError('找不到剪映可用的文字字体。')


def serif_fonts(assets):
    # A TTC path alone selects face 0 in Jianying, even when Pillow used another face.
    from fontTools.ttLib import TTFont
    folder = assets / 'fonts'
    folder.mkdir()
    result = []
    for source, index, name in ((CN_FONT, 1, 'SongtiSC-Bold.ttf'),
                                (EN_FONT, 2, 'AvenirNext-DemiBold.ttf')):
        if not source.is_file():
            raise ValueError(f'留白宋体所需字体不存在：{source}')
        target = folder / name
        face = TTFont(source, fontNumber=index)
        try:
            face.save(target)
        finally:
            face.close()
        result.append(target)
    return result


def relocate_fonts(timeline, assets, target):
    for material in timeline.materials['texts']:
        path = Path(material['font_path'])
        if not path.is_relative_to(assets):
            continue
        final = str(target / 'materials' / path.relative_to(assets))
        material['font_path'] = final
        content = json.loads(material['content'])
        for style in content['styles']:
            style['font']['path'] = final
        material['content'] = json_bytes(content).decode()


def text_bounds(text, x, y, size, font, align='center'):
    # Native text size is proportional to the canvas. Allow room for glyphs and shadows.
    from PIL import ImageFont
    latin = text.isascii()
    pixels = round(size * (5.0 if latin else 6.5))
    font_index = 2 if font == EN_FONT else 1 if font == CN_FONT else 0
    face = ImageFont.truetype(str(font), pixels, index=font_index)
    lines = text.splitlines() or ['']
    width = (max(face.getlength(line) for line in lines) + 12) / WIDTH
    height = (pixels * 1.12 * len(lines) + 8) / HEIGHT
    if align == 'left':
        x += width / 2
    return x, (x-width/2, y-height/2, x+width/2, y+height/2)


def visual_segments(song, length, width, height):
    edits = sorted([(s, True) for s in song.get('reframes', [])]
                   + [(s, False) for s in song.get('cutaways', [])], key=lambda e:e[0]['start'])
    if song.get('opening'):
        opening = song['opening']
        lead = opening['end'] - opening['start']
        yield 0, lead, song['start'] + opening['start'], transform()
    else:
        lead = 0
    current = 0
    for shot, crop in edits:
        start, end = shot['start'], shot['end']
        if not 0 <= current <= start < end <= length + .000001:
            raise ValueError('镜头时间重叠或超出选段。')
        if current < start:
            yield current + lead, start + lead, song['start'] + current, transform()
        tr = transform()
        if crop:
            x, y, w, h = shot['crop']
            if not (0 <= x < x+w <= width and 0 <= y < y+h <= height):
                raise ValueError('景别裁切超出原画面。')
            if abs(w/width - h/height) > .01:
                raise ValueError('景别裁切需沿用原画幅比例。')
            scale = width / w
            tr = transform((1 - (2*x+w)/width) * scale, ((2*y+h)/height - 1) * scale, scale)
        yield start + lead, end + lead, song['start'] + start if crop else shot['source_start'], tr
        current = end
    if current < length:
        yield current + lead, length + lead, song['start'] + current, transform()


def audio(spec, source, target, audio_index):
    inputs = []
    filters = []
    for i, (start, length) in enumerate(spec):
        inputs += ['-ss', str(start), '-i', source]
        filters.append(f'[{i}:{audio_index}]aresample=first_pts=0,apad=whole_dur={length},'
                       f'atrim=duration={length},asetpts=PTS-STARTPTS[a{i}]')
    if len(spec) > 1:
        filters.append(''.join(f'[a{i}]' for i in range(len(spec))) +
                       f'concat=n={len(spec)}:v=0:a=1[out]')
        label = '[out]'
    else:
        label = '[a0]'
    command('ffmpeg', '-nostdin', '-v', 'error', *inputs, '-filter_complex',
            ';'.join(filters), '-map', label, '-c:a', 'pcm_s24le', target)


def build_song(song, source, video, cover, output, target, codec, template, dimensions, audio_index,
               native_template=None):
    width, height = dimensions
    body = round(song['end'] - song['start'], 6)
    lead = 0
    spec = [(song['start'], body)]
    if song.get('opening'):
        o = song['opening']
        lead = round(o['end'] - o['start'], 6)
        spec.insert(0, (song['start']+o['start'], lead))
    length = round(body + lead, 6)
    output.mkdir()
    assets = output / 'materials'
    assets.mkdir()
    # Use a hard link within the staging volume. Each finished project has its own usable media.
    try:
        os.link(video, assets / '原片.mp4')
    except OSError:
        shutil.copy2(video, assets / '原片.mp4')
    audio(spec, source, assets / '现场原声.wav', audio_index)
    command('ffmpeg', '-nostdin', '-v', 'error', '-ss', str(spec[0][0]), '-i', video,
            '-vf', 'scale=270:480', '-frames:v', '1', '-update', '1', cover)
    shutil.copy2(cover, output / 'draft_cover.jpg')
    timeline = Timeline(template)
    fps = timeline.data.get('fps', 30.0)
    frame = lambda value: round(value * fps) / fps
    timeline.data['duration'] = us(frame(length))
    material_duration = us(probe(source)[2])
    vm = timeline.add('videos', type='video', width=WIDTH, height=HEIGHT,
                      duration=material_duration, path=str(target / 'materials' / '原片.mp4'),
                      material_name='原片.mp4', material_id='', crop={}, check_flag=62978047,
                      stable={'time_range': {}}, matting={'path': ''}, video_algorithm={'path': ''})
    am = timeline.add('audios', type='extract_music', name='现场原声.wav', duration=us(length),
                      path=str(target / 'materials' / '现场原声.wav'), resource_id='',
                      local_material_id=uid(), similiar_music_info={})
    shots = [segment(vm, frame(s), frame(e), frame(ref), tr, 0.0, timeline.video_refs)
             for s, e, ref, tr in visual_segments(song, body, width, height)]
    timeline.track('video', '现场画面', shots)
    refs = list(timeline.audio_refs)
    fade_out = song.get('audio_fade_out', 0)
    if not 0 <= fade_out <= length:
        raise ValueError('原声淡出时长超出成片。')
    if fade_out:
        refs.append(timeline.add('audio_fades', type='audio_fade', fade_out_duration=us(fade_out))['id'])
    sound = segment(am, 0, frame(length), 0, volume=1.0, refs=refs)
    sound['source_timerange']['duration'] = us(length)
    timeline.track('audio', '现场原声', [sound])
    from pixel_heart import add_track, resolve_spec
    heart = resolve_spec(song)
    if heart:
        add_track(timeline, heart, frame(length), assets, target, frame)
    fonts = (serif_fonts(assets) if song.get('style') == 'serif' else
             handwritten_fonts(assets, EN_FONT) if song.get('style') == 'handwritten' else None)
    if song.get('style') == 'redwhite':
        from redwhite_style import prepare_font
        fonts = (prepare_font(assets, song.get('brush_font')), font_path(EN_FONT))
    add_text_tracks(timeline, song, frame(length), fonts=fonts)
    relocate_fonts(timeline, assets, target)
    write_project(timeline, output, target, song['title'], codec, native_template)


def lyric_text(cue, song, key):
    value = cue[key]
    if key != 'text':
        return value
    style = cue.get('style', song.get('style', 'white'))
    if style == 'serif':
        return serif_text(value)
    if style == 'handwritten':
        return handwritten_text(value)
    return value.strip() if style == 'redwhite' else value


def add_text_tracks(timeline, song, length, fonts=None):
    cn, en = fonts or (font_path(CN_FONT), font_path(EN_FONT))

    def text(value, start, end, x, y, size, color, font, fade=None, bold=False, align='center',
             background=None, shadow_alpha=.68):
        x, bounds = text_bounds(value, x, y, size, font, align)
        if bounds[0] < SAFE[0] or bounds[2] > SAFE[2]:
            raise ValueError(f'文字超出安全框宽度，请按乐句拆行并重新排版：{value}')
        return timeline.text(value, start, end, x, y, size, color, font, bounds, fade, bold,
                             background, shadow_alpha)

    fps = timeline.data.get('fps', 30.0)
    cues = list(draft_caption_events(song, length, fps))
    if song.get('style') == 'redwhite':
        from redwhite_style import add_captions
        add_captions(timeline, cues, cn, en, text, text_bounds, SAFE, add_text_scale)
        if not song.get('title_card'):
            return
        cues = []
    def lyric(cue, start, end, key, y, size, color, font):
        style_name = cue.get('style', song.get('style', 'white'))
        airy = style_name == 'serif'
        handwritten = style_name == 'handwritten'
        duration = fade_length(song.get('caption_fade', DEFAULT_CAPTION_FADE), end - start)
        value = lyric_text(cue, song, key)
        if airy:
            if key == 'text':
                y, size, color = .677, 9.2, 'FCF9F3'
            else:
                y, size, color = .716, 7.2, 'E8E4DD'
        if handwritten:
            if key == 'text':
                y, size, color = .677, 9.2, CREAM
            else:
                y, size, color = .718, 6.4, 'F5F0E8'
        if 'y' in cue:
            y = cue['y'] + (.039 if key == 'english' else 0)
        item = text(value, start, end, .47, y, size, color, font,
                    fade=(duration, duration) if duration else None, bold=not (airy or handwritten),
                    shadow_alpha=0 if handwritten else .48 if airy else .68)
        return apply_echo(timeline, item) if handwritten and key == 'text' else item

    timeline.track('text', '中文字幕', [lyric(c, s, e, 'text', .683, 13, 'FCF9F3', cn)
                                      for c, s, e in cues])
    timeline.track('text', '英文字幕', [lyric(c, s, e, 'english', .722, 8.5, 'F5E9D7', en)
                                      for c, s, e in cues if c.get('english')])
    card = song.get('title_card')
    if card:
        a, b = card.get('start', 0), card['end']
        if not 0 <= a < b <= length:
            raise ValueError('片头时间超出成片。')
        a, b = round(a*fps)/fps, min(round(b*fps)/fps, length)
        if song.get('style') == 'handwritten':
            sans = font_path(APP / 'Contents/Resources/Font/SystemFont/zh-hans.ttf')
            labels = card.get('context_lines', [])
            if len(labels) > 1:
                raise ValueError('暖双色手写的情境提示使用一行短文案。')
            if labels:
                timeline.track('text', '片头 · 情境提示', [text(
                    labels[0], a, b, .47, .173, 6.0, 'F5F0E8', sans,
                    fade=(.5, .5), shadow_alpha=.35)])
            if card.get('title'):
                item = text('《'+card['title']+'》', a, b, .47, .270, 19.0, CREAM, cn,
                            fade=(.5, .5), shadow_alpha=0)
                timeline.track('text', '片头 · 歌名', [apply_echo(timeline, item)])
            byline = ' · '.join(card[key] for key in ('venue', 'descriptor') if card.get(key))
            if byline:
                timeline.track('text', '片头 · 现场标识', [text(
                    byline, a, b, .47, .337, 5.7, 'F5F0E8', sans,
                    fade=(.5, .5), shadow_alpha=.35)])
            return
        if song.get('style') == 'serif':
            sans = font_path(APP / 'Contents/Resources/Font/SystemFont/zh-hans.ttf')
            labels = card.get('context_lines', [])
            if len(labels) > 2:
                raise ValueError('留白宋体的情绪标签最多两行。')
            for i, value in enumerate(labels):
                timeline.track('text', f'片头 · 情绪标签{i+1}', [text(
                    value, a, b, .47, .173 + i*.039, 6.0, '181817', sans,
                    fade=(.19, .5), background='F1EEE8', shadow_alpha=0)])
            if card.get('title'):
                timeline.track('text', '片头 · 歌名', [text(
                    '《'+card['title']+'》', a, b, .47, .286, 18.0, 'FCF9F3', cn,
                    fade=(.19, .5), bold=not bool(fonts), shadow_alpha=.48)])
            byline = ' · '.join(card[key] for key in ('venue', 'descriptor') if card.get(key))
            if byline:
                timeline.track('text', '片头 · 现场标识', [text(
                    byline, a, b, .47, .337, 5.7, 'E8E4DD', sans,
                    fade=(.19, .5), shadow_alpha=.48)])
            return
        title_align = {'fade': (.19, .37), 'align': 'left'}
        for key, label, y, size, style in [
            ('venue', '片头 · 店名', .180, 8.5, 'DBB184'),
            ('title', '片头 · 歌名', .240, 27, 'FFF2DA'),
            ('descriptor', '片头 · 现场标识', .298, 6.5, 'FFF2DA'),
        ]:
            if card.get(key):
                timeline.track('text', label, [text(card[key], a, b, .115, y, size, style, cn,
                                                    bold=True, **title_align)])


def copy_native_shell(source, output, track_dir, codec):
    """Reuse native attachments without old timelines, media, history or locks."""
    native = codec.load(source / 'draft_info.json')
    source_track = source / 'Timelines' / native['id']
    files = ('draft.extra', 'draft_agency_config.json', 'attachment_pc_common.json',
             'attachment_editing.json', 'performance_opt_info.json', 'draft_biz_config.json')
    folders = ('draft_settings', 'Resources', 'common_attachment', 'matting', 'qr_upload',
               'subdraft', 'adjust_mask', 'smart_crop')
    for src, dest in ((source, output), (source_track, track_dir)):
        if not src.is_dir():
            continue
        for name in files:
            if (src / name).is_file():
                shutil.copy2(src / name, dest / name)
        for name in folders:
            if (src / name).is_dir():
                shutil.copytree(src / name, dest / name, dirs_exist_ok=True)
        initial = src / 'template.tmp'
        if initial.is_file() and not codec.load(initial).get('tracks'):
            shutil.copy2(initial, dest / initial.name)
        mapping = dest / 'common_attachment/attachment_id_mapping.json'
        if mapping.is_file():
            data = json.loads(mapping.read_bytes())
            data['id_mapping'].update(mapping=[], next_index=1000)
            mapping.write_bytes(json_bytes(data))
    virtual = source / 'draft_virtual_store.json'
    if virtual.is_file():
        data = json.loads(virtual.read_bytes())
        data['draft_materials'] = []
        for store in data.get('draft_virtual_store', []):
            if store.get('type') in (1, 2):
                store['value'] = []
        (output / virtual.name).write_bytes(json_bytes(data))
    return source_track


def write_project(timeline, output, target, name, codec, native_template=None):
    if native_template is None:
        raise ValueError('请传入当前剪映保存的完整本机工程目录，不能只写最小时间线。')
    now = time.time_ns() // 1000
    timeline_id = timeline.data['id']
    track_dir = output / 'Timelines' / timeline_id
    track_dir.mkdir(parents=True)
    reference_track = copy_native_shell(native_template, output, track_dir, codec)
    encrypted = codec.encrypted(timeline.data)
    for folder, reference in ((output, native_template), (track_dir, reference_track)):
        for filename in ('draft_info.json', 'draft_info.json.bak', 'template-2.tmp'):
            (folder / filename).write_bytes(encrypted)
        reference_template = reference / 'template.json'
        if reference_template.is_file():
            native_json = reference_template.read_bytes().lstrip().startswith(b'{')
            (folder / 'template.json').write_bytes(json_bytes(timeline.data) if native_json else encrypted)
    shutil.copy2(output / 'draft_cover.jpg', track_dir / 'draft_cover.jpg')
    native_project = json.loads((native_template / 'Timelines/project.json').read_bytes())
    project = {
        'id': uid(), 'version': 0, 'create_time': now, 'update_time': now,
        'main_timeline_id': timeline_id,
        'config': native_project['config'],
        'timelines': [{'id': timeline_id, 'name': '时间线01',
                       'create_time': now, 'update_time': now, 'is_marked_delete': False}],
    }
    for filename in ('project.json', 'project.json.bak'):
        (output / 'Timelines' / filename).write_bytes(json_bytes(project))
    layout = {'activeTimeline': timeline_id, 'dockItems': [{'dockIndex': 0, 'ratio': 1,
              'timelineIds': [timeline_id], 'timelineNames': ['时间线01']}], 'layoutOrientation': 1}
    (output / 'timeline_layout.json').write_bytes(json_bytes(layout))
    metadata = codec.load(native_template / 'draft_meta_info.json')
    # The version used for the draft list can differ from the timeline version.
    draft_version = metadata.get('draft_new_version') or timeline.data.get('new_version', '')
    for key in list(metadata):
        if key.startswith(('tm_draft_cloud_', 'draft_cloud_', 'cloud_draft_', 'cloud_package_')):
            # Keep native field types, but never reuse the template's cloud identity.
            value = metadata[key]
            metadata[key] = type(value)() if value is not None else None
    metadata.update({
        'draft_id': uid(), 'draft_name': name, 'draft_fold_path': str(target),
        'draft_root_path': str(target.parent), 'draft_cover': 'draft_cover.jpg',
        'draft_new_version': draft_version, 'draft_type': '',
        'tm_duration': timeline.data['duration'], 'tm_draft_create': now, 'tm_draft_modified': now,
        'tm_draft_removed': 0, 'cloud_draft_sync': False,
        'draft_materials': [{**group, 'value': []} for group in metadata.get('draft_materials', [])],
        'draft_materials_copied_info': [], 'draft_segment_extra_info': [],
        'draft_timeline_materials_size_': sum(p.stat().st_size for p in (output / 'materials').rglob('*')
                                              if p.is_file()),
    })
    (output / 'draft_meta_info.json').write_bytes(codec.encrypted(metadata))
    if codec.load(output / 'draft_info.json') != timeline.data:
        raise ValueError('剪映草稿回读不一致。')


def get_template(codec, template, root):
    paths = [template] if template else sorted(root.glob('*/draft_info.json'),
                                               key=lambda p:p.stat().st_mtime, reverse=True)
    for path in paths:
        if path.is_dir():
            path = path / 'draft_info.json'
        try:
            data = codec.load(path)
        except (OSError, ValueError, subprocess.CalledProcessError):
            if template:
                raise
            continue
        if data.get('version') and isinstance(data.get('materials'), dict):
            required = ('draft_meta_info.json', 'Timelines/project.json', 'timeline_layout.json',
                        'draft.extra', f'Timelines/{data.get("id", "")}/draft_info.json')
            if not all((path.parent / name).is_file() for name in required):
                continue
            return data, path.parent
    raise ValueError('请先在剪映中保存一个本机草稿，作为工程格式模板。')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('output', type=Path, help='工程及素材的保存位置')
    parser.add_argument('--template', type=Path, help='使用指定的本机草稿作为格式模板')
    parser.add_argument('--draft-root', type=Path, default=ROOT)
    parser.add_argument('--stage-for', type=Path, help='将草稿暂存到 output，但写入此最终草稿目录的素材路径')
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    root = args.draft_root.expanduser().resolve()
    destination = args.output.resolve()
    final_root = args.stage_for.resolve() if args.stage_for else destination
    plan = json.loads(args.plan.read_text(encoding='utf-8-sig'))
    song_list = plan['songs']
    width, height, duration, vi, ai, container = probe(source)
    validate_plan(song_list, duration, plan.get('coverage'))
    from pixel_heart import resolve_spec
    for song in song_list:
        resolve_spec(song)
    if 'coverage' in plan:
        validate_coverage(plan['coverage'], song_list, duration)
    for issue in reading_issues(song_list):
        print(f"字幕待复核：{issue}", file=sys.stderr)
    if abs(width/height - WIDTH/HEIGHT) > .02:
        raise ValueError('先按9:16竖屏确定构图，剪映导出器接收已对齐的竖屏原片。')
    names = [s['title'] for s in song_list]
    if len(names) != len(set(names)) or any(not n.strip() or Path(n).name != n or n in {'.','..'} for n in names):
        raise ValueError('每首歌的草稿名称必须唯一，且不能包含路径。')
    destination.mkdir(parents=True, exist_ok=True)
    for title in names:
        if (destination / title).exists() or (final_root / title).exists():
            raise ValueError(f'已有同名草稿，请改用新名称：{title}')
    with tempfile.TemporaryDirectory(prefix='jianying-', dir=destination) as temp:
        work = Path(temp)
        codec = Codec(work)
        template, native_template = get_template(codec, args.template, root)
        if container == 'mpegts':
            indexed = work / 'indexed.mp4'
            command('ffmpeg', '-nostdin', '-v', 'error', '-i', source, '-map', f'0:{vi}',
                    '-map', f'0:{ai}', '-c', 'copy', indexed)
            source, vi, ai = indexed, 0, 1
        video = work / '原片.mp4'
        # Normalize to the draft canvas once, without joining any frames or mixing audio.
        command('ffmpeg', '-nostdin', '-v', 'error', '-i', source, '-map', f'0:{vi}', '-an',
                '-vf', f'scale={WIDTH}:{HEIGHT}:flags=lanczos,setsar=1', '-fps_mode', 'passthrough',
                '-c:v', 'libx264', '-preset', 'fast', '-crf', '17', '-pix_fmt', 'yuv420p',
                '-movflags', '+faststart', video)
        for index, song in enumerate(song_list):
            title = song['title']
            build_song(song, source, video, work / f'cover-{index}.jpg', work / title, final_root / title,
                       codec, template, (width,height), ai, native_template)
        for title in names:
            if (destination / title).exists():
                raise ValueError(f'已有同名草稿：{title}')
            (work / title).rename(destination / title)
            print(destination / title, flush=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f'生成剪映草稿失败：{error}')
