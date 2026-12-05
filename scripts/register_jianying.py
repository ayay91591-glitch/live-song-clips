#!/usr/bin/env python3
"""Register one staged project from export_jianying.py in the macOS draft list."""
import argparse
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from export_jianying import Codec, ROOT, json_bytes
from verify_jianying import verify


def register(staged, root):
    target = root / staged.name
    index = root / 'root_meta_info.json'
    running = subprocess.run(['pgrep', '-x', 'VideoFusion-macOS'], capture_output=True)
    if running.returncode == 0:
        raise ValueError('请先退出剪映专业版，避免自动保存覆盖草稿登记。')
    with tempfile.TemporaryDirectory(prefix='jianying-register-') as scratch:
        codec = Codec(Path(scratch))
        verify(staged, codec)
        meta = codec.load(staged / 'draft_meta_info.json')
        info = codec.load(staged / 'draft_info.json')
    if Path(meta['draft_fold_path']) != target or any(
            not (staged / Path(material['path']).relative_to(target)).is_file()
            for kind in ('videos', 'audios') for material in info['materials'][kind]):
        raise ValueError('暂存工程的素材路径与剪映草稿目录不匹配。')
    with (root / '.live-song-clips.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        payload = json.loads(index.read_bytes())
        drafts = payload['all_draft_store']
        if target.exists() or any(item.get('draft_name') == meta['draft_name']
                                 or item.get('draft_id') == meta['draft_id'] for item in drafts):
            raise ValueError(f'剪映草稿已存在：{target}')
        record = {key: value for key, value in meta.items()
                  if key.startswith(('draft_', 'tm_draft_', 'cloud_draft_'))
                  and not isinstance(value, (list, dict))}
        record.update(draft_cover=str(target / 'draft_cover.jpg'),
                      draft_json_file=str(target / 'draft_info.json'),
                      draft_timeline_materials_size=meta['draft_timeline_materials_size_'],
                      streaming_edit_draft_ready=True, tm_duration=meta['tm_duration'])
        drafts.insert(0, record)
        if isinstance(payload.get('draft_ids'), int):
            payload['draft_ids'] += 1
        with tempfile.TemporaryDirectory(prefix='.live-song-', dir=root) as temp:
            temp = Path(temp)
            entry = temp / 'project'
            new_index = temp / 'root_meta_info.json'
            shutil.copytree(staged, entry)
            new_index.write_bytes(json_bytes(payload))
            shutil.copy2(index, root / f'root_meta_info.json.live-song-{time.time_ns()}.bak')
            if target.exists():
                raise ValueError(f'剪映草稿已存在：{target}')
            entry.rename(target)
            try:
                new_index.replace(index)
            except OSError:
                target.rename(entry)
                raise
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('staged', type=Path)
    parser.add_argument('--draft-root', default=ROOT, type=Path)
    args = parser.parse_args()
    try:
        print(register(args.staged.resolve(strict=True), args.draft_root.resolve(strict=True)))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f'剪映草稿登记失败：{error}')
