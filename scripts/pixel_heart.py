"""Reuse the approved scanline heart as an editable motion or still overlay."""
import json
import math
from pathlib import Path
import shutil
import subprocess
from PIL import Image


def resolve_spec(song):
    spec = song.get('pixel_heart')
    if spec is False:
        return None
    if spec is None and song.get('style') != 'handwritten':
        return None
    if not isinstance(spec, dict) or not spec:
        raise ValueError('暖双色手写默认使用原形闪动爱心；请由AI在pixel_heart填写start/end、x/y和width，按首组唱段与构图确定。')
    return {'mode': 'motion', **spec}


def add_track(timeline, spec, length, assets, target, frame):
    from export_jianying import SAFE, WIDTH, HEIGHT, segment, transform
    values = [spec[k] for k in ('start', 'end', 'x', 'y', 'width')]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for v in values):
        raise ValueError('像素心的位置、尺寸和时间须为有限数字。')
    start, end, x, y, width = values
    a, b = frame(start), min(frame(end), length)
    if not (0 <= start < end <= length + .000001 and width > 0):
        raise ValueError('像素心的时间或尺寸超出成片。')
    if b-a < 1:
        raise ValueError('像素心至少保留1秒，避免包装闪现。')
    mode = spec.get('mode', 'motion')
    source = spec.get('asset')
    if not source:
        raise ValueError('请在 pixel_heart.asset 指定自己的爱心素材，或设 pixel_heart 为 false。')
    if mode == 'motion':
        source = Path(source).expanduser().resolve(strict=True)
        metadata = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(source)]))
        streams = metadata['streams']
        video = next((item for item in streams if item['codec_type'] == 'video'), None)
        if video is None or any(item['codec_type'] == 'audio' for item in streams):
            raise ValueError('闪动爱心必须使用独立无声视频，不能混入参考音乐。')
        duration = round(float(video.get('duration') or metadata['format']['duration'])*1_000_000)
        if round((b-a)*1_000_000) > duration:
            raise ValueError('闪动素材短于包装时长；先制作并核对循环衔接，再通过asset引用，不能停帧撑长或缩短唱段。')
        w, h = video['width'], video['height']
        image_path = assets / ('参考原形心-动态' + source.suffix)
        kind = 'video'
    elif mode == 'static':
        source = Path(source).expanduser().resolve(strict=True)
        with Image.open(source) as image:
            if image.format != 'PNG':
                raise ValueError('静态图标素材须为PNG。')
            w, h = image.size
        image_path = assets / '参考原形心.png'
        kind, duration = 'photo', 10800000000
    else:
        raise ValueError('爱心mode只支持motion或static。')
    height = width * WIDTH * h/w / HEIGHT
    if not (SAFE[0] <= x-width/2 < x+width/2 <= SAFE[2]
            and SAFE[1] <= y-height/2 < y+height/2 <= SAFE[3]):
        raise ValueError('像素心超出三平台共用安全框。')
    shutil.copy2(source, image_path)
    material = timeline.add('videos', type=kind, width=w, height=h,
                            duration=duration, has_audio=False, category_name='local',
                            path=str(target / 'materials' / image_path.name),
                            material_name=image_path.name, material_id='', crop={},
                            check_flag=62978047, stable={'time_range': {}},
                            matting={'path': ''}, video_algorithm={'path': ''})
    item = segment(material, a, b, 0, transform(2*x-1, 1-2*y, width), 0,
                   timeline.video_refs)
    item['clip']['alpha'] = 1.0
    timeline.track('video', '包装 · 像素心', [item])
    print('原形闪动爱心已独立分轨。' if mode == 'motion' else '原形静态爱心已独立分轨。')
    print('请按手写参考在剪映中去除暗底，补齐并复核0.5秒淡入淡出。')
