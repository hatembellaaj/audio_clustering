"""Authentication: one login (session cookie) for the UI, one bearer token for scripts.

Everything is private unless listed in PUBLIC_PATHS, so a new route is protected by default.
Sessions live in Redis: logging out really revokes them, and changing AUTH_USERNAME or
AUTH_PASSWORD invalidates all of them.
"""
import hashlib
import hmac
import html
import logging
import secrets
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from redis import Redis
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders

from .config import settings

log = logging.getLogger(__name__)

COOKIE = "thermor_session"
PUBLIC_PATHS = {"/health", "/login", "/style.css"}  # exact matches only
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MIN_PASSWORD, MIN_TOKEN = 12, 32
MAX_FAILURES, FAILURE_WINDOW_S = 10, 15 * 60
LOGIN_PAGE = Path(__file__).parent / "login.html"

redis = Redis.from_url(settings.redis_url)
router = APIRouter(include_in_schema=False)


def configured() -> bool:
    return bool(settings.auth_username) and len(settings.auth_password) >= MIN_PASSWORD


def log_config() -> None:
    if not configured():
        log.error("Login disabled: set AUTH_USERNAME and AUTH_PASSWORD (at least %s characters)", MIN_PASSWORD)
    if settings.api_token and len(settings.api_token) < MIN_TOKEN:
        log.error("API_TOKEN ignored: it needs at least %s characters", MIN_TOKEN)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# ---------------------------------------------------------------- sessions
def _session_key(token: str) -> str:
    return "session:" + hashlib.sha256(token.encode()).hexdigest()


def _fingerprint(token: str) -> str:
    """Ties a session to the current credentials."""
    creds = f"{settings.auth_username}\0{settings.auth_password}"
    return hmac.new(token.encode(), creds.encode(), hashlib.sha256).hexdigest()


def _create_session() -> str:
    token = secrets.token_urlsafe(32)
    redis.set(_session_key(token), _fingerprint(token), ex=settings.session_hours * 3600)
    return token


def _valid_session(token: str | None) -> bool:
    if not token or not configured():
        return False
    stored = redis.get(_session_key(token))
    return stored is not None and _same(stored.decode(), _fingerprint(token))


def _valid_bearer(header: str | None) -> bool:
    scheme, _, token = (header or "").partition(" ")
    return (scheme.lower() == "bearer" and len(settings.api_token) >= MIN_TOKEN
            and _same(token.strip(), settings.api_token))


# ---------------------------------------------------------------- middleware
class AuthMiddleware:
    """Pure ASGI, so an upload is refused before its body is read."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or (scope["type"] == "http" and scope["path"] in PUBLIC_PATHS):
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return  # no websocket in this app
        request = Request(scope)
        if not _valid_bearer(request.headers.get("authorization")):
            if not await run_in_threadpool(_valid_session, request.cookies.get(COOKIE)):
                return await self._refuse(request)(scope, receive, send)
            # The browser attaches the cookie by itself: refuse writes triggered by another site
            if (request.method not in SAFE_METHODS
                    and request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")):
                return await JSONResponse({"detail": "Requête refusée"}, 403)(scope, receive, send)

        async def send_private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).setdefault("Cache-Control", "private, no-cache")
            await send(message)

        await self.app(scope, receive, send_private)

    @staticmethod
    def _refuse(request: Request):
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse("/login", 303, headers={"Cache-Control": "no-store"})
        return JSONResponse({"detail": "Authentification requise"}, 401,
                            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})


# ---------------------------------------------------------------- pages
def _page(error: str = "", status: int = 200) -> HTMLResponse:
    if not configured():
        error = f"Connexion désactivée : définissez AUTH_USERNAME et AUTH_PASSWORD ({MIN_PASSWORD} caractères minimum) dans .env."
        status = 503
    block = f'<p class="sent-negatif" role="alert">{html.escape(error)}</p>' if error else ""
    page = LOGIN_PAGE.read_text(encoding="utf-8").replace("<!--error-->", block)
    return HTMLResponse(page, status, headers={"Cache-Control": "no-store"})


def _client_ip(request: Request) -> str:
    # The last X-Forwarded-For entry is the one added by our own reverse proxy
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded or (request.client.host if request.client else "unknown")


@router.get("/login")
def login_page():
    return _page()


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form("")):
    if not configured():
        return _page()
    ip = _client_ip(request)
    key = f"login-failures:{ip}"
    # Count the attempt before checking it, so parallel requests cannot slip past the limit
    with redis.pipeline() as p:
        p.set(key, 0, ex=FAILURE_WINDOW_S, nx=True)
        p.incr(key)
        attempts = p.execute()[1]
    if attempts > MAX_FAILURES:
        return _page("Trop de tentatives. Réessayez dans 15 minutes.", 429)
    user_ok = _same(username.strip(), settings.auth_username)
    if not (_same(password, settings.auth_password) and user_ok):
        log.warning("Failed login from %s", ip)
        return _page("Identifiant ou mot de passe incorrect.", 401)
    redis.delete(key)
    response = RedirectResponse("/", 303)
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, _create_session(), max_age=settings.session_hours * 3600,
                        httponly=True, samesite="lax", secure=https)
    return response


@router.post("/logout")
def logout(request: Request):
    redis.delete(_session_key(request.cookies.get(COOKIE, "")))
    response = RedirectResponse("/login", 303)
    response.delete_cookie(COOKIE)
    return response
