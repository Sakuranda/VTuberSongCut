"""Tests for biliup Web UI gateway: UI chunk patching and optional source-file deletion."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import httpx

from studio.biliup_gateway import (
    delete_session_with_files,
    inject_html_polyfills,
    patch_sessions_chunk,
)


def _setup_biliup_db(rec_root: Path) -> Path:
    data_dir = rec_root / "data" / "index"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = rec_root / "data" / "data.sqlite3"
    con = sqlite3.connect(db_file)
    with con:
        con.execute("""
            CREATE TABLE stream_sessions (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                date TEXT NOT NULL,
                live_cover_path TEXT NOT NULL,
                streamer_id INTEGER,
                started_at INTEGER,
                ended_at INTEGER,
                retain_until INTEGER,
                kind TEXT NOT NULL DEFAULT 'source'
            )
        """)
        con.execute("""
            CREATE TABLE segments (
                id INTEGER PRIMARY KEY,
                session_id INTEGER NOT NULL REFERENCES stream_sessions(id) ON DELETE CASCADE,
                path TEXT NOT NULL,
                container TEXT NOT NULL,
                state TEXT NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER,
                bytes INTEGER,
                index_path TEXT,
                danmaku_path TEXT,
                gap_before_ms INTEGER NOT NULL DEFAULT 0,
                pin_count INTEGER NOT NULL DEFAULT 0,
                delete_after INTEGER,
                recorded_at_ms INTEGER
            )
        """)
        con.execute("""
            CREATE TABLE filelist (
                id INTEGER PRIMARY KEY,
                file TEXT NOT NULL,
                session_id INTEGER NOT NULL REFERENCES stream_sessions(id) ON DELETE CASCADE
            )
        """)
    con.close()
    return db_file


def test_patch_sessions_chunk_injects_delete_files_button_and_preserves_js():
    sample = (
        'let x={};'
        'el=async e=>{ee(e.id);try{await (0,b.deleteSession)(e.id),await F(),'
        'H(t=>t.filter(t=>t.id!==e.id)),f.Toast.success({content:"已删除场次历史",duration:2})}'
        'catch(e){e instanceof N.ReportedError||f.Toast.error({content:`删除失败：${e instanceof Error?e.message:String(e)}`,duration:4})}'
        'finally{ee(null)}};'
        'let cols=[{title:"开播时间",dataIndex:"started_at",render:e=>new Date(e).toLocaleString()},'
        '{title:"",dataIndex:"replay",fixed:"right",width:v("clip.edit")?128:72,'
        'render:(e,s)=>(0,t.jsxs)("div",{className:I.default.actions,children:['
        'S&&(s.segment_count>0||"group"===s.kind)?(0,t.jsx)(a.default,{href:(0,y.recordingEditorHref)(s.id),className:I.default.replayLink,children:"剪辑"}):null,'
        'v("clip.edit")?(0,t.jsx)(d.Popconfirm,{title:"删除这场直播历史？",'
        'content:"group"===s.kind?"删除合并场次及其新建工作台记录，原始场次、录像和旧工作台记录保留。正在录制或有未完成任务时无法删除。":"会删除回看时间轴、标记和切片记录；原始录像、切片与合成文件保留在磁盘。正在录制或有未完成任务时无法删除。",'
        'okText:"删除历史",okType:"danger",onConfirm:()=>el(s),'
        'children:(0,t.jsx)(r.Button,{size:"small",theme:"borderless",type:"danger",icon:(0,t.jsx)(h.IconDeleteStroked,{}),"aria-label":`删除 ${s.streamer_name} 的场次历史`,loading:Y===s.id,disabled:null!==Y})}):null]})}];'
    )
    patched, changed = patch_sessions_chunk(sample)
    assert changed is True
    assert "delete_files=1" in patched
    assert "删原文件" in patched
    assert "确定连同磁盘原文件一起删除？" in patched
    assert "sorter:(e,t)=>(e.started_at??0)-(t.started_at??0)" in patched
    # Idempotent
    patched2, changed2 = patch_sessions_chunk(patched)
    assert changed2 is False
    assert patched2 == patched


def test_inject_html_polyfills():
    html = "<!DOCTYPE html><html><head><title>biliup</title></head><body></body></html>"
    out, changed = inject_html_polyfills(html)
    assert changed is True
    assert "crypto.randomUUID" in out
    _, changed2 = inject_html_polyfills(out)
    assert changed2 is False


def test_delete_session_with_files_removes_exclusive_files_and_protects_shared_or_active(tmp_path):
    rec_root = tmp_path / "biliup"
    db_file = _setup_biliup_db(rec_root)

    # Create files for session 10 (exclusive video + index + xml + protect hardlink + shared video)
    vid1 = rec_root / "ii72026-12-01T20_00_00.flv"
    vid1.write_bytes(b"A" * 4096)
    xml1 = rec_root / "ii72026-12-01T20_00_00.xml"
    xml1.write_bytes(b"<i/>")
    idx1 = rec_root / "data" / "index" / "abc123.idx"
    idx1.write_bytes(b"BLUPKIDX")
    prot_dir = rec_root / ".songcut-protect"
    prot_dir.mkdir()
    (prot_dir / vid1.name).write_bytes(b"A" * 4096)

    shared_vid = rec_root / "shared.flv"
    shared_vid.write_bytes(b"S" * 2048)

    # Studio DB to verify recordings row cleanup
    studio_db = tmp_path / "studio.sqlite3"
    scon = sqlite3.connect(studio_db)
    with scon:
        scon.execute("CREATE TABLE recordings (id TEXT PRIMARY KEY, root TEXT, name TEXT)")
        scon.execute("INSERT INTO recordings VALUES ('id1', ?, ?)", (str(rec_root.resolve()), vid1.name))
        scon.execute("INSERT INTO recordings VALUES ('id2', ?, ?)", (str(rec_root.resolve()), shared_vid.name))
    scon.close()

    con = sqlite3.connect(db_file)
    with con:
        con.execute(
            "INSERT INTO stream_sessions VALUES (10, 'ii7', 'https://live.bilibili.com/3797243', '测试场', '2026-12-01T12:00:00Z', '', 1, 1000, 2000, NULL, 'source')"
        )
        con.execute(
            "INSERT INTO stream_sessions VALUES (11, 'ii7', 'https://live.bilibili.com/3797243', '另一场', '2026-12-02T12:00:00Z', '', 1, 3000, 4000, NULL, 'source')"
        )
        con.execute(
            "INSERT INTO stream_sessions VALUES (12, 'ii7', 'https://live.bilibili.com/3797243', '录制中', '2026-12-03T12:00:00Z', '', 1, 5000, NULL, NULL, 'source')"
        )
        con.execute(
            "INSERT INTO segments VALUES (1, 10, ?, 'flv', 'finished', 0, 1000, 4096, 'data/index/abc123.idx', NULL, 0, 0, NULL, 1000)",
            (vid1.name,),
        )
        con.execute(
            "INSERT INTO segments VALUES (2, 10, ?, 'flv', 'finished', 1000, 2000, 2048, NULL, NULL, 0, 0, NULL, 2000)",
            (shared_vid.name,),
        )
        con.execute(
            "INSERT INTO segments VALUES (3, 11, ?, 'flv', 'finished', 0, 1000, 2048, NULL, NULL, 0, 0, NULL, 3000)",
            (shared_vid.name,),
        )
        con.execute("INSERT INTO filelist VALUES (1, ?, 10)", (vid1.name,))
    con.close()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me":
            if request.headers.get("cookie") != "sid=ok":
                return httpx.Response(401, json={"message": "unauthorized"})
            return httpx.Response(200, json={"id": 1, "permissions": ["clip.edit", "file.view"]})
        if request.method == "DELETE" and request.url.path == "/v1/sessions/10":
            c = sqlite3.connect(db_file)
            with c:
                c.execute("PRAGMA foreign_keys = ON")
                c.execute("DELETE FROM stream_sessions WHERE id=10")
            c.close()
            return httpx.Response(204)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)

    # 1. Unauthorized rejected without touching files
    st, _, _ = delete_session_with_files(
        upstream_url="http://127.0.0.1:19159",
        recordings_root=rec_root,
        session_id=10,
        forward_headers={},
        studio_db_path=studio_db,
        transport=transport,
    )
    assert st == 401
    assert vid1.is_file()

    # 2. Active recording session rejected with 409
    st_active, _, _ = delete_session_with_files(
        upstream_url="http://127.0.0.1:19159",
        recordings_root=rec_root,
        session_id=12,
        forward_headers={"cookie": "sid=ok"},
        studio_db_path=studio_db,
        transport=transport,
    )
    assert st_active == 409

    # 3. Authorized delete removes exclusive vid1 + xml1 + idx1 + protect hardlink, keeps shared_vid
    st_ok, _, body = delete_session_with_files(
        upstream_url="http://127.0.0.1:19159",
        recordings_root=rec_root,
        session_id=10,
        forward_headers={"cookie": "sid=ok"},
        studio_db_path=studio_db,
        transport=transport,
    )
    assert st_ok == 200
    parsed = json.loads(body.decode("utf-8"))
    assert parsed["ok"] is True
    assert parsed["deleted_files"] == [vid1.name]
    assert not vid1.exists()
    assert not xml1.exists()
    assert not idx1.exists()
    assert not (prot_dir / vid1.name).exists()
    assert shared_vid.is_file()

    scon = sqlite3.connect(studio_db)
    rem = [r[0] for r in scon.execute("SELECT name FROM recordings").fetchall()]
    scon.close()
    assert rem == [shared_vid.name]
