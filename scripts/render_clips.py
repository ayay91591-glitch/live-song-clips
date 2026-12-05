#!/usr/bin/env python3
"""Render a reviewed live-performance cut list with its original sound."""
import argparse
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from lyric_timing import (DEFAULT_CAPTION_FADE, caption_events, check_lyric_timing,
                          eased_fade, fade_length, reading_issues)
from serif_style import serif_text
from handwritten_style import handwritten_text, CREAM, PEACH, OFFSET

FONT_NAMES = {"white": ("Songti.ttc", 3), "serif": ("Songti.ttc", 1),
              "handwritten": ("Xingkai.ttc", 2)}
STYLES = set(FONT_NAMES) | {'redwhite'}
# Normalized left, top, right, bottom for the shared portrait layout.
PORTRAIT_SAFE_AREA = (0.10, 0.14, 0.84, 0.75)


def probe(source):
    metadata = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(source),
    ]))
    video = next((stream for stream in metadata["streams"]
                  if stream["codec_type"] == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    audio = next((stream for stream in metadata["streams"] if stream["codec_type"] == "audio"), None)
    if video is None or audio is None:
        raise ValueError("素材需要同时有画面和现场音轨。")
    width, height = video["width"], video["height"]
    rotation = next((data["rotation"] for data in video.get("side_data_list", [])
                     if "rotation" in data), 0)
    if abs(rotation) % 180 == 90:
        width, height = height, width
    container = metadata["format"]["format_name"]
    return width, height, float(metadata["format"]["duration"]), video["index"], audio["index"], container


def interval(item, limit, label):
    start, end = item["start"], item["end"]
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= limit + 1e-7):
        raise ValueError(f"{label}的时间无效，允许范围为0至{limit:g}秒。")
    return start, end


def validate_plan(songs, duration, coverage=None):
    if not isinstance(songs, list) or not songs:
        raise ValueError("剪辑表的 songs 至少需要一首歌。")
    for index, song in enumerate(songs, 1):
        fade = song.get("caption_fade", DEFAULT_CAPTION_FADE)
        if not isinstance(fade, (int, float)) or not math.isfinite(fade) or fade < 0:
            raise ValueError(f"第{index}首歌的字幕淡入淡出时间无效。")
        check_lyric_timing(song, f"第{index}首歌")
        start, end = interval(song, duration, f"第{index}首歌")
        fade_out = song.get('audio_fade_out', 0)
        if not isinstance(fade_out, (int, float)) or not math.isfinite(fade_out) or not 0 <= fade_out <= end-start:
            raise ValueError(f"第{index}首歌的原声淡出时长无效。")
        style = song.get("style", "white")
        if style not in STYLES:
            raise ValueError(f"未知字幕样式 {style}。")
        opening = song.get("opening")
        if opening is not None:
            first, last = interval(opening, end - start, f"第{index}首歌的高光")
            if first < 0.10 or last - first < 0.30:
                raise ValueError("原开头已可直接使用时省略 opening。额外高光至少0.3秒。")
        for key, label in (("captions", "字幕"), ("cutaways", "补镜头")):
            previous_end = 0
            for item in song.get(key, []):
                left, right = interval(item, end - start, label)
                if left < previous_end:
                    raise ValueError(f"第{index}首歌的{label}有重叠或时间未排序。")
                previous_end = right
                if key == "captions":
                    if not item["text"].strip() or len(item["text"].strip().splitlines()) > 2:
                        raise ValueError("每条字幕须有1至2行文字。")
                    allowed = {'redwhite'} if style == 'redwhite' else FONT_NAMES
                    if item.get("style", style) not in allowed:
                        raise ValueError(f"未知字幕样式 {item['style']}。")
                    if style == 'redwhite':
                        if not .42 <= item.get('y', .50) <= .62:
                            raise ValueError('红白叠字中心y应在0.42至0.62之间。')
                        value = item['text'].strip()
                        if len(value.splitlines()) != 1 or sum(c.isalnum() for c in value) > 4:
                            raise ValueError('红白叠字每次只显示一行短词，最多4字。请按实唱分组并校准开口。')
                    elif not .55 <= item.get('y', .70) <= PORTRAIT_SAFE_AREA[3]:
                        raise ValueError('字幕中心y须在0.55至0.75之间，文字边缘还需通过安全框检查。')
                else:
                    if item["kind"] not in {"audience", "venue"}:
                        raise ValueError("补镜头类型应为 audience 或 venue。")
                    source_start = item["source_start"]
                    performance = next((e for e in coverage or []
                                        if e.get('kind') == 'song' and e.get('song') == index), song)
                    if not performance['start'] <= source_start <= performance['end'] - (right - left) + 1e-7:
                        raise ValueError("补镜头须来自同一首歌，并覆盖整个替换时段。")
        previous = 0
        for item in sorted(song.get('reframes', []) + song.get('cutaways', []), key=lambda x:x['start']):
            left, right = interval(item, end-start, '景别或补镜')
            if left < previous:
                raise ValueError('景别与补镜时间不能重叠。')
            previous = right
        card = song.get('title_card')
        if card:
            if 'end' not in card:
                raise ValueError('片头须明确填写end，按第一组连续演唱的尾音确定，不能使用固定默认时长。')
            lead = opening['end'] - opening['start'] if opening else 0
            interval({'start': card.get('start', 0), 'end': card['end']},
                     end-start+lead, '片头')


def validate_render_features(songs):
    for song in songs:
        unsupported = [key for key in ('title_card', 'reframes', 'pixel_heart') if song.get(key)]
        if song.get('style') == 'redwhite':
            unsupported.append('红白叠字')
        if song.get('style') == 'handwritten' and song.get('pixel_heart') is not False and 'pixel_heart' not in unsupported:
            unsupported.append('暖双色手写默认闪动爱心')
        if any(cue.get('english') for cue in song.get('captions', [])):
            unsupported.append('英文字幕')
        if unsupported:
            raise ValueError('普通MP4脚本不支持' + '、'.join(unsupported) +
                             '；请用剪映草稿通道，不能忽略这些设置。')


def validate_coverage(coverage, songs, duration):
    """Check that every second is accounted for and each song appears in the edit list."""
    if not coverage:
        raise ValueError("整场盘点至少需要一条记录。")
    previous = 0
    expected_song = 1
    for entry in coverage:
        start, end = interval(entry, duration + 0.005, "整场盘点")
        if abs(start - previous) > 1e-6:
            raise ValueError(f"整场盘点在{previous:g}秒后有空档、重叠或未排序。")
        previous = end
        kind = entry["kind"]
        if kind == "song":
            if entry.get("song") != expected_song or expected_song > len(songs):
                raise ValueError("整场盘点中的歌曲须按剪辑表序号从1开始，各出现一次。")
            song = songs[expected_song - 1]
            if song.get("status") == "节选":
                if song["start"] < start - 1e-6 or song["end"] > end + 1e-6:
                    raise ValueError(f"第{expected_song}首的节选超出整场盘点中的原曲范围。")
            elif abs(start - song["start"]) > 1e-6 or abs(end - song["end"]) > 1e-6:
                raise ValueError(f"整场盘点第{expected_song}首的起止与剪辑表不一致。")
            expected_song += 1
        elif kind not in {"other", "review"} or not entry.get("note", "").strip():
            raise ValueError("其余时段标 other 或 review，并简述现场内容或疑点。")
    if expected_song != len(songs) + 1 or abs(previous - duration) > 0.005:
        raise ValueError("整场盘点须覆盖到原片末尾，并列全剪辑表中的歌曲。")


def resolve_font(style, args):
    explicit = getattr(args, f"{style}_font")
    index = getattr(args, f"{style}_index")
    name, default_index = FONT_NAMES[style]
    if explicit:
        return str(explicit.expanduser()), 0 if index is None else index
    matches = list(Path("/System/Library/Fonts/Supplemental").glob(name))
    if not matches:
        matches = sorted(Path("/System/Library/AssetsV2").glob(f"com_apple_MobileAsset_Font*/*/AssetData/{name}"))
    if not matches:
        raise ValueError(f"缺少 {name}。请用 --{style}-font 指定支持歌词文字的本机字体。")
    return str(matches[0]), default_index if index is None else index


def text_mask(text, font_spec, size, max_width, style):
    if style == "white":
        text = f"“{text}”"
    elif style == "serif":
        text = serif_text(text)
    elif style == 'handwritten':
        text = handwritten_text(text)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    while True:
        font = ImageFont.truetype(font_spec[0], size, index=font_spec[1])
        spacing = max(2, round(size * 0.19))
        left, top, right, bottom = draw.multiline_textbbox(
            (0, 0), text, font=font, spacing=spacing, align="center",
        )
        left, top = math.floor(left), math.floor(top)
        right, bottom = math.ceil(right), math.ceil(bottom)
        slant = round((bottom - top) * 0.14) if style == "white" else 0
        if right - left + slant <= max_width or size <= 8:
            break
        size = max(8, min(size - 1, int(size * max_width / (right - left + slant))))
    if right - left + slant > max_width:
        raise ValueError("字幕行太长，请拆成更短的乐句。")
    margin = max(5, round(size * 0.10))
    accent = 0
    mask = Image.new("L", (right - left + 2 * margin, bottom - top + 2 * margin + accent))
    ImageDraw.Draw(mask).multiline_text(
        (margin - left, margin - top), text, font=font, fill=255, spacing=spacing, align="center",
    )
    if slant:
        mask = mask.transform(
            (mask.width + slant, mask.height), Image.Transform.AFFINE,
            (1, 0.14, -slant, 0, 1, 0), resample=Image.Resampling.BICUBIC,
        )
    return mask, margin, accent


def caption_image(text, style, font_spec, width, height):
    scale = min(width / 1080, height / 1920 * 1.22)
    size = max(12, round((64 if style == 'handwritten' else 60 if style == "serif" else 58) * scale))
    # Keep symmetric subtitle room inside the narrower right-side inset.
    limit = 2 * PORTRAIT_SAFE_AREA[2] - 1 if height > width else 0.84
    mask, margin, accent = text_mask(text, font_spec, size, max(12, int(width * limit) - 2 * size), style)
    if style == 'handwritten':
        offset = max(1, round(OFFSET * scale))
        layer = Image.new('RGBA', (mask.width+offset, mask.height+offset))
        for color, position in ((PEACH, (offset, offset)), (CREAM, (0, 0))):
            letters = Image.new('RGBA', mask.size, '#'+color)
            letters.putalpha(mask)
            layer.alpha_composite(letters, position)
        return layer
    layer = Image.new("RGBA", mask.size)
    shadow = Image.new("RGBA", mask.size, (14, 12, 15, 0))
    shadow_mask = Image.new("L", mask.size)
    shadow_mask.paste(mask, (0, max(1, round(scale * 2))))
    shadow.putalpha(shadow_mask.filter(ImageFilter.GaussianBlur(max(1, scale * 2))).point(
        lambda alpha: alpha * 0.56,
    ))
    layer.alpha_composite(shadow)
    letters = Image.new("RGBA", mask.size, (252, 249, 243, 0))
    letters.putalpha(mask)
    layer.alpha_composite(letters)
    return layer


def prepare_captions(song, args, width, height):
    captions = []
    fonts = {}
    for cue, start, end in caption_events(song):
        style = cue.get("style", song.get("style", "white"))
        if style not in fonts:
            fonts[style] = resolve_font(style, args)
        artwork = caption_image(cue["text"].strip(), style, fonts[style], width, height)
        y = round(height * cue.get("y", 0.70) - artwork.height / 2)
        if height > width:
            y = min(y, math.floor(height * PORTRAIT_SAFE_AREA[3]) - artwork.height)
            y = max(y, math.ceil(height * PORTRAIT_SAFE_AREA[1]))
        fade = fade_length(song.get('caption_fade', DEFAULT_CAPTION_FADE), end - start)
        captions.append((start, end, fade, y, artwork))
    return captions


def animated_caption(artwork, fade, elapsed, remaining):
    if not fade or min(elapsed, remaining) >= fade:
        return artwork
    opacity = eased_fade(min(elapsed, remaining) / fade)
    result = artwork.copy()
    result.putalpha(artwork.getchannel("A").point(lambda alpha: round(alpha * opacity)))
    return result


def write_captions(pipe, captions, size, top, duration):
    width, height = size
    blank = Image.new("RGBA", size)
    empty = blank.tobytes()
    cue_index = 0
    for frame in range(math.ceil(duration * 30) + 1):
        time = frame / 30
        while cue_index < len(captions) and time >= captions[cue_index][1]:
            cue_index += 1
        if cue_index == len(captions) or time < captions[cue_index][0]:
            pipe.write(empty)
            continue
        start, end, fade, y, artwork = captions[cue_index]
        frame_image = blank.copy()
        frame_image.paste(animated_caption(artwork, fade, time - start, end - time),
                          ((width - artwork.width) // 2, y - top))
        pipe.write(frame_image.tobytes())


def render_song(source, output, song, args, dimensions, video_index, audio_index):
    validate_render_features([song])
    width, height = dimensions
    duration = song["end"] - song["start"]
    captions = prepare_captions(song, args, width, height)
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
        "-ss", str(song["start"]), "-i", str(source),
    ]
    filters = []
    video = f"0:{video_index}"
    audio = f"0:{audio_index}"
    cutaways = song.get("cutaways", [])
    for i, cue in enumerate(cutaways, 1):
        left, right = cue["start"], cue["end"]
        command += ["-ss", str(cue["source_start"]), "-t", str(right - left + 0.15), "-i", str(source)]
        filters.append(f"[{i}:{video_index}]setpts=PTS-STARTPTS+{left}/TB[cut{i}]")
        filters.append(f"[{video}][cut{i}]overlay=eof_action=pass:repeatlast=0:"
                       f"enable='gte(t+0.000001,{left})*lt(t+0.000001,{right})'[v{i}]")
        video = f"v{i}"

    next_input = len(cutaways) + 1
    opening = song.get("opening")
    if opening:
        first = round(song["start"] + opening["start"], 9)
        length = round(opening["end"] - opening["start"], 9)
        command += ["-ss", str(first), "-t", str(length + 0.2), "-i", str(source)]
        filters += [
            f"[{next_input}:{video_index}]trim=end={length}[opening_v]",
            f"[{video}]trim=end={duration},settb=AVTB,setpts=PTS+{length}/TB[body_v]",
            "[opening_v][body_v]interleave=duration=longest[joined_v]",
            f"[{next_input}:{audio_index}]aresample=first_pts=0,apad=whole_dur={length},atrim=duration={length},"
            f"afade=t=out:st={length - 0.012:.9f}:d=0.012,asetpts=PTS-STARTPTS[opening_a]",
            f"[{audio}]aresample=first_pts=0,apad=whole_dur={duration},"
            f"atrim=duration={duration},asetpts=PTS-STARTPTS[body_a]",
            "[opening_a][body_a]concat=n=2:v=0:a=1[joined_a]",
        ]
        video, audio = "joined_v", "[joined_a]"
        duration += length
        next_input += 1

    if captions:
        left = min((width - cue[4].width) // 2 for cue in captions) // 2 * 2
        top = min(cue[3] for cue in captions) // 2 * 2
        right = width - left
        bottom = max(cue[3] + cue[4].height for cue in captions)
        size = (right - left, bottom - top)
        command += [
            "-f", "rawvideo", "-pixel_format", "rgba", "-video_size", f"{size[0]}x{size[1]}",
            "-framerate", "30", "-i", "pipe:0",
        ]
        filters.append(f"[{video}][{next_input}:v]overlay={left}:{top}:"
                       "eof_action=pass:repeatlast=0[captioned]")
        video = "captioned"

    if width % 2 or height % 2:
        filters.append(f"[{video}]pad=ceil(iw/2)*2:ceil(ih/2)*2[even]")
        video = "even"
    fade_out = song.get('audio_fade_out', 0)
    if fade_out:
        audio_input = audio if audio.startswith('[') else f'[{audio}]'
        filters.append(f'{audio_input}afade=t=out:st={duration-fade_out}:d={fade_out}[faded_audio]')
        audio = '[faded_audio]'
    if filters:
        command += ["-filter_complex_threads", "2", "-filter_complex", ";".join(filters)]
        video = f"[{video}]"
    command += [
        "-map", video, "-map", audio, "-t", str(duration),
        "-fps_mode", "passthrough", "-enc_time_base", "1:90000",
        "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart",
    ]
    with TemporaryDirectory(dir=output.parent) as temp_dir:
        temporary = Path(temp_dir) / "clip.mp4"
        command.append(str(temporary))
        if captions:
            with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
                try:
                    with process.stdin as pipe:
                        write_captions(pipe, captions, size, top, duration)
                except BrokenPipeError:
                    pass
                if process.wait():
                    raise ValueError(f"FFmpeg 导出失败：{output.name}")
        else:
            subprocess.run(command, check=True)
        os.link(temporary, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--check-only", action="store_true", help="校验剪辑表，不生成视频")
    for style in FONT_NAMES:
        parser.add_argument(f"--{style}-font", type=Path)
        parser.add_argument(f"--{style}-index", type=int)
    args = parser.parse_args()

    source = args.source.resolve()
    width, height, duration, video_index, audio_index, container = probe(source)
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    songs = plan["songs"]
    validate_plan(songs, duration, plan.get('coverage'))
    for issue in reading_issues(songs):
        print(f"字幕待复核：{issue}", file=sys.stderr)
    if "coverage" in plan:
        validate_coverage(plan["coverage"], songs, duration)
        for entry in plan["coverage"]:
            if entry["kind"] == "review":
                print(f"待复核 {entry['start']:g}–{entry['end']:g}秒：{entry['note']}", file=sys.stderr)
    if args.check_only:
        print(f"剪辑表校验通过，共{len(songs)}条。")
        return
    validate_render_features(songs)
    outputs = []
    for index, song in enumerate(songs, 1):
        title = str(song.get("title") or "歌名待核")
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", title).strip(" .")[:60] or "歌名待核"
        path = args.output_dir / f"{index:02d}-{name}.mp4"
        if path.exists():
            raise ValueError(f"已有同名成片：{path}")
        outputs.append(path)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output_dir) as temporary:
        if container == "mpegts":
            # Index the original packets so a seek can decode from the preceding keyframe.
            indexed = Path(temporary) / "indexed.mp4"
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-i", str(source),
                "-map", f"0:{video_index}", "-map", f"0:{audio_index}",
                "-c", "copy", str(indexed),
            ], check=True)
            source, video_index, audio_index = indexed, 0, 1
        for song, output in zip(songs, outputs):
            render_song(source, output, song, args, (width, height), video_index, audio_index)
            print(output, flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(f"导出失败：{error}")
