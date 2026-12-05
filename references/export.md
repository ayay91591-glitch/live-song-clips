# 素材盘点与剪辑表

## 盘点全场

运行 `python3 scripts/scan_live.py "录像.mp4" "扫描.json"`，获得覆盖全场、相邻重叠15秒的`review_windows`。本机声音分类可用时附带唱歌、讲话、音乐和反应线索；否则使用响度线索继续。扫描只给候选，不自动认定歌名、换歌或高光。

按索引听看全场，复核候选切点前后，以歌词、旋律和串场判断歌曲范围。已知歌单、原片字幕和转写用于交叉核对。`coverage`依时间覆盖0秒至片尾：歌曲记`song`，串场记`other`，疑点记`review`并写原因。歌名未知可照常制作，尚未核实的内容单列待核。

已有歌曲范围时，加`--plan "候选范围.json"`获取逐首候选。

## 唯一剪辑表

AI核对后的选段、字幕和包装写入同一个JSON，作为剪映草稿的制作依据。顶层为`songs`和可选的`coverage`。每首包含：

| 字段 | 用途与时间基准 |
| --- | --- |
| `title`、`song_name`、`singer`、`status` | 草稿唯一名称、歌名、歌手、完整或节选；名称不可含路径 |
| `start/end` | 实际选段的原片绝对秒数 |
| `opening` | 仅用户明确要求时使用的完整演唱预告，`start/end`相对正文；省略则直接按原序播放 |
| `captions` | 每句的`text`、可选`english`、`vocal_start/vocal_end`、`start/end`，均相对正文；校准见[subtitles.md](subtitles.md) |
| `style`、`caption_fade` | 风格及淡入淡出时长，0表示关闭淡入淡出。红白叠字按[风格设定](redwhite-reference.md)落字 |
| `captions[].syllables` | 红白叠字校准记录，例如`[{"text":"花","start":2.414,"end":2.979},{"text":"儿","start":2.979,"end":3.393}]`，时间相对正文。组内文字连起来对应`text`，首尾对齐`vocal_start/vocal_end`。已有确认的剪辑表可直接沿用 |
| `brush_font` | 红白叠字须指定本机可用且允许用于该作品的独立 TTF/OTF 字体 |
| `title_card` | `title`、`venue`、`descriptor`及可选`context_lines`；`start/end`相对最终成片，需按首组尾音明确填写 |
| `pixel_heart` | 暖双色手写默认添加，填成片时间`start/end`、归一化中心`x/y`和画宽占比`width`。素材和模式见[爱心设置](handwritten-reference.md#默认原形闪动爱心)。其余风格按用户指定 |
| `reframes` | `start/end`相对正文；`crop:[x,y,width,height]`使用原片像素、左上原点，保持原画幅比例 |
| `cutaways` | `start/end`相对正文；`source_start`为原片绝对秒数，`kind`为`audience`或`venue`；只替换画面 |
| `audio_fade_out` | 可选片尾原声音量淡出秒数，按余音决定 |
| `opening_candidates` | 比较过的原片区间与选段理由，用于回查 |

字幕按时间排序，不重叠；景别与补镜之间也不重叠。高光预告的中英字幕自动复制并整体后移正文字幕；片头时间不随正文偏移。

整场任务必须填写`coverage`，每首歌按`songs`中从1开始的序号恰好对应一次。盘点记录原片的完整演唱范围，节选另在`songs`中写实际使用区间。补镜可取盘点中同一首演唱的其他时刻；无盘点时限定在本次选段内。当前脚本只引用同一个源文件，外部观众或环境素材需在剪映单独加入，原声音轨继续。

## 剪辑表检查与辅助预览

`--check-only`可验证所有风格的剪辑表。辅助预览可用于白字淡入、留白宋体和暖双色手写的纯中文字幕。双语、片头、景别裁切、爱心和红白叠字走[剪映流程](jianying.md)。

```bash
python3 scripts/render_clips.py "录像.mp4" "剪辑表.json" "输出" --check-only
python3 scripts/render_clips.py "录像.mp4" "剪辑表.json" "输出"
```

辅助预览用H.264/AAC、源画幅和现场原声。`--white-font`、`--serif-font`、`--handwritten-font`可换字体，配套`--*-index`可选TTC字重。字幕中心`y`可逐组指定，红白的范围为0.42至0.62，其他风格为0.55至0.75。实际边缘仍以安全框为准。沿用清楚的烧录字幕时可留空`captions`。
