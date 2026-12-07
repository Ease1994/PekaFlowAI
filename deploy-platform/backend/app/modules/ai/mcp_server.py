"""MCP Server：技能注册表对外暴露，权限 = 当前用户。

换票不走登录态。齐心用自己的短 JWT 换发布平台令牌，之后的 list/call 才带这张令牌。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import CurrentUser, get_current_user
from app.core.response import BizException
from app.db.session import get_db
from app.modules.ai.chat import execute_tool
from app.modules.ai.mcp_token import exchange_mcp_token
from app.modules.ai.registry import get_skill, mcp_tools
from app.modules.ai.skills import load_all

router = APIRouter(prefix="/mcp", tags=["MCP Server"])


@router.post("/token", summary="齐心 MCP 换票")
def mcp_exchange_token(request: Request, db: Session = Depends(get_db)):
    """验齐心换票 JWT，返回发布平台登录令牌。正文是平铺 JSON，不套统一响应包。

    未配置 JWKS 或系统码时 503。验签失败 401。没有对应的启用用户 403。
    """
    return exchange_mcp_token(
        db,
        request.headers.get("authorization", ""),
        jwks_url=settings.mcp_token_jwks_url,
        audience=settings.mcp_token_audience,
    )


@router.post("/tools/list", summary="MCP 工具列表")
def mcp_tools_list(_: CurrentUser = Depends(get_current_user)):
    load_all()
    return {
        "tools": [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t.get("parameters") or {"type": "object", "properties": {}},
            }
            for t in mcp_tools()
        ]
    }


@router.post("/tools/call", summary="MCP 工具调用（以用户身份鉴权）")
def mcp_tools_call(
    body: dict,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(get_current_user),
):
    load_all()
    tool = body.get("name", "")
    args = body.get("arguments", {})
    skill = get_skill(tool)
    if skill and skill.confirm and skill.risk == "destructive" and not str(tool).startswith("propose_"):
        if not body.get("user_confirmed"):
            raise BizException.bad_request(
                f"工具 {tool} 属于高风险操作，需要用户在界面显式确认后才能执行"
            )
    result = execute_tool(db, tool, args, current, confirmed=bool(body.get("user_confirmed")))
    return {"content": [{"type": "text", "text": str(result)}], "isError": isinstance(result, dict) and "error" in result}
