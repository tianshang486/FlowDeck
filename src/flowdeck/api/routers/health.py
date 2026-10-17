"""健康检查（免认证）。"""

from datetime import datetime

from fastapi import APIRouter

from flowdeck._version import __version__
from flowdeck.database import repository

router = APIRouter(tags=["Health"])


@router.get("/health")
def health() -> dict:
    local = datetime.now().astimezone()
    offset = local.strftime("%z")
    expected = repository.get_expected_utc_offset().replace(":", "").strip()
    return {
        "status": "ok",
        "version": __version__,
        "server_timezone": {
            "name": local.tzname() or "",
            "utc_offset": offset,
        },
        "timezone_mismatch": bool(expected) and offset != expected,
    }
