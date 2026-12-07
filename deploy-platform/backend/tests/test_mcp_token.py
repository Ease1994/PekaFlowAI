"""齐心换票：未配置拒绝，验签失败 401，没有启用用户 403，成功签发可登录的平台 JWT。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.response import BizException
from app.core.security import decode_access_token
from app.db.base import Base
from app.modules.ai.mcp_token import MCP_ISSUER, exchange_mcp_token
from app.modules.auth.models import User

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PUBLIC = _PRIVATE.public_key()
_JWKS = "https://mcp.test/.well-known/jwks.json"
_AUD = "pekaflow"


def _db() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[User.__table__])
    return Session(engine)


def _user(db: Session, *, username: str = "yongjiang.lin", status: str = "active") -> User:
    row = User(
        username=username,
        display_name=username,
        email=f"{username}@mail.test",
        password_hash="x",
        is_admin=False,
        source="ldap",
        status=status,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _sign(**claims) -> str:
    """用测试私钥签一张齐心换票 JWT。"""
    payload = {"iss": MCP_ISSUER, "aud": _AUD, "sub": "yongjiang.lin"}
    payload.update(claims)
    if "exp" not in payload:
        payload["exp"] = datetime.now(timezone.utc) + timedelta(minutes=5)
    return jwt.encode(payload, _PRIVATE, algorithm="RS256")


def _exchange(db: Session, authorization: str, **kwargs):
    return exchange_mcp_token(
        db,
        authorization,
        jwks_url=kwargs.get("jwks_url", _JWKS),
        audience=kwargs.get("audience", _AUD),
        resolve_key=kwargs.get("resolve_key", lambda _token: _PUBLIC),
    )


def test_unconfigured_refuses_without_verifying() -> None:
    db = _db()
    called = {"n": 0}

    def _key(_token):
        called["n"] += 1
        return _PUBLIC

    with pytest.raises(BizException) as exc:
        _exchange(db, f"Bearer {_sign()}", jwks_url="", audience=_AUD, resolve_key=_key)
    assert exc.value.code == 503
    with pytest.raises(BizException) as exc:
        _exchange(db, f"Bearer {_sign()}", jwks_url=_JWKS, audience="  ", resolve_key=_key)
    assert exc.value.code == 503
    assert called["n"] == 0


def test_exchange_issues_platform_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.ai.mcp_token.session_expire_seconds", lambda _db: 86400)
    db = _db()
    user = _user(db)
    out = _exchange(db, f"Bearer {_sign(sub='Yongjiang.Lin')}")
    assert out["token_type"] == "Bearer"
    assert out["expires_in"] == 86400
    claims = decode_access_token(out["access_token"])
    assert claims["sub"] == str(user.id)
    assert claims["username"] == user.username
    assert "purpose" not in claims


@pytest.mark.parametrize(
    "authorization",
    ["", "Bearer", "Basic abc", "Bearer a.b.c extra"],
)
def test_missing_or_malformed_bearer_is_401(authorization: str) -> None:
    db = _db()
    with pytest.raises(BizException) as exc:
        _exchange(db, authorization)
    assert exc.value.code == 401


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "other"},
        {"aud": "bms"},
        {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        {"sub": ""},
    ],
)
def test_bad_claims_are_401(claims: dict) -> None:
    db = _db()
    _user(db)
    with pytest.raises(BizException) as exc:
        _exchange(db, f"Bearer {_sign(**claims)}")
    assert exc.value.code == 401
    assert "eyJ" not in exc.value.message


def test_hs256_is_rejected() -> None:
    db = _db()
    _user(db)
    token = jwt.encode(
        {
            "iss": MCP_ISSUER,
            "aud": _AUD,
            "sub": "yongjiang.lin",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        "not-the-rsa-key",
        algorithm="HS256",
    )
    with pytest.raises(BizException) as exc:
        _exchange(db, f"Bearer {token}")
    assert exc.value.code == 401


def test_unknown_or_disabled_user_is_403(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.ai.mcp_token.session_expire_seconds", lambda _db: 86400)
    db = _db()
    with pytest.raises(BizException) as exc:
        _exchange(db, f"Bearer {_sign(sub='nobody')}")
    assert exc.value.code == 403

    _user(db, username="disabled.user", status="disabled")
    with pytest.raises(BizException) as exc:
        _exchange(db, f"Bearer {_sign(sub='disabled.user')}")
    assert exc.value.code == 403


def test_route_is_mounted_without_user_session() -> None:
    from app.modules.ai.mcp_server import router

    route = next(r for r in router.routes if getattr(r, "path", None) == "/mcp/token")
    assert "POST" in route.methods
    names = []

    def walk(dep) -> None:
        call = getattr(dep, "call", None)
        if call is not None:
            names.append(getattr(call, "__name__", ""))
        for child in getattr(dep, "dependencies", None) or []:
            walk(child)

    walk(route.dependant)
    assert "get_current_user" not in names
    assert "get_current_admin" not in names
