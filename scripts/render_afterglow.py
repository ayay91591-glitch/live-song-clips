"""Render a 1080p guitar performance, using a verified, matching audio master."""
import argparse
import json
import math
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

LEFT, TOP, RIGHT, BOTTOM = 108, 269, 908, 1441
WIDTH, HEIGHT = RIGHT - LEFT, BOTTOM - TOP
CREAM = (254, 247, 232, 255)
GOLD = (231, 195, 130, 255)


def ease(value):
    x = min(1, max(0, value))
    return x * x * (3 - 2 * x)


def envelope(t, start, end, attack, release):
    return min(ease((t - start) / attack), ease((end - t) / release))


def lettering(text, font_path, size, max_width, color, stroke=0):
    """Return an ink-tight sprite with breathing space for a soft shadow."""
    minimum = min(size, 38)
    while size >= minimum:
        font = ImageFont.truetype(font_path, size)
        x0, y0, x1, y1 = font.getbbox(text, stroke_width=stroke)
        if x1 - x0 + 36 <= max_width:
            break
        size -= 1
    else:
        raise ValueError(f'请按乐句拆分过长的字幕：{text}')
    mask = Image.new('L', (x1 - x0 + 36, y1 - y0 + 40))
    ImageDraw.Draw(mask).text((18-x0, 16-y0), text, font=font, fill=255,
                              stroke_width=stroke, stroke_fill=255)
    shadow = Image.new('RGBA', mask.size)
    shadow_mask = Image.new('L', mask.size)
    shadow_mask.paste(mask, (0, 3))
    shadow.putalpha(shadow_mask.filter(ImageFilter.GaussianBlur(4)))
    ink = Image.new('RGBA', mask.size, color)
    ink.putalpha(mask)
    return Image.alpha_composite(shadow, ink)


def place(frame, sprite, x, y, opacity):
    if opacity <= 0:
        return
    if x < 0 or y < 0 or x+sprite.width > WIDTH or y+sprite.height > HEIGHT:
        raise ValueError('图层越出安全范围')
    if opacity < 1:
        sprite = sprite.copy()
        sprite.putalpha(sprite.getchannel('A').point(lambda a: round(a*opacity)))
    frame.alpha_composite(sprite, (x, y))


def line_sprite(length, amplitude=0):
    # Supersample so the fine line remains smooth through the last fraction of a pixel.
    scale, height = 3, 22
    im = Image.new('RGBA', (scale*(length+4), scale*height))
    points = []
    for x in range(length+1):
        phase = x/max(1, length)
        y = height/2 + amplitude*math.sin(math.pi*phase)*math.sin(2*math.pi*phase)
        points.append((scale*(x+2), round(scale*y)))
    ImageDraw.Draw(im).line(points, fill=GOLD, width=5)
    return im.resize((length+4, height), Image.Resampling.LANCZOS)


def render(args):
    cfg = json.loads(args.plan.read_text())
    cues = cfg['cues']
    fps, frames = int(cfg['fps']), int(cfg['frames'])
    duration = frames / fps
    p0, p1 = cfg['push']
    if not (0 < fps and frames > 0 and 0 <= p0 < p1 <= duration and
            1 <= cfg['zoom'] <= 1.3 and 0 < cfg['title_end'] <= duration and
            cues and cues[-1][0] <= cfg['ring'] <= cues[-1][1]):
        raise ValueError('检查时长、缓推、片头或末音时间')
    previous = 0
    for start, end, text in cues:
        if not (previous <= start < end <= duration and text.strip()):
            raise ValueError('字幕时间或文字无效')
        previous = end

    title = lettering(cfg['title'], args.serif, 110, 670, CREAM)
    venue = lettering(cfg['venue'], args.sans, 30, 580, GOLD)
    lyric = [lettering(q[2], args.sans if i != len(cues)-1 else args.serif,
                       51 if i != len(cues)-1 else 68, 735, CREAM, 1)
             for i, q in enumerate(cues)]
    blank = Image.new('RGBA', (WIDTH, HEIGHT))
    progress = f'clip((on/{fps}-{p0})/{p1-p0},0,1)'
    zoom = f'1+{cfg["zoom"]-1}*({progress})*({progress})*(3-2*({progress}))'
    graph = (
        f"[0:v]zoompan=z='{zoom}':x='(iw-iw/zoom)*0.50':"
        f"y='(ih-ih/zoom)*0.54':d=1:s=1080x1920:fps={fps},setsar=1[cam];"
        f"[cam][2:v]overlay=x={LEFT}:y={TOP}:shortest=1,"
        f"fade=t=out:st={duration-.42:.5f}:d=0.42,format=yuv420p[v]"
    )
    cmd = [args.ffmpeg, '-v', 'error', '-nostdin', '-n', '-i', str(args.picture),
           '-i', str(args.audio), '-f', 'rawvideo', '-pix_fmt', 'rgba',
           '-s', f'{WIDTH}x{HEIGHT}', '-r', str(fps), '-i', 'pipe:0',
           '-filter_complex', graph, '-map', '[v]', '-map', '1:a:0',
           '-c:v', args.encoder, '-b:v', '10M', '-color_primaries', 'bt709',
           '-color_trc', 'bt709', '-colorspace', 'bt709', '-c:a', 'copy',
           '-movflags', '+faststart', str(args.output)]
    if args.output.exists():
        raise FileExistsError(args.output)
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        try:
            for i in range(frames):
                t = i/fps
                frame = blank.copy()
                if t < cfg['title_end']:
                    op = envelope(t+.05, 0, cfg['title_end'], .38, .68)
                    place(frame, title, 22, 20, op)
                    place(frame, venue, 25, 182, op)
                    length = round(128 * ease((t+.05)/.72))
                    if length > 1:
                        place(frame, line_sprite(length), 42, 152, op*.95)
                for j, (start, end, _) in enumerate(cues):
                    if not start <= t < end:
                        continue
                    op = envelope(t+0.5/fps, start, end, min(.17,(end-start)/4),
                                  min(.29,(end-start)/4))
                    sprite = lyric[j]
                    center = 414
                    place(frame, sprite, center-sprite.width//2, 1064-sprite.height//2, op)
                    if j == len(cues)-1:
                        age = max(0, t-cfg['ring'])
                        amp = 5.7*math.exp(-3*age)*math.sin(2*math.pi*2.7*age)
                        length = round(118*ease((t-start)/.42))
                        if length > 1:
                            place(frame, line_sprite(length, amp), center-length//2-2, 1113, op*.89)
                proc.stdin.write(frame.tobytes())
        finally:
            proc.stdin.close()
        if proc.wait():
            raise RuntimeError('FFmpeg 未完成渲染')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ['picture', 'audio', 'plan', 'output']:
        parser.add_argument('--'+key, required=True, type=Path)
    for key in ['serif', 'sans']:
        parser.add_argument('--'+key, required=True)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument('--encoder', default='h264_videotoolbox')
    render(parser.parse_args())
