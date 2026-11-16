"""品牌 Logo 存储（S8 治理扩展，2026-11-16）。

Logo 存 data/branding/logo.<ext>，不进 git；无文件 = 默认蛇杖（前端回退）。
白名单图片类型 + ≤1MB（与头像同口径）；读取公开（登录页未登录也要显示），
上传/删除走 admin 鉴权并写审计日志（审计由 gov_api 调用方负责）。
红线：不碰 QA 检索链、不写 settings 覆盖层、不改评测口径。
"""
import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
LOGO_DIR = os.path.join(BASE_DIR, "data", "branding")
LOGO_MAX_BYTES = 1024 * 1024
_LOGO_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
_ALLOWED_EXT = ("png", "jpg", "jpeg", "webp")


def _logo_paths():
    """当前 logo 的所有候选路径（固定 basename=logo，防多头残留）。"""
    return [os.path.join(LOGO_DIR, "logo." + e) for e in _ALLOWED_EXT]


def logo_file():
    """返回当前自定义 logo 绝对路径；无则返回 None。"""
    for p in _logo_paths():
        if os.path.isfile(p):
            return p
    return None


def has_logo():
    return logo_file() is not None


def save_logo(data, content_type):
    """落盘 logo，返回 (rel_path, ext)。非法类型/空/超限抛 ValueError。"""
    ext = _LOGO_TYPES.get((content_type or "").split(";")[0].strip().lower())
    if ext is None:
        raise ValueError("unsupported image type (png/jpeg/webp only)")
    if not data or len(data) > LOGO_MAX_BYTES:
        raise ValueError("image too large (max 1MB)")
    os.makedirs(LOGO_DIR, exist_ok=True)
    for old in _logo_paths():
        try:
            os.remove(old)
        except OSError:
            pass
    path = os.path.join(LOGO_DIR, "logo." + ext)
    with open(path, "wb") as f:
        f.write(data)
    return "data/branding/logo." + ext, ext


def delete_logo():
    """删除自定义 logo，恢复默认蛇杖。返回删除的文件数。"""
    n = 0
    for p in _logo_paths():
        if os.path.isfile(p):
            try:
                os.remove(p)
                n += 1
            except OSError:
                pass
    return n
