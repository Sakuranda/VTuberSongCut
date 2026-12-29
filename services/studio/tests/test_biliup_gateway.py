import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from studio.biliup_gateway import BiliupGateway, inject_html_polyfills, patch_sessions_chunk


def test_patch_sessions_chunk_only_sorts():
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
    assert "delete_files" not in patched and "删原文件" not in patched
    assert "sorter:(e,t)=>(e.started_at??0)-(t.started_at??0)" in patched
    # Idempotent
    patched2, changed2 = patch_sessions_chunk(patched)
    assert changed2 is False
    assert patched2 == patched


@pytest.mark.parametrize("scheme,port,tls", [("https", 443, True), ("http", 80, False)])
def test_tunnel_uses_upstream_scheme(tmp_path, monkeypatch, scheme, port, tls):
    gateway = BiliupGateway(upstream_url=f"{scheme}://upstream.invalid", recordings_root=tmp_path)
    reader = AsyncMock()
    reader.read.return_value = b""
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
    connect = AsyncMock(return_value=(reader, writer))
    monkeypatch.setattr(asyncio, "open_connection", connect)
    asyncio.run(gateway._proxy_raw_tcp(AsyncMock(), Mock(), "GET", "/v1/videos", "HTTP/1.1", [], b"", is_ws=False))
    connect.assert_awaited_once_with("upstream.invalid", port, ssl=tls)


def test_inject_html_polyfills():
    html = "<!DOCTYPE html><html><head><title>biliup</title></head><body></body></html>"
    out, changed = inject_html_polyfills(html)
    assert changed is True
    assert "crypto.randomUUID" in out
    _, changed2 = inject_html_polyfills(out)
    assert changed2 is False


@pytest.mark.parametrize("query", ["delete_files=1", "delete_files=false&delete_files=true", "delete_files=TRUE"])
def test_gateway_rejects_raw_deletion_without_upstream(tmp_path, query):
    gateway = BiliupGateway(upstream_url="http://127.0.0.1:1", recordings_root=tmp_path, port=0)
    reader = AsyncMock()
    reader.read.return_value = f"DELETE /v1/sessions/42?{query} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode()
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
    asyncio.run(gateway._handle_client(reader, writer))
    header, body = writer.write.call_args.args[0].split(b"\r\n\r\n", 1)
    assert header.startswith(b"HTTP/1.1 403")
    assert json.loads(body) == {"detail": "已禁止通过网关删除原始录播文件"}
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("status", [200, 503])
def test_incomplete_pagination_is_not_success(tmp_path, monkeypatch, status):
    gateway = BiliupGateway(upstream_url="https://upstream.invalid", recordings_root=tmp_path)
    responses = [httpx.Response(200, json={"items": [{"id": 1}], "total": 2}), httpx.Response(status, json={"items": []})]
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(side_effect=responses))
    writer = Mock(drain=AsyncMock())
    asyncio.run(gateway._proxy_sorted_sessions(writer, {}, []))
    assert writer.write.call_args.args[0].startswith(b"HTTP/1.1 5")
