"""Exercise the actual image conversion with synthetic media and a fake Codex CLI."""
import os
import subprocess
import sys
import tempfile
from textwrap import dedent

import imageio_ffmpeg
import pytest

from studio import cover


@pytest.fixture
def ffmpeg(monkeypatch):
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    monkeypatch.setenv("SONGCUT_FFMPEG", exe)
    return exe


def encode(exe, path, source):
    subprocess.run([exe, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", source,
                    "-frames:v", "1", str(path)], check=True)


def pixels(ffmpeg, image):
    assert image.read_bytes().startswith(b"\xff\xd8\xff")
    assert image.stat().st_size <= 1024 * 1024
    rgb = subprocess.check_output(
        [ffmpeg, "-nostdin", "-v", "error", "-i", str(image), "-frames:v", "1",
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    assert len(rgb) == 1280 * 720 * 3
    return rgb


def fake_cli(tmp_path, monkeypatch, script):
    if os.name != "posix":
        pytest.skip("executable test scripts require POSIX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("SONGCUT_TEST_SECRET", "test-only")
    exe = tmp_path / "mock codex"
    exe.write_text(f"#!{sys.executable}\n" + dedent("""
        import os, sys, shutil, time
        from pathlib import Path
        args = sys.argv[1:]
        work = Path.cwd()
        assert args == ["exec", "--skip-git-repo-check", "--ephemeral", "--sandbox",
                        "workspace-write", "-C", str(work), "-i", str(work / "frame.jpg"),
                        "-o", str(work / "reply.json"), "-"]
        assert "SONGCUT_TEST_SECRET" not in os.environ
        assert (work / "frame.jpg").is_file()
        prompt = sys.stdin.buffer.read().decode("utf-8")
    """) + dedent(script), encoding="utf-8")
    exe.chmod(0o700)
    return str(exe)


def test_snapshot_uses_the_middle_of_the_export(tmp_path, ffmpeg):
    video, dest = tmp_path / "clip.mp4", tmp_path / "frame.jpg"
    subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=320x180:d=0.5[r];color=c=blue:s=320x180:d=1.5[b];[r][b]concat=n=2",
                    str(video)], check=True)
    cover.snapshot(ffmpeg, video, dest, 2000)
    assert pixels(ffmpeg, dest)[2] > 230


def test_snapshot_keeps_entire_portrait_frame_and_retries_short_clips(tmp_path, ffmpeg):
    video, dest = tmp_path / "片段.mp4", tmp_path / "reviews" / "frame.jpg"
    encode(ffmpeg, video, "color=c=red:s=160x240:d=0.1")
    cover.snapshot(ffmpeg, video, dest, 60000)
    rgb = pixels(ffmpeg, dest)
    assert rgb[0] < 10
    assert rgb[(360 * 1280 + 640) * 3] > 230
    before = dest.read_bytes()
    with pytest.raises(RuntimeError):
        cover.snapshot(ffmpeg, tmp_path / "missing.mp4", dest, 100)
    assert dest.read_bytes() == before


@pytest.mark.parametrize(("reply", "expected"), [
    ('{"song_title": "静夜"}', "静夜"), ("not valid JSON", ""), ('{"song_title": ""}', ""),
])
def test_codex_generates_cover_in_private_workspace(tmp_path, ffmpeg, monkeypatch, reply, expected):
    frame, dest = tmp_path / "unused-in-prompt.jpg", tmp_path / "cover.jpg"
    encode(ffmpeg, frame, "color=c=red:s=160x240")
    art = tmp_path / "fake result.png"
    encode(ffmpeg, art, "color=c=blue:s=320x200")
    exe = fake_cli(tmp_path, monkeypatch, f"""
        assert "海边" in prompt and "《静夜》" in prompt and "imagegen" in prompt
        assert "unused-in-prompt" not in prompt
        shutil.copyfile({str(art)!r}, "cover.png")
        Path("reply.json").write_text({reply!r}, encoding="utf-8")
    """)
    assert cover.generate(exe, frame, dest, "海边", "《静夜》") == expected
    assert pixels(ffmpeg, dest)[2] > 230
    assert not list(tmp_path.glob("songcut-cover-*"))


@pytest.mark.parametrize("script", [
    'print("not-for-client", file=sys.stderr); sys.exit(1)',
    'Path("cover.png").symlink_to("frame.jpg")',
    'Path("cover.png").write_text("not-an-image")',
    'Path("reply.json").write_text("{}")',
])
def test_failed_generation_never_replaces_existing_cover_or_echoes_stderr(tmp_path, monkeypatch, script):
    frame, dest = tmp_path / "frame.jpg", tmp_path / "cover.jpg"
    frame.write_bytes(b"sample")
    dest.write_bytes(b"previous")
    exe = fake_cli(tmp_path, monkeypatch, script)
    with pytest.raises(RuntimeError) as error:
        cover.generate(exe, frame, dest, "", "")
    assert "not-for-client" not in str(error.value)
    assert dest.read_bytes() == b"previous"
    assert not list(tmp_path.glob("songcut-cover-*"))


def test_timeout_cleans_up_the_generation(tmp_path, monkeypatch):
    monkeypatch.setattr(cover, "_CODEX_TIMEOUT", .4)
    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"sample")
    exe = fake_cli(tmp_path, monkeypatch, "time.sleep(30)")
    with pytest.raises(RuntimeError, match="超时"):
        cover.generate(exe, frame, tmp_path / "cover.jpg", "", "")
    assert not list(tmp_path.glob("songcut-cover-*"))


def test_diagnostics_bound_and_redact_cli_output(tmp_path, monkeypatch, caplog):
    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"sample")
    exe = fake_cli(tmp_path, monkeypatch, '''
        print("diagnostic " * 600, file=sys.stderr)
        print("Authorization: Bearer topsecret", file=sys.stderr)
        print("/private/token.txt", file=sys.stderr)
        sys.exit(7)
    ''')
    with pytest.raises(RuntimeError):
        cover.generate(exe, frame, tmp_path / "cover.jpg", "", "")
    details = next(record.cover_job for record in caplog.records if hasattr(record, "cover_job"))
    assert details["exit_code"] == 7 and details["elapsed_ms"] >= 0 and not details["timeout"]
    assert details["candidate_count"] == 0 and details["rejection_reason"]
    assert 0 < len(details["stderr"]) <= 1024 and "topsecret" not in caplog.text and "/private/" not in caplog.text


def test_reported_cover_file_must_stay_in_workdir(tmp_path):
    work = tmp_path / "job"
    work.mkdir()
    (tmp_path / "external.png").write_bytes(b"outside")
    (work / "reply.json").write_text('{"cover_file":"../external.png"}')
    with pytest.raises(RuntimeError):
        cover._find_artwork(work, "antigravity")
    (work / "result.png").write_bytes(b"inside")
    (work / "reply.json").write_text('{"cover_file":"result.png"}')
    assert cover._find_artwork(work, "antigravity") == work / "result.png"


@pytest.mark.parametrize(("stdout_payload", "expected"), [
    ('{"status":"SUCCESS","structured_output":{"song_title":"晴天"}}', "晴天"),
    ('{"status":"SUCCESS","response":"Done\\n{\\"song_title\\":\\"夜曲\\"}"}', "夜曲"),
    ('{"status":"SUCCESS","structured_output":{"song_title":""}}', ""),
])
def test_antigravity_generates_cover_from_jpg_output_and_json_envelope(
    tmp_path, ffmpeg, monkeypatch, stdout_payload, expected
):
    if os.name != "posix":
        pytest.skip("executable test scripts require POSIX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("SONGCUT_TEST_SECRET", "test-only")
    frame, dest = tmp_path / "frame-src.jpg", tmp_path / "cover.jpg"
    encode(ffmpeg, frame, "color=c=red:s=160x240")
    art = tmp_path / "generated.jpg"
    encode(ffmpeg, art, "color=c=green:s=320x180")
    exe = tmp_path / "mock-agy"
    exe.write_text(f"#!{sys.executable}\n" + dedent(f"""
        import os, sys, shutil
        from pathlib import Path
        args = sys.argv[1:]
        assert "--dangerously-skip-permissions" in args
        assert "--output-format" in args and "json" in args
        assert "-p" in args
        prompt = args[args.index("-p") + 1]
        assert "舞台" in prompt and "image-generator" in prompt
        assert "SONGCUT_TEST_SECRET" not in os.environ
        assert os.environ.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true"
        work = Path.cwd()
        assert (work / "frame.jpg").is_file()
        shutil.copyfile({str(art)!r}, work / "cover.jpg")
        print({stdout_payload!r})
    """), encoding="utf-8")
    exe.chmod(0o700)
    assert cover.generate(str(exe), frame, dest, "舞台", "《晴天》", provider="antigravity") == expected
    assert pixels(ffmpeg, dest)[1] > 100
    assert not list(tmp_path.glob("songcut-cover-*"))


def test_antigravity_rejects_unmodified_frame_copy_as_cover(tmp_path, ffmpeg, monkeypatch):
    if os.name != "posix":
        pytest.skip("executable test scripts require POSIX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    frame, dest = tmp_path / "frame-src.jpg", tmp_path / "cover.jpg"
    encode(ffmpeg, frame, "color=c=red:s=160x240")
    dest.write_bytes(b"existing-cover")
    exe = tmp_path / "mock-agy-cheat"
    exe.write_text(f"#!{sys.executable}\n" + dedent("""
        import shutil
        from pathlib import Path
        shutil.copyfile("frame.jpg", "cover.jpg")
        print('{"status":"SUCCESS","structured_output":{"song_title":""}}')
    """), encoding="utf-8")
    exe.chmod(0o700)
    with pytest.raises(RuntimeError, match="Antigravity"):
        cover.generate(str(exe), frame, dest, "", "", provider="antigravity")
    assert dest.read_bytes() == b"existing-cover"


def test_antigravity_iterative_feedback_passes_previous_cover_and_rejects_unmodified_previous(
    tmp_path, ffmpeg, monkeypatch
):
    if os.name != "posix":
        pytest.skip("executable test scripts require POSIX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    frame, prev, dest = tmp_path / "frame.jpg", tmp_path / "prev.jpg", tmp_path / "cover.jpg"
    encode(ffmpeg, frame, "color=c=red:s=160x240")
    encode(ffmpeg, prev, "color=c=blue:s=320x180")
    revised = tmp_path / "revised.jpg"
    encode(ffmpeg, revised, "color=c=yellow:s=320x180")
    exe = tmp_path / "mock-agy-revise"
    exe.write_text(f"#!{sys.executable}\n" + dedent(f"""
        import sys, shutil
        from pathlib import Path
        args = sys.argv[1:]
        prompt = args[args.index("-p") + 1]
        work = Path.cwd()
        assert (work / "frame.jpg").is_file()
        assert (work / "previous_cover.jpg").is_file()
        assert "把歌名放大" in prompt and "previous_cover.jpg" in prompt
        shutil.copyfile({str(revised)!r}, work / "cover.jpg")
        print('{{"status":"SUCCESS","structured_output":{{"song_title":""}}}}')
    """), encoding="utf-8")
    exe.chmod(0o700)
    cover.generate(
        str(exe),
        frame,
        dest,
        "舞台灯光",
        "《做你的猫》",
        provider="antigravity",
        feedback="把歌名放大",
        previous_cover=prev,
    )
    rgb = pixels(ffmpeg, dest)
    assert rgb[0] > 200 and rgb[1] > 200


def test_antigravity_fast_path_requires_local_artifact(
    tmp_path, ffmpeg, monkeypatch
):
    if os.name != "posix":
        pytest.skip("executable test scripts require POSIX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    frame, dest = tmp_path / "frame.jpg", tmp_path / "cover.jpg"
    encode(ffmpeg, frame, "color=c=red:s=160x240")
    brain_dir = tmp_path / ".gemini" / "antigravity-cli" / "brain" / "conv-123"
    brain_dir.mkdir(parents=True)
    brain_img = brain_dir / "fast_cover.jpg"
    encode(ffmpeg, brain_img, "color=c=green:s=640x360")
    outside_img = tmp_path / "outside.jpg"
    encode(ffmpeg, outside_img, "color=c=blue:s=640x360")

    exe = tmp_path / "mock-agy-fast"
    payload = '{"status":"SUCCESS","response":"COVER_PATH: ' + str(brain_img) + '"}'
    exe.write_text(f"#!{sys.executable}\n" + dedent(f"""
        import sys
        args = sys.argv[1:]
        assert "--model" not in args
        assert "--effort" not in args
        assert "--json-schema" not in args
        prompt = args[args.index("-p") + 1]
        assert "保持默认高质量模型" in prompt
        print({payload!r})
    """), encoding="utf-8")
    exe.chmod(0o700)

    with pytest.raises(RuntimeError, match="没有输出封面图片"):
        cover.generate(str(exe), frame, dest, "舞台", "【ii7】情花", provider="antigravity", need_song_title=False)
    assert not dest.exists()

    bad_exe = tmp_path / "mock-agy-outside"
    bad_payload = '{"status":"SUCCESS","response":"COVER_PATH: ' + str(outside_img) + '"}'
    bad_exe.write_text(f"#!{sys.executable}\nprint({bad_payload!r})\n", encoding="utf-8")
    bad_exe.chmod(0o700)
    with pytest.raises(RuntimeError, match="没有输出封面图片"):
        cover.generate(str(bad_exe), frame, tmp_path / "rejected.jpg", "", "x", provider="antigravity", need_song_title=False)


def test_cover_pre_prompt_and_character_reference_are_prepended_in_turn_one(
    tmp_path, ffmpeg, monkeypatch
):
    if os.name != "posix":
        pytest.skip("executable test scripts require POSIX")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    frame, char_raw, char_ref, dest = (
        tmp_path / "black_frame.jpg",
        tmp_path / "char_sheet.png",
        tmp_path / "char_norm.jpg",
        tmp_path / "cover.jpg",
    )
    encode(ffmpeg, frame, "color=c=black:s=320x180")
    encode(ffmpeg, char_raw, "color=c=pink:s=240x480")
    cover.normalize_reference_image(ffmpeg, char_raw, char_ref)
    assert char_ref.is_file() and char_ref.stat().st_size > 0

    generated = tmp_path / "gen_out.jpg"
    encode(ffmpeg, generated, "color=c=cyan:s=640x360")
    exe = tmp_path / "mock-agy-preprompt"
    exe.write_text(f"#!{sys.executable}\n" + dedent(f"""
        import sys, shutil
        from pathlib import Path
        args = sys.argv[1:]
        prompt = args[args.index("-p") + 1]
        work = Path.cwd()
        assert prompt.startswith("【最高优先级：第一轮前置设定（主人物外观与封面生成全局预设）】")
        assert "浅金色长直发、齐刘海、暖琥珀色眼眸" in prompt
        assert "一字不漏地放在传给 image-generator 的 Prompt 最开头" in prompt
        assert (work / "character_reference.jpg").is_file()
        assert "character_reference.jpg" in prompt
        shutil.copyfile({str(generated)!r}, work / "cover.jpg")
        print('{{"status":"SUCCESS","response":"ok"}}')
    """), encoding="utf-8")
    exe.chmod(0o700)

    cover.generate(
        str(exe),
        frame,
        dest,
        "突出演唱会氛围",
        "【ii7】做你的猫",
        provider="antigravity",
        pre_prompt="主角固定为虚拟主播 ii7：浅金色长直发、齐刘海、暖琥珀色眼眸。",
        character_image=char_ref,
        need_song_title=False,
    )
    rgb = pixels(ffmpeg, dest)
    assert rgb[1] > 180 and rgb[2] > 180

    # Multi-image preset gallery (e.g. character sheet + cover layout reference)
    style_ref = tmp_path / "style_ref.jpg"
    encode(ffmpeg, style_ref, "color=c=orange:s=320x180")
    multi_exe = tmp_path / "mock-agy-multipreset"
    multi_exe.write_text(f"#!{sys.executable}\n" + dedent(f"""
        import sys, shutil
        from pathlib import Path
        args = sys.argv[1:]
        prompt = args[args.index("-p") + 1]
        work = Path.cwd()
        assert (work / "preset_reference_1.jpg").is_file()
        assert (work / "preset_reference_2.jpg").is_file()
        assert "预设图 1（主人物正面立绘）" in prompt
        assert "预设图 2（封面排版风格参考）" in prompt
        shutil.copyfile({str(generated)!r}, work / "cover.jpg")
        print('{{"status":"SUCCESS","response":"ok"}}')
    """), encoding="utf-8")
    multi_exe.chmod(0o700)
    cover.generate(
        str(multi_exe),
        frame,
        dest,
        "舞台灯光",
        "【ii7】做你的猫",
        provider="antigravity",
        pre_prompt="主角参考【预设图 1】，构图参考【预设图 2】。",
        preset_images=[(char_ref, "主人物正面立绘"), (style_ref, "封面排版风格参考")],
        need_song_title=False,
    )
