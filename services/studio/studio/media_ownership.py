"""Raw media is read-only. Only derived assets can cross the publish boundary."""
import os
from pathlib import Path


def raw_root():
    folder = os.getenv("SONGCUT_RECORDINGS")
    return Path(folder).expanduser().resolve() if folder else None


def is_raw_recording(path: Path) -> bool:
    root = raw_root()
    return root is not None and path.resolve().is_relative_to(root)


def preview_allowed(path: Path) -> bool:
    return not is_raw_recording(path) or os.getenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY") == "1"


def writable_root(folder: Path) -> Path:
    root = raw_root()
    resolved = folder.resolve()
    if root and (resolved.is_relative_to(root) or root.is_relative_to(resolved)):
        raise ValueError("工作目录与原始录播目录不能重叠")
    return resolved


def staging_root(data: Path, folder: Path | None) -> Path:
    if not folder:
        raise ValueError("请配置独立的 SONGCUT_PUBLISH_STAGING 投稿暂存目录")
    staging = writable_root(folder)
    for kind in ("exports", "publishing", "named"):
        root = data.resolve() / kind
        if staging.is_relative_to(root) or root.is_relative_to(staging):
            raise ValueError("投稿暂存目录不能与受管媒体目录重叠")
    return staging


def private_asset(path: Path) -> Path:
    if path.is_symlink() or is_raw_recording(path) or (path.is_file() and path.stat().st_nlink != 1):
        raise ValueError("不能修改或复制非受管文件")
    return path


def managed(data: Path, kind: str, path: Path) -> Path:
    if kind not in {"exports", "publishing", "named"}:
        raise ValueError("未知媒体类型")
    root = writable_root(data) / kind
    resolved = path.resolve()
    if root.is_symlink() or not resolved.is_relative_to(root) or path.absolute() != resolved:
        raise ValueError("文件不在拾歌管理目录内")
    return resolved


def publish_source(data: Path, path: Path, *, cover=False) -> Path:
    source = managed(data, "publishing" if cover else "exports", path)
    if source.suffix.lower() not in ({".png", ".jpeg", ".jpg"} if cover else {".mp4"}):
        raise ValueError("投稿需要受管的 MP4 成片和封面")
    if not source.is_file() or not source.stat().st_size:
        raise ValueError("找不到已审核的视频或封面，请重新生成")
    links = source.stat().st_nlink
    if links > 1:
        named = managed(data, "named", data / "named")
        known = sum(1 for item in named.glob("*.mp4") if not item.is_symlink() and item.samefile(source))
        if cover or links != known + 1:
            raise ValueError("媒体存在非受管硬链接")
    return source
