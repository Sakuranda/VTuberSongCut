"""Local LRC ingest and ASS output. Never invent word-level timing."""
import re
from ..domain import LyricCue, Clip, SubtitleDefaults, SubtitlePosition

STAMP = re.compile(r"\[(\d+):(\d{2})(?:[.:](\d{1,3}))?\]")
_ASS_ALIGNMENTS: dict[SubtitlePosition, int] = {
    "bottom_left": 1,
    "bottom_center": 2,
    "bottom_right": 3,
    "middle_center": 5,
    "top_left": 7,
    "top_center": 8,
    "top_right": 9,
}


def parse_lrc(text: str, offset_ms: int, duration_ms: int) -> list[LyricCue]:
    metadata_offset = re.search(r"\[offset:([+-]?\d+)\]", text, flags=re.I)
    offset_ms += int(metadata_offset[1]) if metadata_offset else 0
    lines = []
    for line in text.splitlines():
        stamps = list(STAMP.finditer(line))
        if not stamps:
            continue
        content = STAMP.sub("", line).strip()
        for match in stamps:
            seconds = int(match[2])
            if seconds >= 60:
                raise ValueError("LRC 秒数应小于 60")
            timestamp = (int(match[1])*60 + seconds)*1000 + int((match[3] or "0").ljust(3, "0"))
            lines.append((timestamp + offset_ms, content))
    grouped: dict[int, list[str]] = {}
    for timestamp, content in lines:
        grouped.setdefault(timestamp, []).append(content)
    lines = [(timestamp, "\n".join(dict.fromkeys(contents))) for timestamp, contents in sorted(grouped.items())]
    if not lines:
        raise ValueError("没有找到 LRC 时间标签，例如 [00:12.50]歌词")
    cues = []
    for i, (start, content) in enumerate(lines):
        end = lines[i+1][0] if i+1 < len(lines) else duration_ms
        start, end = max(0, start), min(end, duration_ms)
        if content and end > start:
            cues.append(LyricCue(start_ms=start, end_ms=end, text=content))
    return cues


def ass_time(ms: int) -> str:
    centiseconds = max(0, ms)//10
    seconds, cs = divmod(centiseconds, 100)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours}:{minute:02}:{sec:02}.{cs:02}"


def lrc_stamp(ms: int) -> str:
    centiseconds = max(0, round(ms / 10))
    seconds, cs = divmod(centiseconds, 100)
    minutes, sec = divmod(seconds, 60)
    return f"[{minutes:02}:{sec:02}.{cs:02}]"


def format_lrc(clip: Clip) -> str:
    rows: list[str] = []
    for cue in sorted(clip.lyrics, key=lambda c: c.start_ms):
        if cue.end_ms <= clip.start_ms or cue.start_ms >= clip.end_ms:
            continue
        rel_ms = max(0, cue.start_ms - clip.start_ms)
        for part in cue.text.splitlines():
            clean = part.strip()
            if clean:
                rows.append(f"{lrc_stamp(rel_ms)}{clean}")
    return "\n".join(rows)


def escape_ass(text: str) -> str:
    # Strip override syntax from user-supplied lyrics and normalize line breaks.
    return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\r", "").replace("\n", " ")


def ass_color(hex_color: str) -> str:
    return "&H00" + hex_color[5:7] + hex_color[3:5] + hex_color[1:3]


def effective_subtitle_style(clip: Clip, defaults: SubtitleDefaults | None = None) -> SubtitleDefaults:
    if defaults is not None and not clip.subtitle.customized:
        return SubtitleDefaults.model_validate(defaults.model_dump())
    return SubtitleDefaults.model_validate(clip.subtitle.model_dump(exclude={"enabled", "customized"}))


def _ktv_anchor(style: SubtitleDefaults, slot: int) -> tuple[int, int, int]:
    left_x = min(860, max(0, style.margin_x))
    right_x = max(left_x + 200, 1920 - left_x)
    x = left_x if slot == 0 else right_x
    step = style.font_size * 1.5
    if style.position.startswith("top_"):
        align = 7 if slot == 0 else 9
        y = style.margin_bottom + (0 if slot == 0 else step)
    elif style.position == "middle_center":
        align = 4 if slot == 0 else 6
        y = 540 + (-step * 0.5 if slot == 0 else step * 0.5)
    else:
        align = 1 if slot == 0 else 3
        y = 1080 - style.margin_bottom - (step if slot == 0 else 0)
    return align, int(x), int(max(0, min(1080, round(y))))


def render_ass(clip: Clip, font_name: str = "Arial", defaults: SubtitleDefaults | None = None) -> str:
    font_name = font_name.replace(",", " ").replace("\n", " ").replace("\r", " ")
    style = effective_subtitle_style(clip, defaults)
    primary = ass_color(style.highlight if style.layout == "ktv" else style.color)
    secondary = ass_color(style.color)
    outline_col = ass_color(style.outline_color)
    bold_flag = -1 if style.bold else 0
    alignment = _ASS_ALIGNMENTS.get(style.position, 2)
    margin_v = 0 if style.position == "middle_center" else style.margin_bottom
    result = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080", "WrapStyle: 0", "",
              "[V4+ Styles]", "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
              f"Style: Default,{font_name},{style.font_size},{primary},{secondary},{outline_col},&H80000000,{bold_flag},0,0,0,100,100,0,0,1,{style.outline},{style.shadow},{alignment},{style.margin_x},{style.margin_x},{margin_v},1", "",
              "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    cues = sorted(clip.lyrics, key=lambda c: c.start_ms)
    for i, cue in enumerate(cues):
        start, end = max(cue.start_ms, clip.start_ms), min(cue.end_ms, clip.end_ms)
        if end <= start:
            continue
        text = escape_ass(cue.text)
        if style.layout == "ktv":
            # Pair rows: left / right. Highlight only genuine aligned words.
            ktv_align, x, y = _ktv_anchor(style, i % 2)
            position = f"{{\\an{ktv_align}\\pos({x},{y})}}"
            if cue.words:
                pieces = []
                cursor = start
                for word in cue.words:
                    a, b = max(start, word.start_ms), min(end, word.end_ms)
                    if word.end_ms <= start:
                        pieces.append("{\\kf0}" + escape_ass(word.text))
                    elif word.start_ms >= end:
                        pieces.append(f"{{\\c{ass_color(style.color)}}}" + escape_ass(word.text))
                    elif b > a:
                        if a > cursor:
                            pieces.append(f"{{\\k{(a-cursor)//10}}}\\h")
                        pieces.append(f"{{\\kf{max(1,(b-a)//10)}}}{escape_ass(word.text)}")
                        cursor = b
                text = "".join(pieces)
            else:
                text = f"{{\\c{ass_color(style.color)}}}" + text
            text = position + text
        elif style.layout == "double":
            next_line = escape_ass(cues[i+1].text) if i+1 < len(cues) and cues[i+1].start_ms < clip.end_ms else ""
            if next_line:
                text += "\\N{\\alpha&H70&}" + next_line
        if style.layout == "ktv" and i+1 < len(cues) and cues[i+1].start_ms < clip.end_ms:
            other_align, other_x, other_y = _ktv_anchor(style, (i + 1) % 2)
            upcoming = (f"{{\\an{other_align}\\pos({other_x},{other_y})\\c{ass_color(style.color)}\\alpha&H70&}}"
                        + escape_ass(cues[i+1].text))
            result.append(f"Dialogue: 0,{ass_time(start-clip.start_ms)},{ass_time(end-clip.start_ms)},Default,,0,0,0,,{upcoming}")
        result.append(f"Dialogue: 0,{ass_time(start-clip.start_ms)},{ass_time(end-clip.start_ms)},Default,,0,0,0,,{text}")
    return "\n".join(result) + "\n"
