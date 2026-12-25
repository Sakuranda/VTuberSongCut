import json
import sqlite3

from studio.characters import CharacterCreate, CharacterRegistry, CharacterUpdate
from studio.store import Store


def test_character_registry_syncs_three_biliup_rooms_and_isolates_non_ii7_defaults(tmp_path, monkeypatch):
    rec_root = tmp_path / "biliup"
    (rec_root / "data").mkdir(parents=True)
    bili_db = rec_root / "data" / "data.sqlite3"
    con = sqlite3.connect(bili_db)
    with con:
        con.execute(
            "CREATE TABLE livestreamers (id INTEGER PRIMARY KEY, url TEXT, remark TEXT, filename_prefix TEXT)"
        )
        con.executemany(
            "INSERT INTO livestreamers VALUES (?, ?, ?, ?)",
            [
                (1, "https://live.bilibili.com/3797243", "ii7", None),
                (2, "https://live.bilibili.com/876328", "94000", None),
                (3, "https://live.bilibili.com/27798210", "ssb", None),
            ],
        )
    con.close()

    monkeypatch.setenv("SONGCUT_RECORDINGS", str(rec_root))
    monkeypatch.setenv("SONGCUT_AUTO_MODEL_ID", "model-ii7-v3")
    monkeypatch.setenv("SONGCUT_AUTO_PATTERN", "ii7*")

    store = Store(tmp_path / "studio.sqlite3")
    with store.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS publish_defaults (id INTEGER PRIMARY KEY, data TEXT)")
        db.execute(
            "INSERT INTO publish_defaults VALUES (1, ?)",
            (
                json.dumps(
                    {
                        "description": "喜欢请关注最可爱的Yukirii7\nii7直播间：3797243",
                        "tags": ["虚拟主播", "翻唱", "直播切片", "ii7"],
                        "tid": 31,
                        "account": "2",
                        "title_template": "【ii7】{title}{lyric}（{short_date}）",
                        "cover_pre_prompt": "ii7 浅金长直发立绘设定",
                        "auto_identify": True,
                        "include_lyrics": True,
                        "auto_cover": True,
                    },
                    ensure_ascii=False,
                ),
            ),
        )

    registry = CharacterRegistry(store, recordings_root=rec_root)
    chars = {c.id: c for c in registry.all()}
    assert list(chars.keys()) == ["ii7", "94000", "ssb"]

    # 1. ii7 migrates legacy model, auto_detect, scene filter, description, tags, and cover_pre_prompt
    ii7 = chars["ii7"]
    assert ii7.name == "ii7" and ii7.performer == "ii7"
    assert ii7.detector_model_id == "model-ii7-v3"
    assert ii7.auto_detect is True and ii7.use_scene_filter is True
    assert "Yukirii7" in ii7.description
    assert ii7.title_template == "【ii7】{title}{lyric}（{short_date}）"
    assert ii7.cover_pre_prompt == "ii7 浅金长直发立绘设定"
    assert ii7.account == "2"

    # 2. 94000 (玖肆仟) and ssb (刷刷堡QwQ) have isolated identity, clean bio/tags/pre_prompt, and shared account
    c94 = chars["94000"]
    assert c94.name == "玖肆仟" and c94.performer == "玖肆仟" and c94.prefix == "94000"
    assert c94.room_url == "https://live.bilibili.com/876328"
    assert c94.detector_model_id is None and c94.auto_detect is False and c94.use_scene_filter is False
    assert c94.description == "" and c94.cover_pre_prompt == ""
    assert "ii7" not in c94.tags and "玖肆仟" in c94.tags
    assert c94.title_template == "【{performer}】{title}{lyric}（{short_date}）"
    assert c94.account == "2"

    ssb = chars["ssb"]
    assert ssb.name == "刷刷堡QwQ" and ssb.performer == "刷刷堡QwQ" and ssb.prefix == "ssb"
    assert ssb.room_url == "https://live.bilibili.com/27798210"
    assert ssb.detector_model_id is None and ssb.auto_detect is False and ssb.use_scene_filter is False
    assert ssb.description == "" and ssb.cover_pre_prompt == ""
    assert "ii7" not in ssb.tags and "刷刷堡QwQ" in ssb.tags

    # 3. Filename matching handles numeric prefixes like 940002026-... accurately
    assert registry.match_filename("ii72026-12-24T20_28_07.flv").id == "ii7"
    assert registry.match_filename("940002026-12-26T20_00_00.flv").id == "94000"
    assert registry.match_filename("ssb2026-12-25T22_24_58.flv").id == "ssb"
    assert registry.match_filename("other2026-12-25.flv") is None


def test_character_crud_preserves_user_edits_across_resync(tmp_path):
    store = Store(tmp_path / "studio.sqlite3")
    registry = CharacterRegistry(store, recordings_root=tmp_path / "empty")
    created = registry.create(
        CharacterCreate(
            id="ssb",
            name="刷刷堡",
            performer="刷刷堡",
            prefix="ssb",
            room_url="https://live.bilibili.com/27798210",
            description="关注刷刷堡喵",
        )
    )
    assert created.id == "ssb" and created.performer == "刷刷堡"

    updated = registry.update("ssb", CharacterUpdate(auto_detect=True, detector_model_id="ssb-v1"))
    assert updated.auto_detect is True and updated.detector_model_id == "ssb-v1"

    # Re-syncing from biliup must not overwrite user-edited name, description, or bound model
    registry.sync_from_biliup([{"id": 3, "url": "https://live.bilibili.com/27798210", "remark": "ssb", "filename_prefix": None}])
    after = registry.get("ssb")
    assert after.name == "刷刷堡"
    assert after.description == "关注刷刷堡喵"
    assert after.detector_model_id == "ssb-v1"
    assert after.biliup_streamer_id == 3


def test_per_character_detection_performer_and_scene_filter_isolation(tmp_path, monkeypatch):
    import os
    from threading import Lock
    from types import SimpleNamespace
    import pytest
    from studio.adapters.autoslicer import AutoSlicerDetector
    from studio.config import Settings
    from studio.domain import Clip
    from studio.jobs import JobRunner
    from studio.recordings import Recordings
    from studio.service import Studio
    from studio.song_titles import TITLE_FORMAT, render_title

    folder = tmp_path / "recordings"
    folder.mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(folder))
    monkeypatch.setenv("SONGCUT_PERFORMER", "yukirii7")

    cfg = Settings(tmp_path, tmp_path / "data", tmp_path / "engine", tmp_path / "voice.pt")
    store = Store(cfg.data / "studio.sqlite3")
    registry = CharacterRegistry(store, recordings_root=folder)
    registry.create(
        CharacterCreate(
            id="ii7",
            name="ii7",
            performer="ii7",
            prefix="ii7",
            detector_model_id="ii7-model",
            auto_detect=True,
            use_scene_filter=True,
        )
    )
    registry.create(
        CharacterCreate(
            id="ssb",
            name="刷刷堡QwQ",
            performer="刷刷堡QwQ",
            prefix="ssb",
            detector_model_id=None,
            auto_detect=False,
            use_scene_filter=False,
        )
    )
    registry.create(
        CharacterCreate(
            id="94000",
            name="玖肆仟",
            performer="玖肆仟",
            prefix="94000",
            detector_model_id="94000-model",
            auto_detect=True,
            use_scene_filter=False,
        )
    )

    media = SimpleNamespace(ffmpeg="ffmpeg", probe=lambda p: (90000, True), source_fps=lambda p: 30)
    resolved_models = []
    lib = SimpleNamespace(
        resolve=lambda name: (resolved_models.append(name) or SimpleNamespace(metadata={}), cfg.checkpoint)
    )
    runner = JobRunner(store)
    studio_svc = Studio(cfg.data, store, runner, None, media)
    filtered_files = []

    def fake_filter(source, clips):
        filtered_files.append(source.name)
        return clips

    recs = Recordings(
        cfg, store, lib, media, studio_svc, SimpleNamespace(jobs=lambda: []), Lock(), None, fake_filter,
        characters=registry,
    )
    try:
        for fname in ("ii72026-12-25T20_00_00.mp4", "ssb2026-12-25T22_24_58.mp4", "940002026-12-26T20_00_00.mp4"):
            p = folder / fname
            p.write_bytes(b"video")
            os.utime(p, (1000, 1000))
        recs.scan()
        items = {r["name"]: r for r in recs.listing()["items"]}
        assert items["ii72026-12-25T20_00_00.mp4"]["character_id"] == "ii7"
        assert items["ssb2026-12-25T22_24_58.mp4"]["character_id"] == "ssb"
        assert items["ssb2026-12-25T22_24_58.mp4"]["character_name"] == "刷刷堡QwQ"
        assert items["940002026-12-26T20_00_00.mp4"]["character_id"] == "94000"

        # ssb has no bound model yet: clicking process gives a clear character-specific error
        with pytest.raises(ValueError, match="刷刷堡QwQ"):
            recs.process(items["ssb2026-12-25T22_24_58.mp4"]["id"])

        # Opening ssb project does NOT pre-select ii7's model, and rendering title uses 刷刷堡QwQ (NOT yukirii7!)
        ssb_proj = recs.open(items["ssb2026-12-25T22_24_58.mp4"]["id"])
        assert ssb_proj.detector_model_id is None
        ssb_title = render_title(
            TITLE_FORMAT, ssb_proj, Clip(start_ms=0, end_ms=5000, title="晴天"), default_performer="刷刷堡QwQ"
        )
        assert ssb_title == "【刷刷堡QwQ】晴天（26.12.25）"

        # Running detection on 94000 uses 94000-model, skips ii7 scene filter, and stamps performer="玖肆仟"
        monkeypatch.setattr(
            AutoSlicerDetector,
            "detect",
            lambda *a, **kw: [Clip(start_ms=1000, end_ms=15000, title="演唱片段 1", detection="autoslicer")],
        )
        monkeypatch.setattr(Recordings, "_export", lambda self, project, clip: tmp_path / f"{clip.id}.mp4")
        c94_id = items["940002026-12-26T20_00_00.mp4"]["id"]
        recs.process(c94_id)
        recs._run(c94_id, "job-94000")
        assert resolved_models == ["94000-model"]
        assert filtered_files == []  # ii7's game HUD scene filter was NOT applied to 94000!
        c94_proj = store.get(c94_id)
        assert c94_proj.clips[0].performer == "玖肆仟"
    finally:
        runner.close()


def test_per_character_publishing_templates_and_cover_presets_are_isolated(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from studio import cover
    from studio.config import Settings
    from studio.domain import Clip, Project
    from studio.jobs import JobRunner
    from studio.publishing import CoverPresetUpdate, Defaults, Publishing

    rec_root = tmp_path / "recordings"
    rec_root.mkdir()
    monkeypatch.setenv("SONGCUT_RECORDINGS", str(rec_root))
    monkeypatch.setenv("SONGCUT_PERFORMER", "yukirii7")

    cfg = Settings(tmp_path, tmp_path / "data", tmp_path / "engine", tmp_path / "voice.pt")
    store = Store(cfg.data / "studio.sqlite3")

    # Pre-seed legacy global preset image to verify automatic migration to ii7 ONLY (never to ssb/94000)
    legacy_presets = cfg.data / "cover-presets"
    legacy_presets.mkdir(parents=True)
    (legacy_presets / "abcdef0123456789.jpg").write_bytes(b"ii7-avatar-jpg")
    (legacy_presets / "manifest.json").write_text(
        json.dumps([{"id": "abcdef0123456789", "label": "ii7立绘"}], ensure_ascii=False), encoding="utf-8"
    )

    registry = CharacterRegistry(store, recordings_root=rec_root)
    registry.create(
        CharacterCreate(
            id="ii7",
            name="ii7",
            performer="ii7",
            prefix="ii7",
            title_template="【ii7】{title}{lyric}（{short_date}）",
            description="ii7专属简介",
            tags=["虚拟主播", "ii7"],
            cover_pre_prompt="ii7金色长发设定",
            auto_cover=False,
            auto_identify=False,
        )
    )
    registry.create(
        CharacterCreate(
            id="ssb",
            name="刷刷堡QwQ",
            performer="刷刷堡QwQ",
            prefix="ssb",
            room_url="https://live.bilibili.com/27798210",
            description="刷刷堡专属简介",
            tags=["虚拟主播", "刷刷堡QwQ"],
            copyright=2,
            auto_cover=False,
            auto_identify=False,
        )
    )

    runner = JobRunner(store)
    media = SimpleNamespace(ffmpeg="ffmpeg")
    pub = Publishing(cfg, store, media, runner, characters=registry)
    monkeypatch.setattr(cover, "snapshot", lambda ffmpeg, video, dest, dur: dest.write_bytes(b"snap"))
    try:
        # Update ssb cover pre-prompt independently
        pub.save_cover_preset(CoverPresetUpdate(cover_pre_prompt="刷刷堡专属双马尾立绘设定"), character_id="ssb")
        assert pub.settings("ssb").cover_pre_prompt == "刷刷堡专属双马尾立绘设定"
        assert pub.settings("ii7").cover_pre_prompt == "ii7金色长发设定"

        # Save custom settings for ssb via save_settings(character_id="ssb")
        pub.save_settings(
            Defaults(
                title_template="【{performer}】{title}{lyric}（{short_date}）",
                description="刷刷堡更新后简介",
                tags=["歌回", "刷刷堡QwQ"],
                tid=31,
                account="2",
                copyright=1,
                auto_cover=False,
                auto_identify=False,
            ),
            character_id="ssb",
        )

        # Create projects & export drafts for both ii7 and ssb
        ii7_clip = Clip(start_ms=0, end_ms=10000, title="花海")
        ii7_proj = Project(
            name="ii72026-12-24T20_28_07",
            source_name="ii72026-12-24T20_28_07.flv",
            source_file=str(rec_root / "ii72026-12-24T20_28_07.flv"),
            duration_ms=30000,
            clips=[ii7_clip],
        )
        store.create(ii7_proj)
        ii7_mp4 = tmp_path / "ii7.mp4"
        ii7_mp4.write_bytes(b"mp4")
        pub.on_export(ii7_proj, ii7_clip, ii7_mp4)

        ssb_clip = Clip(start_ms=0, end_ms=10000, title="搁浅")
        ssb_proj = Project(
            name="ssb2026-12-25T22_24_58",
            source_name="ssb2026-12-25T22_24_58.flv",
            source_file=str(rec_root / "ssb2026-12-25T22_24_58.flv"),
            duration_ms=30000,
            clips=[ssb_clip],
        )
        store.create(ssb_proj)
        ssb_mp4 = tmp_path / "ssb.mp4"
        ssb_mp4.write_bytes(b"mp4")
        pub.on_export(ssb_proj, ssb_clip, ssb_mp4)

        listing = pub.listing()
        by_char = {d["character_id"]: d for d in listing["items"]}
        assert by_char["ii7"]["title"] == "【ii7】花海（26.12.24）"
        assert by_char["ii7"]["description"] == "ii7专属简介"
        assert by_char["ii7"]["tags"] == ["虚拟主播", "ii7"]

        assert by_char["ssb"]["character_name"] == "刷刷堡QwQ"
        assert by_char["ssb"]["title"] == "【刷刷堡QwQ】搁浅（26.12.25）"
        assert by_char["ssb"]["description"] == "刷刷堡更新后简介"
        assert by_char["ssb"]["tags"] == ["歌回", "刷刷堡QwQ"]

        # Verify preset image migration: ii7 gets the legacy preset image, ssb has empty preset_images!
        chars_in_listing = {c["id"]: c for c in listing["characters"]}
        assert len(chars_in_listing["ii7"]["preset_images"]) == 1
        assert chars_in_listing["ssb"]["preset_images"] == []

        # Verify AI cover generation passes each character's own pre_prompt, character_name, and preset_images
        captured_calls = []

        def fake_cover_gen(exe, frame, dest, prompt, title, **kw):
            captured_calls.append((title, kw))
            dest.write_bytes(b"ai-cover")
            return ""

        monkeypatch.setattr(cover, "generate", fake_cover_gen)
        with store.connect() as db:
            ssb_raw = json.loads(
                db.execute("SELECT data FROM drafts WHERE id=?", (by_char["ssb"]["id"],)).fetchone()[0]
            )
            ii7_raw = json.loads(
                db.execute("SELECT data FROM drafts WHERE id=?", (by_char["ii7"]["id"],)).fetchone()[0]
            )
        pub._generate(ssb_raw, ["codex"])
        pub._generate(ii7_raw, ["codex"])

        ssb_call = captured_calls[0][1]
        assert ssb_call.get("pre_prompt") == "刷刷堡专属双马尾立绘设定"
        assert ssb_call.get("character_name") == "刷刷堡QwQ"
        assert "preset_images" not in ssb_call and "character_image" not in ssb_call

        ii7_call = captured_calls[1][1]
        assert ii7_call.get("pre_prompt") == "ii7金色长发设定"
        assert ii7_call.get("character_name") == "ii7"
        assert len(ii7_call.get("preset_images", [])) == 1
    finally:
        pub.close()
        runner.close()


