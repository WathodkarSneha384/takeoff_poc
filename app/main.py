from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import base64
import hashlib
import hmac
import os
import secrets
import urllib.parse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.db import init_db

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    from app.pipeline import resume_interrupted
    resume_interrupted()        # drawings cut off by a restart are read again
    yield


app = FastAPI(title="Takeoff AI", version="0.1.0", lifespan=lifespan,
              description="Upload civil/structural drawings, extract quantities per floor, "
                          "supervisor review, export to Excel/PDF/Solver.")
PASSWORD = os.getenv("TAKEOFF_PASSWORD", "")
COOKIE = "takeoff_auth"
TOKEN = hmac.new(PASSWORD.encode(), b"takeoff-ai-session", hashlib.sha256).hexdigest() if PASSWORD else ""

LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CES · Concrete take-off - sign in</title><link rel="icon" href="/assets/ces-icon.png"><style>
body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;background:#faf8f5;display:grid;place-items:center;min-height:100vh}
.box{background:#fff;border:1px solid #e6e3de;border-radius:14px;width:340px;overflow:hidden;box-shadow:0 8px 30px rgba(0,0,0,.06)}
.logo{background:#000;padding:18px 22px}.logo img{display:block;width:100%;height:auto}
form{padding:24px 26px 26px}
h1{font-size:19px;margin:0 0 4px;color:#1b1d21}p{color:#646a73;font-size:13px;margin:0 0 16px}
input{width:100%;box-sizing:border-box;padding:10px;border:1px solid #e0dcd6;border-radius:8px;font:inherit}
input:focus{outline:2px solid #f6c78f;border-color:#f8931f}
button{margin-top:12px;width:100%;padding:10px;border:0;border-radius:8px;background:#f8931f;color:#fff;font:inherit;font-weight:600;cursor:pointer}
button:hover{background:#e07b06}
.err{color:#b3261e;font-size:13px;margin-top:10px}</style></head><body>
<div class="box"><div class="logo"><img src="/assets/ces-logo.png" alt="Concrete Engineering Solutions"></div>
<form method="post" action="/login"><h1>Concrete take-off</h1><p>Enter the password you were given.</p>
<input type="password" name="password" placeholder="Password" autofocus required />
<button>Sign in</button>__ERR__</form></div></body></html>"""


def _authed(request: Request) -> bool:
    if secrets.compare_digest(request.cookies.get(COOKIE, ""), TOKEN):
        return True
    auth = request.headers.get("authorization", "")       # still accepted for scripts / API use
    if auth.lower().startswith("basic "):
        try:
            _, _, pwd = base64.b64decode(auth[6:]).decode().partition(":")
            return secrets.compare_digest(pwd, PASSWORD)
        except Exception:
            return False
    return False


@app.post("/login")
async def login(request: Request):
    body = (await request.body()).decode()
    pwd = urllib.parse.parse_qs(body).get("password", [""])[0]
    if PASSWORD and secrets.compare_digest(pwd, PASSWORD):
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, TOKEN, httponly=True, samesite="lax", secure=request.url.scheme == "https",
                        max_age=60 * 60 * 24 * 14)
        return resp
    return HTMLResponse(LOGIN_PAGE.replace("__ERR__", '<div class="err">Wrong password - try again.</div>'), status_code=401)


@app.get("/healthz")
async def healthz():
    """For the hosting platform's health check (no data, no sign-in)."""
    return {"ok": True}


@app.get("/logout")
async def logout():
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


@app.middleware("http")
async def password_gate(request: Request, call_next):
    """Optional shared password (set TAKEOFF_PASSWORD). People get a sign-in page; the
    session lasts 14 days. Protects the app when it is shared through a public tunnel link."""
    if (PASSWORD and request.url.path not in ("/login", "/healthz") and not request.url.path.startswith("/assets/")
            and not _authed(request)):
        if request.url.path.startswith("/api/"):
            return Response('{"detail": "Sign in first"}', status_code=401, media_type="application/json")
        return HTMLResponse(LOGIN_PAGE.replace("__ERR__", ""), status_code=401)
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".html", ".js", ".css")):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.include_router(router)
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
