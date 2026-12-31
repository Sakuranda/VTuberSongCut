"""Raw media is read-only. Only derived assets can cross the publish boundary."""
import os
from pathlib import Path
import re


def raw_root():
    folder = os.getenv("SONGCUT_RECORDINGS")
    return Path(folder).expanduser().resolve() if folder else None


def is_raw_recording(path: Path) -> bool:
    root = raw_root()
    return root is not None and path.resolve().is_relative_to(root)


def preview_allowed(path: Path) -> bool:
    """Explicit requests may create a managed preview unless disabled."""
    return not is_raw_recording(path) or os.getenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY") != "0"


def auto_preview_allowed(path: Path) -> bool:
    """Opening a raw recording must not implicitly copy it without opt-in."""
    return not is_raw_recording(path) or os.getenv("SONGCUT_ALLOW_FULL_PREVIEW_COPY") == "1"


def writable_root(folder: Path) -> Path:
    root = raw_root()
    resolved = folder.resolve()
    if root and (resolved.is_relative_to(root) or root.is_relative_to(resolved)):
        raise ValueError("工作目录与原始录播目录不能重叠")
    return resolved


def preview_directory(data: Path, *, training=False) -> Path:
    folder = writable_root(data) / ("training/previews" if training else "jobs")
    if folder.resolve() != folder:
        raise ValueError("预览目录不能通过符号链接重定向")
    return folder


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


def managed_video(data: Path, path: Path, draft_id: str = "") -> Path:
    # Older manual review exports lived alongside that draft's cover.
    if re.fullmatch(r"[0-9a-f]{32}", draft_id) and path == data / "publishing" / draft_id / "video.mp4":
        return managed(data, "publishing", path)
    return managed(data, "exports", path)


def publish_source(data: Path, path: Path, *, cover=False, draft_id="") -> Path:
    source = managed(data, "publishing", path) if cover else managed_video(data, path, draft_id)
    if source.suffix.lower() not in ({".png", ".jpeg", ".jpg"} if cover else {".mp4"}):
        raise ValueError("投稿需要受管的 MP4 成片和封面")
    if not source.is_file() or not source.stat().st_size:
        raise ValueError("找不到已审核的视频或封面，请重新生成")
    links = source.stat().st_nlink
    if links > 1:
        named = managed(data, "named", data / "named")
        def count_names(folder):
            return sum(1 for item in folder.glob("*.mp4") if not item.is_symlink() and item.samefile(source))

        known = count_names(named)
        backup = os.getenv("SONGCUT_NAMED_BACKUP")
        if backup and links > known + 1 and not cover:
            folder = Path(backup)
            # Only count existing aliases. The backup is never an input or a write target.
            if (folder.name == "named" and folder.is_dir() and folder == writable_root(folder)
                    and not folder.is_relative_to(data.resolve()) and not (named.exists() and folder.samefile(named))):
                known += count_names(folder)
        if cover or links != known + 1:
            raise ValueError("媒体存在非受管硬链接")
    return source
