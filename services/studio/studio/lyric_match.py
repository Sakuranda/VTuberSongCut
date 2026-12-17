"""Optional local transcript search. The index contains no recordings or user transcripts."""
from __future__ import annotations

import difflib
import json
from pathlib import Path
import re
import sqlite3
from functools import lru_cache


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


def lookup(indexes: list[Path], transcript: str) -> dict:
    """Return metadata and a short hook, never the recording transcript or full lyrics."""
    from contextlib import closing
    ranked = {}
    for index in indexes:
        if not index.is_file():
            continue
        with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for hit in match_transcript(db, transcript):
                name = re.split(r"[(（【/]", hit["title"])[0].strip()
                name = re.sub(r"(?i)(?:live版|现场版|伴奏版)$", "", name).strip()
                key = name.casefold().translate(_translation())
                if key and hit["score"] > ranked.get(key, {}).get("score", 0):
                    ranked[key] = dict(hit, title=name, provider="Whisper · 本地歌词库")
    results = sorted(ranked.values(), key=lambda item: -item["score"])
    return format_ranked_matches(results)


def transcribe(path: Path, duration_ms: int, ffmpeg: str, model: str) -> str:
    import subprocess
    import numpy as np
    from faster_whisper import WhisperModel

    # Decode only a pair of short, disjoint windows, with a single CPU thread.
    engine = WhisperModel(model, device="cpu", compute_type="int8", local_files_only=True,
                          cpu_threads=1, num_workers=1)
    excerpts = []
    for fraction in ((.27, .71) if duration_ms >= 65_000 else (.5,)):
        start = max(0, int(duration_ms * fraction) - 13_000)
        audio = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-threads", "1",
                                "-ss", f"{start}ms", "-i", str(path), "-vn", "-t", "26",
                                "-ar", "16000", "-ac", "1", "-f", "s16le", "-"],
                               capture_output=True, check=True, timeout=30).stdout
        if not audio:
            continue
        pieces, _ = engine.transcribe(np.frombuffer(audio, np.int16).astype("float32")/32768,
                                     language="zh", beam_size=1, condition_on_previous_text=False,
                                     temperature=0.0, max_new_tokens=160)
        excerpts.extend(piece.text for piece in pieces if piece.avg_logprob > -1.25)
    return " ".join(excerpts)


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


if __name__ == "__main__":
    import argparse
    import os
    from . import online_lyric_search

    parser = argparse.ArgumentParser(description="从本地歌词建立索引或对本地成片识曲")
    parser.add_argument("--build", type=Path)
    parser.add_argument("--duration-ms", type=int)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    if args.build:
        build_index(args.build, args.files)
    else:
        if not args.duration_ms or len(args.files) != 1:
            parser.error("识曲需要一份文件和 --duration-ms")
        words = transcribe(args.files[0], args.duration_ms, args.ffmpeg, os.environ["SONGCUT_WHISPER_MODEL"])
        raw_index = os.environ.get("SONGCUT_LYRIC_INDEX", "")
        paths = [Path(p) for p in raw_index.split(os.pathsep) if p]
        result = lookup(paths, words) if paths else {}
        if result.get("status") != "matched" and online_lyric_search.enabled():
            result = _merge_uncertain(result, online_lyric_search.lookup_online(words))
        print(json.dumps(result))
