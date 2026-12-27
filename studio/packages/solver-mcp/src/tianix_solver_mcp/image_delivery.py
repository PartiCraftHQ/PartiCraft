"""Explicit image inspection versus durable, user-visible deliverables."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from datetime import datetime
from pathlib import Path


def _is_sibling_conversation_path(path: Path, root: Path, project: Path) -> bool:
    """Reject reading images stored inside another conversation directory."""
    if path.is_relative_to(root):
        return False
    if not path.is_relative_to(project):
        return True
    conversations_dir = (project / 'conversations').resolve()
    if path.is_relative_to(conversations_dir):
        return True
    rel_parts = path.relative_to(project).parts
    if not rel_parts:
        return False
    current = project
    for segment in rel_parts[:-1]:
        current = current / segment
        if current == root:
            return False
        if segment == 'conversations' or segment.startswith(('对话-', '对话_')):
            return True
        if (current / 'conversation.json').is_file():
            return True
    return False


def inspect_image(root: Path, args: dict, *, allowed_paths=()) -> dict:
    """Inspect a stable, authorized original; never infer ownership by name."""
    from PIL import Image, UnidentifiedImageError
    root = Path(root).resolve()
    raw = str(args.get('path') or '').strip().strip('\"\'')
    if not raw:
        raise ValueError('请提供要检查的图片路径。')
    path = (root / raw).resolve()
    project = root
    record = root / 'conversation.json'
    if record.is_file():
        owner = json.loads(record.read_text(encoding='utf-8'))
        candidate = Path(owner.get('project', {}).get('rootPath', root)).resolve()
        if root.parent == (candidate / 'conversations').resolve() or (
            root != candidate and root.parent == candidate
        ):
            project = candidate
    allowed = {Path(p).resolve() for p in allowed_paths}
    in_allowed = path in allowed
    if not in_allowed:
        if not path.is_relative_to(project):
            raise ValueError('图片不属于当前项目，也不是用户已授权的附件或共享资产。')
        if _is_sibling_conversation_path(path, root, project):
            raise ValueError('图片属于其他对话的私有目录，当前对话无权跨会话读取。')
    if not path.is_file():
        raise ValueError('授权图片不存在或不是文件，请核对附件和下载回执路径。')
    # Freeze bytes from one handle, rejecting concurrent replacement/writes.
    def stamp(stat):
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    max_raw_bytes = 50 * 1024 * 1024
    before = path.stat()
    if before.st_size <= 0:
        raise ValueError('图片文件为空。')
    if before.st_size > max_raw_bytes:
        raise ValueError('图片超过50 MB检查上限；原文件保留，可用项目Python处理。')
    with path.open('rb') as stream:
        opened = stamp(os.fstat(stream.fileno()))
        data = stream.read(max_raw_bytes + 1)
        if opened != stamp(before) or stamp(os.fstat(stream.fileno())) != opened:
            raise ValueError('图片正在写入，请在稳定快照保存后重试。')
    if stamp(path.stat()) != opened or len(data) != before.st_size:
        raise ValueError('图片正在写入，请在稳定快照保存后重试。')
    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = 250_000_000
    try:
        with Image.open(io.BytesIO(data)) as picture:
            fmt, size = picture.format, picture.size
            if fmt not in ('PNG', 'JPEG', 'WEBP'):
                raise ValueError('图片检查支持PNG、JPEG和WebP真实图片。')
            picture.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError('图片文件无法解码或尚未完整保存。') from error
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels
    digest = hashlib.sha256(data).hexdigest()
    provenance = dict(kind='project' if path.is_relative_to(project) else 'authorized_attachment', path=str(path), sha256=digest)
    for receipt in (root / '.particraft/result-downloads').glob('*.json'):
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        for item in saved.get('files', []):
            if Path(item.get('path', '')).resolve() == path:
                if item.get('sha256') != digest:
                    raise ValueError('图片字节与已核对的下载来源不一致，请保留编辑版本并核对原图。')
                provenance.update(kind='solver_artifact', job_id=saved.get('job_id'),
                    manifest_revision=saved.get('manifest_revision'), artifact_id=item.get('artifact_id'), receipt_path=str(receipt))
    purpose = presentation(args.get('presentation'))
    mime = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp'}[fmt]
    transport_data, transport_mime = _prepare_transport_image(data, mime)
    return dict(ok=True, summary='已读取并核对授权图片的真实字节。', path=str(path),
                width=size[0], height=size[1], size_bytes=len(data), source=provenance,
                image_source_path=str(path), image_presentation=purpose, artifact_class=purpose,
                _agent_image=image_content(transport_data, path, purpose, transport_mime))


def _prepare_transport_image(data: bytes, mime: str, *, max_bytes: int = 1_200_000, max_side: int = 2048) -> tuple[bytes, str]:
    """Downscale/compress oversized images for reliable MCP stdio transport without altering the file on disk."""
    if len(data) <= max_bytes:
        return data, mime
    from PIL import Image
    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = 250_000_000
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            w, h = img.size
            scale = min(1.0, max_side / max(w, h, 1))
            if scale < 1.0:
                img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format='PNG', optimize=True, compress_level=9)
            png_bytes = out.getvalue()
            if len(png_bytes) <= max_bytes:
                return png_bytes, 'image/png'
            rgb = img.convert('RGB')
            for quality in (88, 78, 68, 56):
                buf = io.BytesIO()
                rgb.save(buf, format='JPEG', quality=quality, optimize=True)
                jpg_bytes = buf.getvalue()
                if len(jpg_bytes) <= max_bytes:
                    return jpg_bytes, 'image/jpeg'
            rgb.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format='JPEG', quality=72, optimize=True)
            return buf.getvalue(), 'image/jpeg'
    except Exception:
        return data, mime
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels


def presentation(value, default='diagnostic'):
    value = value or default
    if value not in ('diagnostic', 'deliverable'):
        raise ValueError('图片用途应为内部检查或正式展示。')
    return value


def image_content(data: bytes, source: Path | None, purpose: str, mime='image/png') -> dict:
    purpose = presentation(purpose)
    metadata = {'particraft/presentation': purpose}
    if source is not None:
        metadata['particraft/source_path'] = str(source.resolve())
    return dict(type='image', data=base64.b64encode(data).decode('ascii'), mimeType=mime,
                annotations={'audience': ['assistant', 'user'] if purpose == 'deliverable' else ['assistant']},
                _meta=metadata)


def capture_result(root: Path, data: bytes, *, purpose='diagnostic', source: Path | None = None,
                   filename: str | None = None, result_view=False, mime='image/png') -> dict:
    purpose = presentation(purpose)
    root = Path(root).resolve()
    result = {'image_presentation': purpose, 'artifact_class': purpose}
    if purpose == 'deliverable':
        extension = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}.get(mime)
        if extension is None:
            raise ValueError('该图片格式暂不能保存为展示文件。')
        label = '计算结果预览' if result_view else '模型预览'
        name = str(filename or f'{label}-{datetime.now():%Y%m%d-%H%M%S}{extension}')
        if Path(name).name != name or '/' in name or '\\' in name or Path(name).suffix.lower() != extension:
            raise ValueError('展示图片请使用单个有效图片文件名。')
        folder = root / 'reports'
        if not folder.resolve().is_relative_to(root):
            raise ValueError('成果图片目录实际位于当前项目之外，请先调整目录链接。')
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        version = 1
        while True:
            candidate = target if version == 1 else target.with_name(f'{target.stem}-{version}{extension}')
            try:
                with candidate.open('xb') as output:
                    output.write(data)
                source = candidate
                break
            except FileExistsError:
                version += 1
                continue
        result['file'] = str(source.relative_to(root)).replace('\\', '/')
    if source is not None:
        result['image_source_path'] = str(source.resolve())
    result['_agent_image'] = image_content(data, source, purpose, mime)
    return result
