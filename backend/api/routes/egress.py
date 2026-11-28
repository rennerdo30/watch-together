"""
Per-user YouTube egress settings (Bring-Your-Own proxy or WireGuard config).

Identity always comes from the verified request identity, never from the
payload, so users can only inspect, configure, test, or clear their own
personal proxy/WireGuard tunnel. Stored credentials and WireGuard private
keys are encrypted at rest and never returned in responses.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

import pydantic
from fastapi import APIRouter, HTTPException, Request, Response

from core.config import RATE_LIMIT_MAX_REQUESTS
from core.rate_limit import check_rate_limit
from core.security import get_user_from_request
from services.egress import EgressValidationError, egress

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["user-egress"])


class UserEgressUpdate(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="ignore")

    mode: Optional[Literal["auto", "proxy", "wireguard"]] = None
    fallback_to_server: Optional[pydantic.StrictBool] = None
    proxy_url: Optional[str] = None
    wireguard_config: Optional[str] = None


def _identity(request: Request) -> str:
    user_email = get_user_from_request(request)
    if not user_email:
        raise HTTPException(status_code=401, detail="User identity required")
    return user_email


@router.get("/user/egress")
async def get_user_egress(request: Request, response: Response):
    user_email = _identity(request)
    response.headers["Cache-Control"] = "private, no-store"
    return {"egress": await egress.get_user_egress_status(user_email)}


@router.put("/user/egress")
async def put_user_egress(request: Request, body: UserEgressUpdate, response: Response):
    user_email = _identity(request)
    check_rate_limit(user_email, scope="user_egress", max_requests=RATE_LIMIT_MAX_REQUESTS)
    response.headers["Cache-Control"] = "private, no-store"
    try:
        status = await egress.update_user_egress(
            user_email,
            mode=body.mode,
            fallback_to_server=body.fallback_to_server,
            proxy_url=body.proxy_url,
            wireguard_config=body.wireguard_config,
        )
    except EgressValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"egress": status}


@router.delete("/user/egress")
async def delete_user_egress(request: Request, response: Response):
    user_email = _identity(request)
    check_rate_limit(user_email, scope="user_egress", max_requests=RATE_LIMIT_MAX_REQUESTS)
    response.headers["Cache-Control"] = "private, no-store"
    return {"egress": await egress.delete_user_egress(user_email)}


@router.post("/user/egress/test")
async def test_user_egress(request: Request, response: Response):
    user_email = _identity(request)
    check_rate_limit(user_email, scope="user_egress_test", max_requests=RATE_LIMIT_MAX_REQUESTS)
    response.headers["Cache-Control"] = "private, no-store"
    try:
        result = await egress.test_user_egress(user_email)
    except EgressValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result
