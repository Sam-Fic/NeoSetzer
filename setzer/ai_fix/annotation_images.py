#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

"""AI 批注附图的存储与校验。

图片保存在应用数据目录（``$XDG_DATA_HOME/<app-id>/annotation-images``），
不写入用户项目目录。附件随批注持久化的是路径与来源元数据；发送时由
prompt 以绝对路径引用，交给 Agent CLI 的图片/文件读取工具查看。
"""

import os
import shutil
import uuid

MAX_IMAGES = 4
MAX_FILE_BYTES = 10 * 1024 * 1024
ALLOWED_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp')
ALLOWED_KINDS = ('file', 'clipboard', 'pdf-region')
STORE_DIRNAME = 'annotation-images'


def storage_dir(base_dir=None):
    '''附件图片根目录；测试可传入 base_dir 覆盖。'''
    if base_dir:
        return base_dir
    data_home = os.environ.get('XDG_DATA_HOME') or os.path.join(
        os.path.expanduser('~'), '.local', 'share')
    from setzer.helpers.config_dir_migration import APP_ID
    return os.path.join(data_home, APP_ID, STORE_DIRNAME)


def normalize_images(images):
    '''规范化为 [{'path', 'kind', 'name'}, ...]，过滤无效项并限制数量。'''
    normalized = []
    for item in images or ():
        if not isinstance(item, dict):
            continue
        path = item.get('path')
        if not isinstance(path, str) or not path.strip():
            continue
        kind = item.get('kind')
        if kind not in ALLOWED_KINDS:
            kind = 'file'
        name = item.get('name')
        if not isinstance(name, str) or not name.strip():
            name = os.path.basename(path)
        normalized.append({'path': path, 'kind': kind, 'name': name})
        if len(normalized) >= MAX_IMAGES:
            break
    return normalized


def _unique_path(directory, extension):
    return os.path.join(directory, uuid.uuid4().hex + extension)


def save_file(source_path, kind='file', base_dir=None):
    '''把本地图片文件复制进应用数据目录；校验失败返回 None。'''
    if not isinstance(source_path, str) or not os.path.isfile(source_path):
        return None
    extension = os.path.splitext(source_path)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        return None
    try:
        if os.path.getsize(source_path) > MAX_FILE_BYTES:
            return None
    except OSError:
        return None
    directory = storage_dir(base_dir)
    try:
        os.makedirs(directory, exist_ok=True)
        target = _unique_path(directory, extension)
        shutil.copyfile(source_path, target)
    except OSError:
        return None
    return {
        'path': target,
        'kind': kind if kind in ALLOWED_KINDS else 'file',
        'name': os.path.basename(source_path),
    }


def save_png_bytes(data, kind='clipboard', name='', base_dir=None):
    '''把 PNG 字节写入应用数据目录。'''
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    if len(data) > MAX_FILE_BYTES:
        return None
    directory = storage_dir(base_dir)
    try:
        os.makedirs(directory, exist_ok=True)
        target = _unique_path(directory, '.png')
        with open(target, 'wb') as handle:
            handle.write(bytes(data))
    except OSError:
        return None
    return {
        'path': target,
        'kind': kind if kind in ALLOWED_KINDS else 'clipboard',
        'name': name or 'pasted-image.png',
    }


def texture_to_png_bytes(texture):
    '''Gdk.Texture → PNG bytes；失败返回 None。'''
    if texture is None:
        return None
    save_bytes = getattr(texture, 'save_to_png_bytes', None)
    if callable(save_bytes):
        try:
            raw = save_bytes()
            data = raw.get_data() if hasattr(raw, 'get_data') else bytes(raw)
            if data:
                return bytes(data)
        except Exception:
            pass
    try:
        from gi.repository import Gdk
        pixbuf = Gdk.pixbuf_get_from_texture(texture)
        if pixbuf is None:
            return None
        result = pixbuf.save_to_bufferv('png', [], [])
        if isinstance(result, tuple):
            ok, data = result[0], result[1]
            return bytes(data) if ok else None
        return bytes(result) if result else None
    except Exception:
        return None


def save_texture(texture, kind='clipboard', name='', base_dir=None):
    '''把 Gdk.Texture 编码为 PNG 并保存。'''
    data = texture_to_png_bytes(texture)
    if data is None:
        return None
    return save_png_bytes(data, kind=kind, name=name, base_dir=base_dir)


def load_texture(path):
    '''从磁盘路径读取缩略图纹理；缺失或失败返回 None。'''
    if not isinstance(path, str) or not os.path.isfile(path):
        return None
    try:
        from gi.repository import Gdk
        return Gdk.Texture.new_from_filename(path)
    except Exception:
        return None


def make_scaled_preview(texture, max_width=640, max_height=480):
    '''把纹理等比缩放到不超过 max_width×max_height 的预览图。

    已足够小则原样返回；失败返回 None。
    '''
    if texture is None:
        return None
    try:
        from gi.repository import Gdk, GdkPixbuf
        width = texture.get_width()
        height = texture.get_height()
        if width <= 0 or height <= 0:
            return None
        scale = min(1.0, max_width / float(width), max_height / float(height))
        target_width = max(1, int(round(width * scale)))
        target_height = max(1, int(round(height * scale)))
        if target_width == width and target_height == height:
            return texture
        pixbuf = Gdk.pixbuf_get_from_texture(texture)
        if pixbuf is None:
            return None
        pixbuf = pixbuf.scale_simple(
            target_width, target_height, GdkPixbuf.InterpType.BILINEAR)
        if pixbuf is None:
            return None
        return Gdk.Texture.new_for_pixbuf(pixbuf)
    except Exception:
        return None


def make_square_thumbnail(texture, size=56):
    '''把任意尺寸纹理居中裁成正方形并缩放到 size×size。

    弹窗内固定正方形展示，避免大图按自然尺寸撑爆弹窗。失败返回 None。
    '''
    if texture is None or not isinstance(size, int) or size <= 0:
        return None
    try:
        from gi.repository import Gdk, GdkPixbuf
        pixbuf = Gdk.pixbuf_get_from_texture(texture)
        if pixbuf is None:
            return None
        width = pixbuf.get_width()
        height = pixbuf.get_height()
        if width <= 0 or height <= 0:
            return None
        side = min(width, height)
        if width != side or height != side:
            pixbuf = pixbuf.new_subpixbuf(
                (width - side) // 2, (height - side) // 2, side, side)
        if pixbuf is None:
            return None
        if side != size:
            pixbuf = pixbuf.scale_simple(
                size, size, GdkPixbuf.InterpType.BILINEAR)
        if pixbuf is None:
            return None
        return Gdk.Texture.new_for_pixbuf(pixbuf)
    except Exception:
        return None


def missing_images(images):
    '''返回附件列表中不存在的路径列表。'''
    missing = []
    for item in images or ():
        if not isinstance(item, dict):
            continue
        path = item.get('path')
        if isinstance(path, str) and path and not os.path.isfile(path):
            missing.append(path)
    return missing
