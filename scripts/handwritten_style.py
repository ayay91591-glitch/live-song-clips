"""Thin, cream-and-peach handwriting adapted from the duet reference."""
from pathlib import Path

CREAM = 'F6E8B5'
PEACH = 'DE938A'
OFFSET = 3


def handwritten_text(value):
    return '\n'.join(' '.join(line.strip()) for line in value.strip().splitlines())


def font_source():
    path = Path('/System/Library/Fonts/Supplemental/Xingkai.ttc')
    if path.is_file():
        return path
    matches = sorted(Path('/System/Library/AssetsV2').glob(
        'com_apple_MobileAsset_Font*/*/AssetData/Xingkai.ttc'))
    if matches:
        return matches[0]
    raise ValueError('暖双色手写需要本机Xingkai细体字体。')


def prepare_fonts(assets, english):
    from fontTools.ttLib import TTFont
    folder = assets / 'fonts'
    folder.mkdir()
    result = []
    for source, index, name in ((font_source(), 2, 'XingkaiSC-Light.ttf'),
                                (english, 2, 'AvenirNext-DemiBold.ttf')):
        target = folder / name
        face = TTFont(source, fontNumber=index)
        try:
            face.save(target)
        finally:
            face.close()
        result.append(target)
    return result


def apply_echo(timeline, segment):
    """Keep one editable text item, using its native hard colored shadow."""
    import json
    material = next(m for m in timeline.materials['texts'] if m['id'] == segment['material_id'])
    rgb = [int(PEACH[i:i+2], 16)/255 for i in (0, 2, 4)]
    content = json.loads(material['content'])
    for style in content['styles']:
        style['shadows'] = [{'content': {'solid': {'color': rgb}, 'render_type': 'solid'},
                             'alpha': 1.0, 'diffuse': 0.0, 'distance': OFFSET, 'angle': -45.0}]
    material['content'] = json.dumps(content, ensure_ascii=False, separators=(',', ':'))
    material.update(has_shadow=True, shadow_color='#'+PEACH, shadow_alpha=1.0,
                    shadow_distance=OFFSET, shadow_smoothing=0.0, shadow_angle=-45.0,
                    shadow_point={'x': .70710678, 'y': -.70710678})
    return segment
