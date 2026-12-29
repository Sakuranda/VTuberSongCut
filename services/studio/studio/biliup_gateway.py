"""Reverse proxy for biliup with read-only recording access."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
from pathlib import Path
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

_TARGET_STARTED_AT_COL = '{title:"开播时间",dataIndex:"started_at",render:e=>new Date(e).toLocaleString()}'
_REPLACEMENT_STARTED_AT_COL = '{title:"开播时间",dataIndex:"started_at",sorter:(e,t)=>(e.started_at??0)-(t.started_at??0),render:e=>new Date(e).toLocaleString()}'


def patch_sessions_chunk(js: str) -> tuple[str, bool]:
    patched = js.replace(_TARGET_STARTED_AT_COL, _REPLACEMENT_STARTED_AT_COL, 1)
    return patched, patched != js


def inject_html_polyfills(html: str) -> tuple[str, bool]:
    """Ensure crypto.randomUUID works on plain HTTP LAN origins (e.g. 192.168.x.x /workbench)."""
    if _RANDOM_UUID_POLYFILL in html:
        return html, False
    idx = html.lower().find("<head>")
    if idx != -1:
        insert_at = idx + len("<head>")
        return html[:insert_at] + _RANDOM_UUID_POLYFILL + html[insert_at:], True
    return html, False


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

            if any(value.lower() in {"1", "true"} for value in query.get("delete_files", [])):
                body = json.dumps({"detail": "已禁止通过网关删除原始录播文件"}, ensure_ascii=False).encode()
                await self._write_simple_response(writer, 403, [("Content-Type", "application/json")], body)
                return

            is_ws = headers_map.get("upgrade", "").lower() == "websocket"

            # 1b. Guarantee chronological started_at DESC ordering on GET /v1/sessions
            if method == "GET" and not is_ws and path == "/v1/sessions":
                try:
                    await self._proxy_sorted_sessions(writer, query, headers_list)
                except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                    await self._write_simple_response(writer, 502, [], b"Invalid upstream response")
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
                    await self._write_simple_response(writer, nxt.status_code, [], nxt.content)
                    return
                more = nxt.json().get("items") or []
                if not more:
                    await self._write_simple_response(writer, 502, [], b"Incomplete upstream pagination")
                    return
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
        remote_reader, remote_writer = await asyncio.open_connection(self.up_host, self.up_port, ssl=self.up_scheme == "https")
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
