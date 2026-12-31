"""Optional local transcript search. The index contains no recordings or user transcripts."""
from __future__ import annotations

import argparse
from contextlib import closing, ExitStack, nullcontext, redirect_stdout
import difflib
from functools import lru_cache
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import subprocess
import sys
import threading

from . import online_lyric_search


@lru_cache(maxsize=1)
def _translation():
    # Map single characters consistently even in partial words and short ASR chunks.
    from opencc import OpenCC
    conv = OpenCC("t2s")
    return {n: conv.convert(chr(n)) for n in range(0x4e00, 0xa000)}


def normalize(value: str) -> str:
    return re.sub("[^一-鿿]", "", value).translate(_translation())


def build_index(path: Path, sources: list[Path]) -> None:
    """Build once from local JSON arrays of {title,artist,lyrics}. Requires SQLite FTS5."""
    with path.open("xb"):
        pass
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE VIRTUAL TABLE songs USING fts5(body, title UNINDEXED, artist UNINDEXED,"
                       " lyrics UNINDEXED, tokenize='trigram', detail=none)")
            for source in sources:
                for row in json.loads(source.read_text(encoding="utf-8")):
                    lyrics = row.get("lyrics")
                    if not isinstance(lyrics, str) or not row.get("title"):
                        continue
                    body = normalize(lyrics)
                    if len(body) >= 16:
                        db.execute("INSERT INTO songs VALUES(?,?,?,?)", (
                            body, row["title"], row.get("artist") or "", lyrics))
    finally:
        db.close()


def _score_candidate(query: str, body: str) -> tuple[int, int]:
    # Matching blocks may be reordered when a singer skips verses. Score
    # distinct n-grams too, so a stuttering transcript cannot inflate support.
    blocks = difflib.SequenceMatcher(None, query, body, autojunk=False).get_matching_blocks()
    phrases = [query[x.a:x.a+x.size] for x in blocks if x.size >= 5]
    support = {phrase[i:i+5] for phrase in phrases for i in range(len(phrase)-4)}
    longest = max(map(len, phrases), default=0)
    return len(support), longest


def match_transcript(db: sqlite3.Connection, text: str) -> list[dict]:
    """Rank by independent matching phrases, never by title substring alone."""
    query = normalize(text)[:1400]
    terms = list(dict.fromkeys(query[i:i+3] for i in range(0, len(query)-2, 2)))
    if len(terms) < 4:
        return []
    candidates = db.execute(
        "SELECT body,title,artist,lyrics FROM songs WHERE songs MATCH ? ORDER BY rank LIMIT 24",
        (" OR ".join(terms),))
    ranked = {}
    for body, title, artist, lyrics in candidates:
        score, longest = _score_candidate(query, body)
        if longest < 6 or score < 4:
            continue
        key = re.split(r"[（(【]", title)[0].strip().lower().translate(_translation())
        if key and score > ranked.get(key, {}).get("score", 0):
            ranked[key] = dict(title=title, artist=artist, score=score, longest=longest, lyrics=lyrics)
    result = sorted(ranked.values(), key=lambda item: -item["score"])
    if result:
        best = result[0]
        second = result[1]["score"] if len(result) > 1 else 0
        best["strong"] = (best["score"] >= 12 and best["longest"] >= 8 and
                          best["score"] >= 2 * second)
    return result[:4]


def rank_song_rows(rows: list[dict], transcript: str, default_provider: str = "Whisper · 本地歌词库") -> list[dict]:
    """Score arbitrary {title, artist, lyrics, provider?} rows with the same multi-phrase rules."""
    query = normalize(transcript)[:1400]
    if len(query) < 8:
        return []
    ranked = {}
    for row in rows:
        title = str(row.get("title") or "").strip()
        lyrics = row.get("lyrics")
        if not title or not isinstance(lyrics, str):
            continue
        body = row.get("body") or normalize(lyrics)
        if len(body) < 16:
            continue
        score, longest = _score_candidate(query, body)
        if longest < 6 or score < 4:
            continue
        name = re.split(r"[(（【/]", title)[0].strip()
        name = re.sub(r"(?i)(?:live版|现场版|伴奏版)$", "", name).strip()
        key = name.casefold().translate(_translation())
        if key and score > ranked.get(key, {}).get("score", 0):
            ranked[key] = dict(
                title=name,
                artist=str(row.get("artist") or "").strip(),
                score=score,
                longest=longest,
                lyrics=lyrics,
                provider=str(row.get("provider") or default_provider),
            )
    return sorted(ranked.values(), key=lambda item: -item["score"])


def format_ranked_matches(results: list[dict], default_provider: str = "Whisper · 本地歌词库") -> dict:
    """Format ranked lyric hits into a Song dict without exposing raw transcripts or full lyrics."""
    from .song_lyrics import chorus_line

    if not results:
        return {}
    first = results[0]
    strong = first["score"] >= 12 and first["longest"] >= 8 and (
        len(results) == 1 or first["score"] >= 2 * results[1]["score"])
    candidates = [
        dict(
            title=x["title"],
            artist=x["artist"],
            provider=x.get("provider") or default_provider,
            evidence=f"匹配 {x['score']} 个不同的连续五字片段，最长连续 {x['longest']} 字",
        )
        for x in results[:3]
    ]
    if not strong:
        return dict(status="uncertain", message="本地听写有相似歌词，请核对候选", candidates=candidates)
    hook = chorus_line(first["title"], first["lyrics"])
    source_label = (first.get("provider") or default_provider).split("·")[-1].strip()
    return dict(
        status="matched",
        title=first["title"],
        artist=first["artist"],
        candidates=candidates,
        message="听写与歌词匹配，歌手为匹配版本，请复核" if source_label != "本地歌词库" else "本地听写与歌词匹配，歌手为匹配版本，请复核",
        lyric=hook,
        lyric_source=f"{source_label} · 重复副歌" if hook else "",
    )


def _connect(index: Path):
    return sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)


def lookup(indexes: list[Path | sqlite3.Connection], transcript: str) -> dict:
    """Return metadata and a short hook, never the recording transcript or full lyrics."""
    ranked = {}
    for index in indexes:
        if isinstance(index, sqlite3.Connection):
            connection = nullcontext(index)  # Borrow the worker's read-only connection.
        elif index.is_file():
            connection = closing(_connect(index))
        else:
            continue
        with connection as db:
            for hit in match_transcript(db, transcript):
                name = re.split(r"[(（【/]", hit["title"])[0].strip()
                name = re.sub(r"(?i)(?:live版|现场版|伴奏版)$", "", name).strip()
                key = name.casefold().translate(_translation())
                if key and hit["score"] > ranked.get(key, {}).get("score", 0):
                    ranked[key] = dict(hit, title=name, provider="Whisper · 本地歌词库")
    results = sorted(ranked.values(), key=lambda item: -item["score"])
    return format_ranked_matches(results)


def _threads():
    cpus = os.cpu_count() or 1
    default = 2 if cpus >= 4 else 1
    try:
        requested = int(os.getenv("SONGCUT_WHISPER_THREADS", default))
    except ValueError:
        requested = default
    return max(1, min(requested, cpus // 2, 4))


@lru_cache(maxsize=1)
def _engine(model: str, threads: int):
    from faster_whisper import WhisperModel
    return WhisperModel(model, device="cpu", compute_type="int8", local_files_only=True,
                        cpu_threads=threads, num_workers=1)


def _excerpts(path: Path, duration_ms: int, ffmpeg: str, model: str):
    """Yield one window at a time so a strong hit can skip the next decode."""
    import numpy as np

    engine = _engine(model, _threads())
    windows = ((.33, 22), (.70, 22)) if duration_ms >= 60_000 else ((.50, 24),)
    for fraction, seconds in windows:
        start = max(0, int(duration_ms * fraction) - seconds * 500)
        audio = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-threads", "1",
                                "-ss", f"{start}ms", "-i", str(path), "-vn", "-t", str(seconds),
                                "-filter_threads", "1",
                                "-ar", "16000", "-ac", "1", "-f", "s16le", "-"],
                               capture_output=True, check=True, timeout=30).stdout
        if not audio:
            continue
        samples = np.frombuffer(audio, np.int16).astype("float32") / 32768
        options = dict(language="zh", beam_size=1, condition_on_previous_text=False,
                       temperature=0.0, max_new_tokens=160)
        try:
            pieces, _ = engine.transcribe(samples, without_timestamps=True, **options)
        except TypeError as exc:
            if "without_timestamps" not in str(exc):
                raise
            pieces, _ = engine.transcribe(samples, **options)
        text = " ".join(piece.text for piece in pieces if piece.avg_logprob > -1.25).strip()
        if text:
            yield text


def transcribe(path: Path, duration_ms: int, ffmpeg: str, model: str) -> str:
    return " ".join(_excerpts(path, duration_ms, ffmpeg, model))


def _merge_uncertain(local: dict, online: dict) -> dict:
    if online.get("status") == "matched":
        return online
    if local.get("status") == "matched" or not online:
        return local
    if not local:
        return online
    seen = set()
    merged = []
    for item in [*local.get("candidates", []), *online.get("candidates", [])]:
        key = (item.get("title", "").casefold(), item.get("artist", "").casefold())
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return dict(local, candidates=merged[:5])


def _index_paths():
    return [Path(p) for p in os.getenv("SONGCUT_LYRIC_INDEX", "").split(os.pathsep) if p]


def recognize_file(path: Path, duration_ms: int, ffmpeg: str = "ffmpeg", model: str | None = None,
                   indexes: list[Path | sqlite3.Connection] | None = None) -> dict:
    model = model or os.environ["SONGCUT_WHISPER_MODEL"]
    indexes = _index_paths() if indexes is None else indexes
    words = []
    result = {}
    for text in _excerpts(path, duration_ms, ffmpeg, model):
        words.append(text)
        if indexes:
            result = lookup(indexes, " ".join(words))
            if result.get("status") == "matched":
                return result
    if words and online_lyric_search.enabled():
        result = _merge_uncertain(result, online_lyric_search.lookup_online(" ".join(words)))
    return result


def _read_requests(requests):
    # A separate pipe handle lets the interpreter close sys.stdin cleanly on
    # idle exit, even on platforms that cannot select() on a subprocess pipe.
    try:
        with os.fdopen(os.dup(sys.stdin.fileno()), "rb") as stream:
            for line in stream:
                requests.put(line)
    finally:
        requests.put(None)


def _worker():
    try:
        idle = int(os.getenv("SONGCUT_WHISPER_IDLE_SECONDS", "120"))
    except ValueError:
        idle = 120
    idle = max(1, min(idle, threading.TIMEOUT_MAX))
    requests = queue.Queue()
    threading.Thread(target=_read_requests, args=(requests,), daemon=True).start()
    with ExitStack() as stack:
        indexes = [stack.enter_context(closing(_connect(p))) for p in _index_paths() if p.is_file()]
        while True:
            try:
                line = requests.get(timeout=idle)
            except queue.Empty:
                return
            if line is None:
                return
            try:
                req = json.loads(line)
                # Keep third-party progress output off the JSON protocol.
                with redirect_stdout(sys.stderr):
                    result = recognize_file(Path(req["path"]), int(req["duration_ms"]),
                                            req.get("ffmpeg", "ffmpeg"), indexes=indexes)
            except Exception:
                # A bad clip or missing optional dependency should not poison
                # the queue, and exception messages may include private paths.
                result = {}
            print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description="从本地歌词建立索引或对本地成片识曲")
    parser.add_argument("--build", type=Path)
    parser.add_argument("--duration-ms", type=int)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("files", type=Path, nargs="*")
    args = parser.parse_args()
    if args.worker:
        if args.files or args.build or args.duration_ms:
            parser.error("--worker 只接受标准输入中的识曲请求")
        _worker()
    elif args.build:
        if not args.files:
            parser.error("建立索引需要至少一份歌词文件")
        build_index(args.build, args.files)
    else:
        if not args.duration_ms or len(args.files) != 1:
            parser.error("识曲需要一份文件和 --duration-ms")
        result = recognize_file(args.files[0], args.duration_ms, args.ffmpeg)
        print(json.dumps(result))


if __name__ == "__main__":
    # Use the same module (and OpenCC cache) as online_lyric_search's imports.
    from .lyric_match import main
    main()
