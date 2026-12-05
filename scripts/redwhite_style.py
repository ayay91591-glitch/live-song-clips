"""Two editable brush-text layers on the same lyric cue."""
from pathlib import Path
import shutil

from fontTools.ttLib import TTFont

PAUSE = .18


def entrance_points(length, fps, accent):
    """Readable on the first frame, then ease into a stable size."""
    frames = min(round(length * fps) - 1, max(1, round(fps * (.17 if accent else .10))))
    if frames <= 1:
        return []
    excursion = .09 if accent else .035
    return [(index / fps, 1 - excursion * (1 - index / frames) ** 3)
            for index in range(frames + 1)]


def prepare_font(assets, source=None):
    if not source:
        raise ValueError('请在剪辑表 brush_font 中指定本机可用的毛笔字体。')
    source = Path(source).expanduser().resolve(strict=True)
    if source.suffix.lower() not in {'.ttf', '.otf'}:
        raise ValueError('红白叠字需要独立的TTF或OTF毛笔字体。')
    folder = assets / 'fonts'
    folder.mkdir(exist_ok=True)
    target = folder / source.name
    shutil.copy2(source, target)
    return target


def add_captions(timeline, cues, cn, en, text, text_bounds, safe, add_scale):
    rear, front, translations = [], [], []
    fps = timeline.data.get('fps', 30)
    x = .47
    max_width = 2 * min(x - safe[0], safe[2] - x)
    size = 39.0
    previous_end = None
    with TTFont(cn, lazy=True) as face:
        supported = face.getBestCmap()
    for cue, _, _ in cues:
        value = cue['text'].strip()
        missing = sorted({char for char in value if not char.isspace() and ord(char) not in supported})
        if missing:
            raise ValueError('红白叠字字体缺少字形，请提供完整的brush_font：' + ''.join(missing))
        _, bounds = text_bounds(value, x, cue.get('y', .50), size, cn)
        if bounds[2] - bounds[0] > max_width:
            size *= (max_width - .015) / (bounds[2] - bounds[0])

    for cue, start, end in cues:
        value, y = cue['text'].strip(), cue.get('y', .50)
        accent = previous_end is None or start - previous_end >= PAUSE
        points = entrance_points(end - start, fps, accent)
        rear.append(text(value, start, end, x, y, size, '6A0005', cn, shadow_alpha=0))
        front.append(text(value, start, end, x, y, size * .51, 'FFFFFF', cn, shadow_alpha=0))
        if points:
            add_scale(rear[-1], points)
            add_scale(front[-1], points)
        if cue.get('english'):
            translations.append(text(cue['english'], start, end, x, .70, 6.4,
                                     'FFFFFF', en, shadow_alpha=.48))
        previous_end = end

    timeline.track('text', '歌词 · 暗红底字', rear)
    timeline.track('text', '中文字幕', front)
    timeline.track('text', '英文字幕', translations)
