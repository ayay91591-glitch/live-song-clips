#!/usr/bin/env python3
"""Produce a local, timecoded shortlist for reviewing a live recording."""
import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import wave
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory

WINDOW = 0.5
RATE = 16000


def classify(wav, temporary):
    if sys.platform != "darwin" or not shutil.which("swift"):
        return [], "本机声音分类不可用。已生成全段听看索引和响度线索。"
    helper = Path(__file__).with_name("classify_sound.swift")
    env = dict(os.environ, CLANG_MODULE_CACHE_PATH=str(Path(temporary) / "clang"))
    result = subprocess.run(["swift", str(helper), str(wav)], env=env,
                            capture_output=True, text=True)
    if result.returncode:
        return [], "本机声音分类失败。已生成全段听看索引和响度线索。"
    return json.loads(result.stdout), None


def measure(wav):
    levels = []
    with wave.open(str(wav), "rb") as audio:
        while block := audio.readframes(round(RATE * WINDOW)):
            samples = array("h", block)
            if sys.byteorder != "little":
                samples.byteswap()
            rms = math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768
            levels.append(round(20 * math.log10(max(rms, 0.00001)), 1))
    return levels


def boundary_hints(classifications, levels, duration):
    candidates = []
    previous = None
    for item in classifications:
        scores = item["scores"]
        singing = scores["singing"]
        if singing >= 0.45:
            state = "singing"
        elif singing < 0.25 and scores["speech"] >= 0.55:
            state = "speech"
        elif max(singing, scores["music"]) < 0.25:
            state = "low_music"
        else:
            continue
        at = (item["start"] + item["end"]) / 2
        if previous and previous[0] != state and "singing" in {previous[0], state}:
            midpoint = round((previous[1] + at) / 2, 2)
            candidates.append({"at": midpoint, "evidence": f"{previous[0]} → {state}"})
        previous = state, at
    i = 0
    while i < len(levels):
        first = i
        while i < len(levels) and levels[i] < -42:
            i += 1
        if i == first:
            i += 1
        elif i - first >= 2:
            candidates.append({"start": first * WINDOW, "end": min(duration, i * WINDOW),
                               "evidence": "quiet"})
    return sorted(candidates, key=lambda cue: cue.get("at", cue.get("start", 0)))


def opening_hints(classifications, levels, duration, songs):
    ranked = []
    for item in classifications:
        scores = item["scores"]
        start, end = item["start"], min(duration, item["end"])
        if start >= end or max(scores["singing"], scores["music"], scores["reaction"]) < 0.35:
            continue
        scores = {key: round(value, 3) for key, value in scores.items()}
        ranked.append((start, end, scores))
    results = []
    for song in songs:
        first, last = song["start"], song["end"]
        options = []
        for start, end, scores in ranked:
            if start < first or end > last:
                continue
            strength = (scores["singing"] * 0.48 + scores["reaction"] * 0.24 +
                        scores["crowd"] * 0.11 + scores["music"] * 0.17 -
                        scores["speech"] * 0.25)
            options.append((strength, start, end, scores))
        reason = "唱段与现场声"
        reaction = sorted(
            (item for item in options
             if max(item[3]["reaction"], item[3]["crowd"]) >= 0.20),
            key=lambda item: max(item[3]["reaction"], item[3]["crowd"]), reverse=True,
        )
        singing = sorted(options, key=lambda cue: cue[0], reverse=True)
        if not options:
            reason = "响度线索"
            begin = math.ceil(first / WINDOW)
            stop = min(len(levels) - 6, math.floor(last / WINDOW) - 6)
            for i in range(begin, stop + 1):
                volume = sum(levels[i:i + 6]) / 6
                singing.append((volume, i * WINDOW, (i + 6) * WINDOW,
                                {"average_dbfs": round(volume, 1)}))
            singing.sort(key=lambda cue: cue[0], reverse=True)
        picks = []
        ordered = [(item, reason) for item in singing]
        if reaction:
            ordered.insert(1, (reaction[0], "观众或现场反应线索"))
        for (_, start, end, evidence), cue_reason in ordered:
            if any(start < pick["end"] + 1.5 and end > pick["start"] - 1.5 for pick in picks):
                continue
            picks.append({"start": start, "end": end, "reason": cue_reason, "evidence": evidence})
            if len(picks) == 4:
                break
        results.append({"title": song.get("title", "歌名待核"), "start": first, "end": last,
                        "candidates": picks})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plan", type=Path, help="按已有的歌曲起止提供每首的高光候选")
    args = parser.parse_args()
    source = args.source.resolve()
    metadata = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_format", "-of", "json", str(source),
    ]))
    duration = round(float(metadata["format"]["duration"]), 6)
    songs = []
    if args.plan:
        songs = json.loads(args.plan.read_text(encoding="utf-8-sig"))["songs"]
    else:
        songs = [{"title": "原片", "start": start, "end": min(start + 60, duration)}
                 for start in range(0, math.ceil(duration), 60)]
    with TemporaryDirectory(prefix="scan-live-") as temporary:
        wav = Path(temporary) / "audio.wav"
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-i", str(source), "-map", "0:a:0",
            "-af", "aresample=first_pts=0", "-ac", "1", "-ar", str(RATE), str(wav),
        ], check=True)
        levels = measure(wav)
        classifications, note = classify(wav, temporary)
    report = {
        "duration": duration,
        "note": note or "本机声音分类和响度是听看线索。所有歌界及高光须按原片复核。",
        "review_windows": [{"start": start, "end": min(start + 75, duration)}
                           for start in range(0, math.ceil(duration), 60)],
        "boundary_hints": boundary_hints(classifications, levels, duration),
        "opening_hints": opening_hints(classifications, levels, duration, songs),
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(f"已生成全段听看索引（{duration:g}秒）和候选线索：{args.output}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"扫描失败：{error}")
