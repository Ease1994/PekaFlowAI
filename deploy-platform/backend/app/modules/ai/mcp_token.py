"""齐心 MCP 换票：验齐心短 JWT，签发发布平台自己的登录令牌。

齐心侧已经用 AD 完成登录。这里不收账号和密码，只认 iss=mcp、aud 等于本系统登记码、
sub 为 AD 短账号的 RS256 令牌。通过后按 username 找已启用用户，发一张普通会话 JWT。
"""
from __future__ import annotations

import logging

import jwt
from jwt import PyJWKClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.response import BizException
from app.core.security import create_access_token
from app.modules.auth.models import User
from app.modules.settings.branding import session_expire_seconds

logger = logging.getLogger(__name__)

# 齐心换票 JWT 的签发者，必须全等。
MCP_ISSUER = "mcp"
# 只接受 RS256。不放开 HS256，避免把公钥当 HMAC 密钥来验。
_ALLOWED_ALGS = ["RS256"]

# 按 JWKS 地址复用客户端，公钥有缓存，避免每次换票都打网关。
_jwks_clients: dict[str, PyJWKClient] = {}


def exchange_mcp_token(
    db: Session,
    authorization: str,
    *,
    jwks_url: str,
    audience: str,
    resolve_key=None,
) -> dict:
    """把齐心换票 JWT 换成发布平台登录令牌。

    jwks_url、audience 任一为空则 503，不验票、不猜网关。
    resolve_key 只给测试注入公钥；生产不传，改从 jwks_url 取。
    返回 access_token、token_type、expires_in。失败抛 BizException，正文不带令牌。
    """
    jwks = (jwks_url or "").strip()
    aud = (audience or "").strip()
    if not jwks or not aud:
        raise BizException.service_unavailable("换票未配置")

    raw = _bearer(authorization)
    claims = _verify_claims(raw, jwks_url=jwks, audience=aud, resolve_key=resolve_key)
    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise BizException.unauthorized("换票令牌无效")

    user = _active_user(db, sub)
    seconds = session_expire_seconds(db)
    token = create_access_token(
        user.id,
        user.username,
        bool(user.is_admin),
        expire_seconds=seconds,
    )
    logger.info("MCP 换票成功 sub=%s user_id=%s", sub[:64], user.id)
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": seconds,
    }


def _bearer(authorization: str) -> str:
    """从 Authorization 取出 Bearer 令牌。缺失或格式不对一律 401，不区分原因。"""
    text = (authorization or "").strip()
    prefix = "bearer "
    if len(text) <= len(prefix) or text[:len(prefix)].lower() != prefix:
        raise BizException.unauthorized("换票令牌无效")
    token = text[len(prefix):].strip()
    if not token or any(ch.isspace() for ch in token):
        raise BizException.unauthorized("换票令牌无效")
    return token


def _signing_key(raw: str, jwks_url: str):
    """按 JWKS 地址取验签公钥。同一地址复用客户端。"""
    client = _jwks_clients.get(jwks_url)
    if client is None:
        client = PyJWKClient(jwks_url, timeout=5)
        _jwks_clients[jwks_url] = client
    return client.get_signing_key_from_jwt(raw).key


def _verify_claims(raw: str, *, jwks_url: str, audience: str, resolve_key) -> dict:
    """验签并核对 iss、aud、过期时间。异常信息可能含令牌，不能回给调用方。"""
    try:
        key = resolve_key(raw) if resolve_key is not None else _signing_key(raw, jwks_url)
        claims = jwt.decode(
            raw,
            key,
            algorithms=_ALLOWED_ALGS,
            issuer=MCP_ISSUER,
            audience=audience,
        )
    except BizException:
        raise
    except Exception as exc:
        logger.warning("MCP 换票验签失败 type=%s", type(exc).__name__)
        raise BizException.unauthorized("换票令牌无效") from exc
    if not isinstance(claims, dict):
        raise BizException.unauthorized("换票令牌无效")
    return claims


def _active_user(db: Session, sub: str) -> User:
    """用 AD 短账号找启用中的本地用户。没有或已禁用都是 403，不建号。"""
    user = db.scalar(select(User).where(func.lower(User.username) == sub.lower()))
    if user is None or "__merged" in (user.username or ""):
        logger.info("MCP 换票拒绝，没有这个账号 sub=%s", sub[:64])
        raise BizException.forbidden("发布平台没有这个账号")
    if (user.status or "active") != "active":
        logger.info("MCP 换票拒绝，账号已禁用 sub=%s", sub[:64])
        raise BizException.forbidden("账号已禁用，请联系管理员")
    return user
