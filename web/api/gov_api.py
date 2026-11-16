"""P3 治理 API（S8，2026-11-16）：设置面板 / 用户管理 / 改密（互踢）/ 审计 / 头像 / 备份。

挂载：main.py `app.include_router(gov_router)`。前缀均已被 vite proxy 覆盖
（/qa/admin/* 走 '/qa'，/auth/* 走 '/auth'）——新增前缀须同步 proxy 的教训（11.16）不再犯。
红线：本文件不碰 QA 检索链；锁死项（seed/temp/切段口径）写入直接 400。
"""
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from typing import Optional

from utils import auth as authmod
from utils import governance as gov
from utils import branding as brand
from utils import chat_store as chatdb

router = APIRouter()


def _ip(request: Request):
    return request.client.host if request.client else None


def _actor(user):
    return (user or {}).get("username")


# ---------------------------------------------------------------------------
# 系统设置（admin）
# ---------------------------------------------------------------------------
class SettingsPut(BaseModel):
    settings: dict


@router.get("/qa/admin/settings")
async def get_settings_admin(user=Depends(authmod.require_admin)):
    gov.ensure_gov_schema()
    return {"ok": True, "items": gov.get_setting_sources()}


@router.put("/qa/admin/settings")
async def put_settings_admin(body: SettingsPut, request: Request,
                             user=Depends(authmod.require_admin)):
    try:
        changed = gov.set_settings(body.settings, actor=_actor(user), ip=_ip(request))
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    return {"ok": True, "changed": changed, "items": gov.get_setting_sources()}


# ---------------------------------------------------------------------------
# 用户管理（admin）
# ---------------------------------------------------------------------------
class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    must_change_password: bool = True


class UserPatch(BaseModel):
    role: Optional[str] = None
    status: Optional[str] = None
    must_change_password: Optional[bool] = None


class ResetPassword(BaseModel):
    password: str


@router.get("/qa/admin/users")
async def admin_list_users(user=Depends(authmod.require_admin)):
    return {"ok": True, "items": [authmod.sanitize(u) for u in authmod.list_users()]}


@router.post("/qa/admin/users")
async def admin_create_user(body: UserCreate, request: Request,
                            user=Depends(authmod.require_admin)):
    try:
        uid = authmod.create_user(body.username, body.password, body.role,
                                  must_change_password=body.must_change_password)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    gov.audit("user.create", target=body.username,
              detail="role=%s" % body.role, actor=_actor(user), ip=_ip(request))
    return {"ok": True, "user_id": uid, "username": body.username}


@router.patch("/qa/admin/users/{user_id}")
async def admin_update_user(user_id: int, body: UserPatch, request: Request,
                            user=Depends(authmod.require_admin)):
    if user_id == user["user_id"] and body.role is not None and body.role != "admin":
        return JSONResponse(status_code=400,
                            content={"ok": False, "error": "cannot demote yourself"})
    if body.role == "user" or body.status == "disabled":
        # 保证至少一个 active admin 留守
        target = authmod.get_user(user_id)
        if target and target["role"] == "admin" and target["status"] == "active" \
                and authmod.count_active_admins(exclude_user_id=user_id) == 0:
            return JSONResponse(status_code=400, content={
                "ok": False, "error": "cannot disable/demote the last active admin"})
    try:
        changed = authmod.update_user(user_id, role=body.role, status=body.status,
                                      must_change_password=body.must_change_password)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    if not changed:
        return JSONResponse(status_code=404, content={"ok": False, "error": "unknown user_id"})
    gov.audit("user.update", target=str(user_id),
              detail=body.json(exclude_none=True), actor=_actor(user), ip=_ip(request))
    return {"ok": True, "user": authmod.get_user(user_id) and authmod.sanitize(authmod.get_user(user_id))}


@router.delete("/qa/admin/users/{user_id}")
async def admin_delete_user(user_id: int, request: Request,
                            user=Depends(authmod.require_admin)):
    if user_id == user["user_id"]:
        return JSONResponse(status_code=400, content={"ok": False, "error": "cannot delete yourself"})
    target = authmod.get_user(user_id)
    if target is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "unknown user_id"})
    if target["role"] == "admin" and target["status"] == "active" \
            and authmod.count_active_admins(exclude_user_id=user_id) == 0:
        return JSONResponse(status_code=400,
                            content={"ok": False, "error": "cannot delete the last active admin"})
    authmod.delete_user(user_id)
    gov.audit("user.delete", target=target["username"],
              detail="user_id=%d" % user_id, actor=_actor(user), ip=_ip(request))
    return {"ok": True, "deleted": user_id}


@router.post("/qa/admin/users/{user_id}/reset-password")
async def admin_reset_password(user_id: int, body: ResetPassword, request: Request,
                               user=Depends(authmod.require_admin)):
    if authmod.get_user(user_id) is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "unknown user_id"})
    try:
        authmod.set_password(user_id, body.password, clear_flag=False)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    # 重置即强制下次登录改密（set_password clear_flag=False 不动该标记，须显式置 1）
    authmod.update_user(user_id, must_change_password=True)
    n = authmod.destroy_user_sessions(user_id)  # 互踢：重置即下线全部会话
    gov.audit("user.reset_password", target=str(user_id),
              detail="kicked_sessions=%d" % n, actor=_actor(user), ip=_ip(request))
    return {"ok": True, "kicked_sessions": n, "must_change_password": True}


@router.delete("/qa/admin/users/{user_id}/sessions")
async def admin_kick_sessions(user_id: int, request: Request,
                              user=Depends(authmod.require_admin)):
    """强制下线（会话互踢的管理面）。"""
    if authmod.get_user(user_id) is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "unknown user_id"})
    n = authmod.destroy_user_sessions(user_id)
    gov.audit("user.kick", target=str(user_id),
              detail="kicked_sessions=%d" % n, actor=_actor(user), ip=_ip(request))
    return {"ok": True, "kicked_sessions": n}


# ---------------------------------------------------------------------------
# 改密（自助；改密即互踢其他会话 + 清首登强制标记）
# ---------------------------------------------------------------------------
class ChangePassword(BaseModel):
    old_password: str
    new_password: str


@router.post("/auth/change-password")
async def change_password(body: ChangePassword, request: Request,
                          user=Depends(authmod.require_user)):
    # 首登强制改密（must_change_password=1）：用户已持初始口令完成登录、会话即凭证，
    # 弹窗无旧口令输入框，跳过旧口令校验（否则旧码校验必败、改密死锁）。
    # 普通改密仍强制校验旧口令。
    if not user.get("must_change_password"):
        if not authmod.verify_user_password(user["user_id"], body.old_password):
            gov.audit("user.change_password", target=user["username"], detail="bad old password",
                      actor=_actor(user), ip=_ip(request))
            return JSONResponse(status_code=400, content={"ok": False, "error": "old password incorrect"})
    try:
        authmod.set_password(user["user_id"], body.new_password, clear_flag=True)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    token = authmod.get_request_token(request)
    n = authmod.destroy_user_sessions(user["user_id"], keep_token=token)  # 互踢
    gov.audit("user.change_password", target=user["username"],
              detail="kicked_other_sessions=%d" % n, actor=_actor(user), ip=_ip(request))
    return {"ok": True, "kicked_other_sessions": n}


# ---------------------------------------------------------------------------
# 头像（自助上传；≤1MB png/jpeg/webp）
# ---------------------------------------------------------------------------
@router.post("/auth/avatar")
async def upload_avatar(request: Request, user=Depends(authmod.require_user)):
    ctype = request.headers.get("content-type", "")
    body = await request.body()
    try:
        rel = authmod.save_avatar(user["user_id"], body, ctype)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    gov.audit("user.avatar", target=user["username"], detail=rel,
              actor=_actor(user), ip=_ip(request))
    return {"ok": True, "avatar_url": "/auth/avatar/%d" % user["user_id"]}


@router.get("/auth/avatar/{user_id}")
async def get_avatar(user_id: int, user=Depends(authmod.require_user)):
    """登录后可看任意成员头像（非敏感）；404 = 无头像（前端回退首字圆）。"""
    p = authmod.avatar_file(user_id)
    if not p:
        raise HTTPException(status_code=404, detail="no avatar")
    ext = os.path.splitext(p)[1].lower()
    media = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
             "webp": "image/webp"}.get(ext.lstrip("."), "application/octet-stream")
    return FileResponse(p, media_type=media)


# ---------------------------------------------------------------------------
# 品牌 Logo（S8 治理扩展）：读取公开（登录页未登录也要显示），上传/删除 admin
# ---------------------------------------------------------------------------
@router.get("/qa/brand/logo")
async def get_brand_logo():
    """返回自定义 logo 图片；无自定义时 404（前端回退默认蛇杖）。公开无鉴权。"""
    p = brand.logo_file()
    if not p:
        raise HTTPException(status_code=404, detail="no custom logo")
    ext = os.path.splitext(p)[1].lower().lstrip(".")
    media = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
             "webp": "image/webp"}.get(ext, "application/octet-stream")
    return FileResponse(p, media_type=media,
                        headers={"Cache-Control": "no-store"})


@router.get("/qa/brand/logo/info")
async def get_brand_logo_info():
    """公开：是否有自定义 logo，供前端三处统一决定显示图片或默认蛇杖。"""
    return {"ok": True, "custom": brand.has_logo()}


@router.post("/qa/admin/brand/logo")
async def upload_brand_logo(request: Request, user=Depends(authmod.require_admin)):
    ctype = request.headers.get("content-type", "")
    body = await request.body()
    try:
        rel, ext = brand.save_logo(body, ctype)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    gov.audit("brand.logo_upload", target=rel, detail="ext=%s" % ext,
              actor=_actor(user), ip=_ip(request))
    return {"ok": True, "logo_url": "/qa/brand/logo", "custom": True}


@router.delete("/qa/admin/brand/logo")
async def delete_brand_logo(request: Request, user=Depends(authmod.require_admin)):
    n = brand.delete_logo()
    gov.audit("brand.logo_reset", target="logo", detail="removed=%d" % n,
              actor=_actor(user), ip=_ip(request))
    return {"ok": True, "custom": False, "removed": n}


# ---------------------------------------------------------------------------
# 对话持久化（S8-P4：登录用户本人可读/可清空）
# ---------------------------------------------------------------------------
@router.get("/qa/chat/history")
def chat_history(limit: int = 200, user=Depends(authmod.require_user)):
    items = chatdb.list_messages(user["user_id"], limit)
    return {"ok": True, "items": items}


@router.delete("/qa/chat/history")
def chat_history_clear(request: Request, user=Depends(authmod.require_user)):
    n = chatdb.clear_messages(user["user_id"])
    gov.audit("user.chat_clear", target=user["username"], detail="deleted=%d" % n,
              actor=_actor(user), ip=_ip(request))
    return {"ok": True, "deleted": n}


# ---------------------------------------------------------------------------
# 审计日志（admin 只读）
# ---------------------------------------------------------------------------
@router.get("/qa/admin/audit")
async def get_audit(limit: int = 100, offset: int = 0,
                    action: str = "", actor: str = "",
                    user=Depends(authmod.require_admin)):
    gov.ensure_gov_schema()
    return {"ok": True,
            **gov.list_audit(limit=limit, offset=offset,
                             action=action or None, actor=actor or None)}


# ---------------------------------------------------------------------------
# 备份（admin：手动触发 + 列表；自动 = 启动时注册的每日线程）
# ---------------------------------------------------------------------------
@router.post("/qa/admin/backup")
async def post_backup(request: Request, user=Depends(authmod.require_admin)):
    try:
        r = gov.run_backup(actor=_actor(user), ip=_ip(request))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500,
                            content={"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
    return r


@router.get("/qa/admin/backups")
async def get_backups(user=Depends(authmod.require_admin)):
    return {"ok": True, "items": gov.list_backups(), "keep": gov.BACKUP_KEEP}
