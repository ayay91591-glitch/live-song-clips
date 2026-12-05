"""Check reviewed lyric timing and share it between video and editable drafts."""
from math import isfinite

# These tolerances are for reviewed anchors, not automatic alignment of sung words.
DEFAULT_CAPTION_FADE = 0.5
EARLY = 0.05
LATE = 0.10
TAIL_CUT = 0.05
TAIL_HOLD = 0.32


def check_syllable_anchors(cue, name):
    """Check optional reviewed syllables independently of caption display times."""
    anchors = cue['syllables']
    if not isinstance(anchors, list) or not anchors:
        raise ValueError(f'{name}的逐字锚点应为非空列表。')
    previous_end = cue['vocal_start']
    characters = []
    for anchor in anchors:
        if not isinstance(anchor, dict):
            raise ValueError(f'{name}的逐字锚点须包含唱词和起止时间。')
        text = anchor.get('text', '')
        start, end = anchor.get('start'), anchor.get('end')
        if not isinstance(text, str) or len(text.strip()) != 1 or not text.strip().isalnum():
            raise ValueError(f'{name}的每条逐字锚点须对应一个字。')
        if not all(isinstance(t, (int, float)) and isfinite(t) for t in (start, end)):
            raise ValueError(f'{name}有无效的逐字时码。')
        if start < previous_end - 1e-6 or end <= start:
            raise ValueError(f'{name}的逐字锚点重叠或顺序有误。')
        characters.append(text)
        previous_end = end
    sung = ''.join(c for c in ''.join(characters) if c.isalnum())
    display = ''.join(c for c in cue['text'] if c.isalnum())
    if sung != display:
        raise ValueError(f'{name}显示的词组与逐字唱词不一致。')
    if (abs(anchors[0]['start'] - cue['vocal_start']) > 1e-6
            or abs(anchors[-1]['end'] - cue['vocal_end']) > 1e-6):
        raise ValueError(f'{name}的开口和收声须取自本组首尾的逐字锚点。')


def check_lyric_timing(song, label):
    cues = song.get('captions', [])
    for number, cue in enumerate(cues, 1):
        name = f'{label}第{number}句字幕'
        onset, release = cue.get('vocal_start'), cue.get('vocal_end')
        start, end = cue['start'], cue['end']
        if not all(isinstance(value, (int, float)) and isfinite(value)
                   for value in (onset, release)):
            raise ValueError(f'{name}缺少核对过的开口和收声时间。')
        if not 0 <= onset < release <= song['end'] - song['start'] + 1e-7:
            raise ValueError(f'{name}的开口或收声超出选段。')
        if not onset - EARLY - 1e-7 <= start <= onset + LATE + 1e-7:
            raise ValueError(f'{name}上屏与开口相差 {start-onset:+.2f} 秒。')
        if not release - TAIL_CUT - 1e-7 <= end <= release + TAIL_HOLD + 1e-7:
            raise ValueError(f'{name}退场与收声相差 {end-release:+.2f} 秒。')
        if 'syllables' in cue:
            check_syllable_anchors(cue, name)
        latin = cue.get('english', '')
        if latin and (not isinstance(latin, str) or len(latin.strip().splitlines()) != 1):
            raise ValueError(f'{name}英文应为同一乐句的单行译文。')


def reading_issues(songs):
    """Flag cues to review at normal speed, allowing intentional short sung phrases."""
    for song in songs:
        minimum = 0.30 if song.get('style') == 'redwhite' else 0.75
        for cue in song.get('captions', []):
            if 'vocal_start' not in cue:
                continue
            start, end = cue['start'], cue['end']
            duration = end - start
            chinese = sum(char.isalnum() for char in cue['text'])
            english = len(cue.get('english', '').strip())
            if duration < max(minimum, chinese / 9, english / 17):
                name = song.get('title') or '当前歌曲'
                yield f'{name} {start:.2f}–{end:.2f}秒，复核阅读时间，优先缩短英文或按乐句重排。'


def caption_events(song):
    """Give both languages one set of bounds, including an optional opening excerpt."""
    opening = song.get('opening')
    offset = round(opening['end'] - opening['start'], 9) if opening else 0
    cues = []
    for cue in song.get('captions', []):
        cues.append((cue, cue['start'] + offset, cue['end'] + offset))
        if opening:
            left = max(cue['start'], opening['start'])
            right = min(cue['end'], opening['end'])
            if left < right:
                cues.append((cue, left - opening['start'], right - opening['start']))
    return sorted(cues, key=lambda event: event[1])


def draft_caption_events(song, length, fps):
    """Project reviewed captions onto the same frames in creation and verification."""
    redwhite = song.get('style') == 'redwhite'
    for cue, start, end in caption_events(song):
        first, last = round(start * fps), round(end * fps)
        if last <= first:
            raise ValueError(f'歌词停留不足一帧：{cue["text"]}')
        if redwhite:
            if 'syllables' in cue and round(cue['start'] * fps) != round(cue['vocal_start'] * fps):
                raise ValueError(f'红白叠字须在首字起音最近的一帧出现：{cue["text"]}')
            if abs(cue['start'] - cue['vocal_start']) > 1 / fps + 1e-7:
                raise ValueError(f'红白叠字离开口超过一帧，请重查实际发音：{cue["text"]}')
        yield cue, first / fps, min(last / fps, length)


def fade_length(requested, duration):
    """Keep a readable hold even when a sung phrase is short."""
    return min(requested, duration * 0.4)


def eased_fade(progress):
    """Reveal promptly and hold legibility until near the end of the exit."""
    return 1 - (1 - min(1, max(0, progress))) ** 5
