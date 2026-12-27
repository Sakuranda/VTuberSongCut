"""Transparent reverse-proxy gateway for biliup Web UI adding optional source-file deletion."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit

import httpx

logger = logging.getLogger(__name__)

_RANDOM_UUID_POLYFILL = (
    '<script>(function(){if(typeof crypto!=="undefined"&&!crypto.randomUUID&&crypto.getRandomValues){'
    'crypto.randomUUID=function(){var b=new Uint8Array(16);crypto.getRandomValues(b);'
    'b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;'
    'var h=Array.from(b,function(x){return x.toString(16).padStart(2,"0")}).join("");'
    'return h.slice(0,8)+"-"+h.slice(8,12)+"-"+h.slice(12,16)+"-"+h.slice(16,20)+"-"+h.slice(20)};'
    '}})();</script>'
)

_TARGET_DELETE_HANDLER = (
    'el=async e=>{ee(e.id);try{await (0,b.deleteSession)(e.id),await F(),'
    'H(t=>t.filter(t=>t.id!==e.id)),f.Toast.success({content:"已删除场次历史",duration:2})}'
    'catch(e){e instanceof N.ReportedError||f.Toast.error({content:`删除失败：${e instanceof Error?e.message:String(e)}`,duration:4})}'
    'finally{ee(null)}}'
)

_REPLACEMENT_DELETE_HANDLER = (
    'el=async(e,n=!1)=>{ee(e.id);try{if(n){'
    'let s=await (0,x.apiFetch)(`/v1/sessions/${e.id}?delete_files=1`,{method:"DELETE"});'
    'await (0,x.handleResponse)(s);let l=await s.json().catch(()=>({}));'
    'await F(),H(t=>t.filter(t=>t.id!==e.id)),'
    'f.Toast.success({content:l?.message||"已删除场次记录及原文件",duration:3})'
    '}else await (0,b.deleteSession)(e.id),await F(),'
    'H(t=>t.filter(t=>t.id!==e.id)),f.Toast.success({content:"已删除场次历史",duration:2})}'
    'catch(e){e instanceof N.ReportedError||f.Toast.error({content:`删除失败：${e instanceof Error?e.message:String(e)}`,duration:4})}'
    'finally{ee(null)}}'
)

_TARGET_MAIN_ACTIONS = (
    '{title:"",dataIndex:"replay",fixed:"right",width:v("clip.edit")?128:72,'
    'render:(e,s)=>(0,t.jsxs)("div",{className:I.default.actions,children:['
    'S&&(s.segment_count>0||"group"===s.kind)?(0,t.jsx)(a.default,{href:(0,y.recordingEditorHref)(s.id),className:I.default.replayLink,children:"剪辑"}):null,'
    'v("clip.edit")?(0,t.jsx)(d.Popconfirm,{title:"删除这场直播历史？",'
    'content:"group"===s.kind?"删除合并场次及其新建工作台记录，原始场次、录像和旧工作台记录保留。正在录制或有未完成任务时无法删除。":"会删除回看时间轴、标记和切片记录；原始录像、切片与合成文件保留在磁盘。正在录制或有未完成任务时无法删除。",'
    'okText:"删除历史",okType:"danger",onConfirm:()=>el(s),'
    'children:(0,t.jsx)(r.Button,{size:"small",theme:"borderless",type:"danger",icon:(0,t.jsx)(h.IconDeleteStroked,{}),"aria-label":`删除 ${s.streamer_name} 的场次历史`,loading:Y===s.id,disabled:null!==Y})}):null]})}'
)

_REPLACEMENT_MAIN_ACTIONS = (
    '{title:"",dataIndex:"replay",fixed:"right",width:v("clip.edit")?216:72,'
    'render:(e,s)=>(0,t.jsxs)("div",{className:I.default.actions,children:['
    'S&&(s.segment_count>0||"group"===s.kind)?(0,t.jsx)(a.default,{href:(0,y.recordingEditorHref)(s.id),className:I.default.replayLink,children:"剪辑"}):null,'
    'v("clip.edit")?(0,t.jsx)(d.Popconfirm,{title:"仅删除这场直播历史记录？",'
    'content:"group"===s.kind?"删除合并场次及其新建工作台记录，原始场次、录像和旧工作台记录保留。正在录制或有未完成任务时无法删除。":"仅删除回看时间轴、标记和切片记录；原始录像文件仍保留在磁盘。",'
    'okText:"仅删记录",okType:"danger",onConfirm:()=>el(s,!1),'
    'children:(0,t.jsx)(r.Button,{size:"small",theme:"borderless",type:"danger",icon:(0,t.jsx)(h.IconDeleteStroked,{}),title:"仅删除记录（保留原文件）","aria-label":`删除 ${s.streamer_name} 的场次历史`,loading:Y===s.id,disabled:null!==Y})}):null,'
    'v("clip.edit")&&"group"!==s.kind&&!s.recording?(0,t.jsx)(d.Popconfirm,{title:"确定连同磁盘原文件一起删除？",'
    'content:`将删除「${s.title||s.streamer_name}」在 biliup 的记录，并永久删除磁盘上的 ${s.segment_count} 个原始录像文件（${(0,j.formatSize)(s.bytes)}）及索引文件，不可恢复！`,'
    'okText:"删除记录与原文件",okType:"danger",onConfirm:()=>el(s,!0),'
    'children:(0,t.jsx)(r.Button,{size:"small",theme:"light",type:"danger","aria-label":`删除 ${s.streamer_name} 的记录与原文件`,loading:Y===s.id,disabled:null!==Y,children:"删原文件"})}):null]})}'
)

_TARGET_LEGACY_ACTIONS = (
    '{title:"",dataIndex:"actions",render:(a,i)=>e?(0,t.jsx)(d.Popconfirm,{title:"删除这场直播历史？",'
    'content:"原始录像文件保留在磁盘。",okText:"删除历史",okType:"danger",'
    'onConfirm:async()=>{await l(i),await o()},'
    'children:(0,t.jsx)(r.Button,{size:"small",theme:"borderless",type:"danger",icon:(0,t.jsx)(h.IconDeleteStroked,{}),disabled:null!==s,loading:s===i.id,"aria-label":`删除 ${i.name} 的旧场次历史`})}):null}'
)

_REPLACEMENT_LEGACY_ACTIONS = (
    '{title:"",dataIndex:"actions",render:(a,i)=>e?(0,t.jsxs)("div",{style:{display:"inline-flex",gap:6,alignItems:"center"},children:['
    '(0,t.jsx)(d.Popconfirm,{title:"仅删除这场直播历史记录？",content:"原始录像文件保留在磁盘。",okText:"仅删记录",okType:"danger",'
    'onConfirm:async()=>{await l(i,!1),await o()},'
    'children:(0,t.jsx)(r.Button,{size:"small",theme:"borderless",type:"danger",icon:(0,t.jsx)(h.IconDeleteStroked,{}),disabled:null!==s,loading:s===i.id,"aria-label":`删除 ${i.name} 的旧场次历史`})}),'
    '(0,t.jsx)(d.Popconfirm,{title:"确定连同磁盘原文件一起删除？",content:`将删除「${i.title||i.name}」的记录，并永久删除该场次在磁盘上的全部原始录像文件，不可恢复！`,okText:"删除记录与原文件",okType:"danger",'
    'onConfirm:async()=>{await l(i,!0),await o()},'
    'children:(0,t.jsx)(r.Button,{size:"small",theme:"light",type:"danger",disabled:null!==s,loading:s===i.id,"aria-label":`删除 ${i.name} 的旧场次记录与原文件`,children:"删原文件"})})]}):null}'
)


_TARGET_STARTED_AT_COL = '{title:"开播时间",dataIndex:"started_at",render:e=>new Date(e).toLocaleString()}'
_REPLACEMENT_STARTED_AT_COL = '{title:"开播时间",dataIndex:"started_at",sorter:(e,t)=>(e.started_at??0)-(t.started_at??0),render:e=>new Date(e).toLocaleString()}'


def patch_sessions_chunk(js: str) -> tuple[str, bool]:
    """Inject '删原文件' confirmation button beside biliup's '删除历史' button on /sessions."""
    if "删除这场直播历史？" not in js or "deleteSession" not in js or "delete_files=1" in js:
        return js, False
    if _TARGET_DELETE_HANDLER in js and _TARGET_MAIN_ACTIONS in js:
        patched = js.replace(_TARGET_DELETE_HANDLER, _REPLACEMENT_DELETE_HANDLER, 1)
        patched = patched.replace(_TARGET_MAIN_ACTIONS, _REPLACEMENT_MAIN_ACTIONS, 1)
        if _TARGET_LEGACY_ACTIONS in patched:
            patched = patched.replace(_TARGET_LEGACY_ACTIONS, _REPLACEMENT_LEGACY_ACTIONS, 1)
        if _TARGET_STARTED_AT_COL in patched:
            patched = patched.replace(_TARGET_STARTED_AT_COL, _REPLACEMENT_STARTED_AT_COL, 1)
        return patched, True
    return js, False


def inject_html_polyfills(html: str) -> tuple[str, bool]:
    """Ensure crypto.randomUUID works on plain HTTP LAN origins (e.g. 192.168.x.x /workbench)."""
    if _RANDOM_UUID_POLYFILL in html:
        return html, False
    idx = html.lower().find("<head>")
    if idx != -1:
        insert_at = idx + len("<head>")
        return html[:insert_at] + _RANDOM_UUID_POLYFILL + html[insert_at:], True
    return html, False


def format_bytes_human(num_bytes: int) -> str:
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def _resolve_inside_root(root_real: Path, rel_path: str) -> Path | None:
    cleaned = (rel_path or "").strip()
    if not cleaned or cleaned.startswith("/") or "\\" in cleaned:
        return None
    candidate = root_real / cleaned
    with suppress(OSError, RuntimeError):
        if candidate.is_symlink():
            return None
        parent_real = candidate.parent.resolve()
        if parent_real == root_real or parent_real.is_relative_to(root_real):
            return candidate
    return None


def delete_session_with_files(
    *,
    upstream_url: str,
    recordings_root: Path,
    session_id: int,
    forward_headers: dict[str, str],
    studio_db_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[int, str, bytes]:
    """Authenticate against biliup, delete the session record via biliup, then remove its exclusive raw files."""
    auth_hdrs = {
        k: v for k, v in forward_headers.items()
        if k.lower() in {"cookie", "authorization"}
    }
    with httpx.Client(transport=transport, trust_env=False, timeout=20.0) as client:
        me_resp = client.get(f"{upstream_url}/v1/me", headers=auth_hdrs)
        if me_resp.status_code != 200:
            body = me_resp.content or json.dumps({"message": "请先登录 biliup"}).encode("utf-8")
            ctype = me_resp.headers.get("content-type", "application/json; charset=utf-8")
            return me_resp.status_code, ctype, body
        try:
            me_data = me_resp.json()
        except ValueError:
            return 502, "application/json; charset=utf-8", json.dumps({"message": "无法验证 biliup 登录权限"}).encode("utf-8")
        perms = me_data.get("permissions") if isinstance(me_data, dict) else []
        if not isinstance(perms, list) or "clip.edit" not in perms:
            return 403, "application/json; charset=utf-8", json.dumps({"message": "当前账号缺少删除场次权限（clip.edit）"}).encode("utf-8")

        root_real = recordings_root.resolve()
        db_file = root_real / "data" / "data.sqlite3"
        if not db_file.is_file():
            return 500, "application/json; charset=utf-8", json.dumps({"message": "未找到 biliup 数据库文件"}).encode("utf-8")

        con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=10.0)
        con.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            sess = con.execute("SELECT * FROM stream_sessions WHERE id=?", (session_id,)).fetchone()
            if sess is None:
                return 404, "application/json; charset=utf-8", json.dumps({"message": "场次不存在或已删除"}).encode("utf-8")
            if sess["kind"] == "group":
                return 409, "application/json; charset=utf-8", json.dumps({"message": "合并场次请先对各来源场次操作，不能直接删除合并场次的原文件"}).encode("utf-8")
            if sess["ended_at"] is None:
                return 409, "application/json; charset=utf-8", json.dumps({"message": "该场次正在录制中，无法删除"}).encode("utf-8")

            seg_rows = con.execute("SELECT * FROM segments WHERE session_id=?", (session_id,)).fetchall() if "segments" in tables else []
            if any(r["state"] == "recording" for r in seg_rows):
                return 409, "application/json; charset=utf-8", json.dumps({"message": "该场次有正在录制的分段，无法删除"}).encode("utf-8")

            fl_rows = con.execute("SELECT file FROM filelist WHERE session_id=?", (session_id,)).fetchall() if "filelist" in tables else []

            other_videos: set[str] = set()
            other_aux: set[str] = set()
            if "segments" in tables:
                for row in con.execute("SELECT path, index_path, danmaku_path FROM segments WHERE session_id != ?", (session_id,)):
                    if row["path"]:
                        other_videos.add(row["path"])
                    if row["index_path"]:
                        other_aux.add(row["index_path"])
                    if row["danmaku_path"]:
                        other_aux.add(row["danmaku_path"])
            if "filelist" in tables:
                for row in con.execute("SELECT file FROM filelist WHERE session_id != ?", (session_id,)):
                    if row["file"]:
                        other_videos.add(row["file"])

            video_rel_paths: list[str] = []
            seen_videos: set[str] = set()
            for raw_p in [*(r["path"] for r in seg_rows), *(r["file"] for r in fl_rows)]:
                if raw_p and raw_p not in other_videos and raw_p not in seen_videos:
                    seen_videos.add(raw_p)
                    video_rel_paths.append(raw_p)

            aux_rel_paths: list[str] = []
            seen_aux: set[str] = set()
            for r in seg_rows:
                for col in ("index_path", "danmaku_path"):
                    val = r[col]
                    if val and val not in other_aux and val not in seen_aux:
                        seen_aux.add(val)
                        aux_rel_paths.append(val)
            for vp in video_rel_paths:
                stem_xml = str(Path(vp).with_suffix(".xml"))
                if stem_xml not in other_aux and stem_xml not in seen_aux:
                    seen_aux.add(stem_xml)
                    aux_rel_paths.append(stem_xml)
        finally:
            con.close()

        # Delegate session deletion to biliup first so all active job / editor reference checks run natively.
        del_resp = client.delete(f"{upstream_url}/v1/sessions/{session_id}", headers=auth_hdrs)
        if not del_resp.is_success:
            body = del_resp.content or json.dumps({"message": f"biliup 拒绝删除（HTTP {del_resp.status_code}）"}).encode("utf-8")
            ctype = del_resp.headers.get("content-type", "application/json; charset=utf-8")
            return del_resp.status_code, ctype, body

    # Upstream DB deletion succeeded; now remove exclusive files from disk.
    deleted_videos: list[str] = []
    freed_bytes = 0

    for vp in video_rel_paths:
        # Remove guard_retention hardlink first so st_size reflects real freed space and guard won't resurrect it.
        prot_target = _resolve_inside_root(root_real, f".songcut-protect/{Path(vp).name}")
        if prot_target is not None and prot_target.is_file():
            with suppress(OSError):
                prot_target.unlink()

        target = _resolve_inside_root(root_real, vp)
        if target is not None and target.is_file():
            with suppress(OSError):
                sz = target.stat().st_size
                target.unlink()
                deleted_videos.append(vp)
                freed_bytes += sz

    for ap in aux_rel_paths:
        target = _resolve_inside_root(root_real, ap)
        if target is not None and target.is_file():
            with suppress(OSError):
                sz = target.stat().st_size
                target.unlink()
                freed_bytes += sz

    if studio_db_path is not None and studio_db_path.is_file() and deleted_videos:
        with suppress(sqlite3.Error, OSError):
            scon = sqlite3.connect(studio_db_path, timeout=5.0)
            try:
                with scon:
                    for vp in deleted_videos:
                        scon.execute("DELETE FROM recordings WHERE root=? AND name=?", (str(root_real), vp))
            finally:
                scon.close()

    if deleted_videos:
        msg = f"已删除场次记录及 {len(deleted_videos)} 个原文件（释放 {format_bytes_human(freed_bytes)}）"
    else:
        msg = "已删除场次记录（磁盘上已无对应原文件）"
    payload = json.dumps(
        {"ok": True, "deleted_files": deleted_videos, "freed_bytes": freed_bytes, "message": msg},
        ensure_ascii=False,
    ).encode("utf-8")
    return 200, "application/json; charset=utf-8", payload


_SESSION_DELETE_RE = re.compile(r"^/v1/sessions/(\d+)$")
_STATUS_PHRASES = {
    200: "OK",
    201: "Created",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    500: "Internal Server Error",
    502: "Bad Gateway",
}


class BiliupGateway:
    """Lightweight async reverse proxy sitting in front of biliup."""

    def __init__(
        self,
        *,
        upstream_url: str,
        recordings_root: Path,
        listen_hosts: tuple[str, ...] = ("127.0.0.1",),
        port: int = 19158,
        studio_db_path: Path | None = None,
    ):
        self.upstream_url = upstream_url.rstrip("/")
        parsed = urlsplit(self.upstream_url)
        self.up_scheme = parsed.scheme or "http"
        self.up_host = parsed.hostname or "127.0.0.1"
        self.up_port = parsed.port or (443 if self.up_scheme == "https" else 80)
        self.up_netloc = f"{self.up_host}:{self.up_port}"
        self.recordings_root = recordings_root
        self.listen_hosts = listen_hosts
        self.port = port
        self.studio_db_path = studio_db_path

        self._loop: asyncio.AbstractEventLoop | None = None
        self._servers: list[asyncio.AbstractServer] = []
        self._thread: Thread | None = None
        self._ready = Event()
        self.bound_port: int = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = Thread(target=self._run_thread, name="biliup-gateway", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def close(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._shutdown_async(), loop)
            with suppress(Exception):
                fut.result(timeout=5.0)
            loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        self._thread = None
        self._loop = None

    async def _shutdown_async(self) -> None:
        for srv in self._servers:
            srv.close()
        for srv in self._servers:
            with suppress(Exception):
                await srv.wait_closed()
        self._servers.clear()

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._bind_all())
            self._ready.set()
            if self._servers:
                loop.run_forever()
        except Exception:
            logger.warning("BiliupGateway failed to bind on port %s", self.port, exc_info=True)
            self._ready.set()
        finally:
            with suppress(Exception):
                loop.run_until_complete(self._shutdown_async())
            loop.close()

    async def _bind_all(self) -> None:
        for host in dict.fromkeys(self.listen_hosts):
            srv = await asyncio.start_server(self._handle_client, host=host, port=self.port)
            self._servers.append(srv)
            if srv.sockets:
                self.bound_port = srv.sockets[0].getsockname()[1]
        if self._servers:
            logger.info("BiliupGateway listening on %s:%s -> %s", ",".join(self.listen_hosts), self.bound_port, self.upstream_url)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            header_buf = b""
            while b"\r\n\r\n" not in header_buf:
                chunk = await asyncio.wait_for(reader.read(16384), timeout=30.0)
                if not chunk:
                    return
                header_buf += chunk
                if len(header_buf) > 65536:
                    return

            raw_head, leftover = header_buf.split(b"\r\n\r\n", 1)
            lines = raw_head.decode("latin-1").split("\r\n")
            req_parts = lines[0].split(" ")
            if len(req_parts) != 3:
                return
            method, target, version = req_parts[0].upper(), req_parts[1], req_parts[2]

            headers_list: list[tuple[str, str]] = []
            headers_map: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    k_clean, v_clean = k.strip(), v.strip()
                    headers_list.append((k_clean, v_clean))
                    headers_map[k_clean.lower()] = v_clean

            split_target = urlsplit(target)
            path = split_target.path or "/"
            query = parse_qs(split_target.query)

            # 1. Intercept DELETE /v1/sessions/{id}?delete_files=1
            m_del = _SESSION_DELETE_RE.match(path)
            if method == "DELETE" and m_del and query.get("delete_files", [""])[0] in {"1", "true"}:
                sid = int(m_del.group(1))
                status, ctype, body = await asyncio.to_thread(
                    delete_session_with_files,
                    upstream_url=self.upstream_url,
                    recordings_root=self.recordings_root,
                    session_id=sid,
                    forward_headers=headers_map,
                    studio_db_path=self.studio_db_path,
                )
                await self._write_simple_response(writer, status, [("Content-Type", ctype)], body)
                return

            is_ws = headers_map.get("upgrade", "").lower() == "websocket"

            # 1b. Guarantee chronological started_at DESC ordering on GET /v1/sessions
            if method == "GET" and not is_ws and path == "/v1/sessions":
                await self._proxy_sorted_sessions(writer, query, headers_list)
                return

            # 2. Intercept GET JS chunks and HTML pages for non-intrusive UI/polyfill injection
            is_js_chunk = method == "GET" and not is_ws and path.startswith("/_next/static/chunks/") and path.endswith(".js")
            is_html_nav = method == "GET" and not is_ws and not path.startswith(("/v1/", "/static/", "/_next/")) and "." not in Path(path).name

            if is_js_chunk or is_html_nav:
                await self._proxy_transform_get(writer, target, headers_list, is_js_chunk=is_js_chunk)
                return

            # 3. Raw TCP pass-through for WebSockets, multi-GB FLV Range streams, and all other API calls
            await self._proxy_raw_tcp(reader, writer, method, target, version, headers_list, leftover, is_ws=is_ws)
        except Exception:
            logger.debug("BiliupGateway connection closed", exc_info=True)
        finally:
            with suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _write_simple_response(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        extra_headers: list[tuple[str, str]],
        body: bytes,
    ) -> None:
        phrase = _STATUS_PHRASES.get(status, "OK")
        resp_lines = [
            f"HTTP/1.1 {status} {phrase}",
            f"Content-Length: {len(body)}",
            "Cache-Control: no-store",
            "Connection: close",
        ]
        for k, v in extra_headers:
            if k.lower() not in {"content-length", "transfer-encoding", "content-encoding", "connection", "cache-control"}:
                resp_lines.append(f"{k}: {v}")
        writer.write(("\r\n".join(resp_lines) + "\r\n\r\n").encode("latin-1") + body)
        await writer.drain()

    async def _proxy_transform_get(
        self,
        writer: asyncio.StreamWriter,
        target: str,
        headers_list: list[tuple[str, str]],
        *,
        is_js_chunk: bool,
    ) -> None:
        fwd_headers = [
            (k, v) for k, v in headers_list
            if k.lower() not in {"host", "accept-encoding", "connection", "if-none-match", "if-modified-since"}
        ]
        async with httpx.AsyncClient(trust_env=False, timeout=30.0) as client:
            resp = await client.get(f"{self.upstream_url}{target}", headers=fwd_headers)
        ctype = resp.headers.get("content-type", "")
        body = resp.content
        if resp.status_code == 200:
            if is_js_chunk and "javascript" in ctype.lower():
                patched, changed = patch_sessions_chunk(resp.text)
                if changed:
                    body = patched.encode("utf-8")
            elif "text/html" in ctype.lower():
                patched, changed = inject_html_polyfills(resp.text)
                if changed:
                    body = patched.encode("utf-8")
        out_headers = list(resp.headers.multi_items())
        await self._write_simple_response(writer, resp.status_code, out_headers, body)

    async def _proxy_sorted_sessions(
        self,
        writer: asyncio.StreamWriter,
        query: dict[str, list[str]],
        headers_list: list[tuple[str, str]],
    ) -> None:
        fwd_headers = [
            (k, v) for k, v in headers_list
            if k.lower() not in {"host", "accept-encoding", "connection"}
        ]
        try:
            req_page = max(1, int(query.get("page", ["1"])[0]))
        except ValueError:
            req_page = 1
        try:
            req_size = max(1, int(query.get("page_size", ["20"])[0]))
        except ValueError:
            req_size = 20

        async with httpx.AsyncClient(trust_env=False, timeout=20.0) as client:
            first_resp = await client.get(
                f"{self.upstream_url}/v1/sessions?page=1&page_size=200",
                headers=fwd_headers,
            )
            if first_resp.status_code != 200:
                await self._write_simple_response(
                    writer,
                    first_resp.status_code,
                    list(first_resp.headers.multi_items()),
                    first_resp.content,
                )
                return
            data = first_resp.json()
            all_items = list(data.get("items") or [])
            total = int(data.get("total") or len(all_items))
            cur_page = 2
            while len(all_items) < total:
                nxt = await client.get(
                    f"{self.upstream_url}/v1/sessions?page={cur_page}&page_size=200",
                    headers=fwd_headers,
                )
                if nxt.status_code != 200:
                    break
                more = nxt.json().get("items") or []
                if not more:
                    break
                all_items.extend(more)
                cur_page += 1

        all_items.sort(key=lambda item: (item.get("started_at") or 0, item.get("id") or 0), reverse=True)
        start_idx = (req_page - 1) * req_size
        sliced = all_items[start_idx : start_idx + req_size]
        out_body = json.dumps(
            {"items": sliced, "total": len(all_items), "page": req_page, "page_size": req_size},
            ensure_ascii=False,
        ).encode("utf-8")
        await self._write_simple_response(
            writer,
            200,
            [("Content-Type", "application/json; charset=utf-8")],
            out_body,
        )

    async def _proxy_raw_tcp(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        method: str,
        target: str,
        version: str,
        headers_list: list[tuple[str, str]],
        leftover: bytes,
        *,
        is_ws: bool,
    ) -> None:
        remote_reader, remote_writer = await asyncio.open_connection(self.up_host, self.up_port)
        try:
            out_lines = [f"{method} {target} {version}"]
            saw_connection = False
            for k, v in headers_list:
                kl = k.lower()
                if kl == "host":
                    out_lines.append(f"Host: {self.up_netloc}")
                elif kl == "origin":
                    out_lines.append(f"Origin: {self.up_scheme}://{self.up_netloc}")
                elif kl == "connection":
                    saw_connection = True
                    out_lines.append(f"Connection: {v}" if is_ws else "Connection: close")
                else:
                    out_lines.append(f"{k}: {v}")
            if not saw_connection and not is_ws:
                out_lines.append("Connection: close")
            remote_writer.write(("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1") + leftover)
            await remote_writer.drain()

            async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter, close_dst: bool = False):
                try:
                    while chunk := await src.read(65536):
                        dst.write(chunk)
                        await dst.drain()
                except Exception:
                    pass
                finally:
                    if close_dst:
                        with suppress(Exception):
                            if dst.can_write_eof():
                                dst.write_eof()

            if is_ws:
                await asyncio.gather(
                    pipe(client_reader, remote_writer, close_dst=True),
                    pipe(remote_reader, client_writer, close_dst=True),
                )
            else:
                content_len = 0
                has_body = False
                for k, v in headers_list:
                    kl = k.lower()
                    if kl == "content-length":
                        with suppress(ValueError):
                            content_len = int(v)
                            has_body = content_len > len(leftover)
                    elif kl == "transfer-encoding":
                        has_body = True
                if has_body:
                    remaining = max(0, content_len - len(leftover)) if content_len else None

                    async def send_req_body():
                        nonlocal remaining
                        try:
                            if remaining is not None:
                                while remaining > 0:
                                    data = await client_reader.read(min(65536, remaining))
                                    if not data:
                                        break
                                    remote_writer.write(data)
                                    await remote_writer.drain()
                                    remaining -= len(data)
                            else:
                                while data := await client_reader.read(65536):
                                    remote_writer.write(data)
                                    await remote_writer.drain()
                        except Exception:
                            pass

                    await asyncio.gather(send_req_body(), pipe(remote_reader, client_writer))
                else:
                    await pipe(remote_reader, client_writer)
        finally:
            with suppress(Exception):
                remote_writer.close()
                await remote_writer.wait_closed()
