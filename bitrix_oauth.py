import os, json, time
from pathlib import Path
from typing import Dict, Any
import aiohttp

TOKEN_FILE = Path("bitrix_token.json")
OAUTH_TOKEN_URL = "https://oauth.bitrix.info/oauth/token/"

def _env():
    portal = os.getenv("BITRIX_PORTAL", "").rstrip("/")
    client_id = os.getenv("BITRIX_CLIENT_ID", "")
    client_secret = os.getenv("BITRIX_CLIENT_SECRET", "")
    redirect = os.getenv("BITRIX_REDIRECT", "")
    if not portal or not client_id or not client_secret or not redirect:
        raise RuntimeError("BITRIX_* переменные не заданы. Проверь .env")
    return portal, client_id, client_secret, redirect

def _load_token() -> Dict[str, Any]:
    if TOKEN_FILE.exists():
        try:
            return json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}

def _save_token(data: Dict[str, Any]) -> None:
    data = dict(data or {})
    data["obtained_at"] = int(time.time())
    TOKEN_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

async def exchange_code_for_token(code: str) -> Dict[str, Any]:
    portal, client_id, client_secret, redirect = _env()
    payload = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect,
        "code": code,
    }
    async with aiohttp.ClientSession() as s:
        async with s.post(OAUTH_TOKEN_URL, data=payload, timeout=25) as r:
            data = await r.json()
            if "access_token" not in data or "refresh_token" not in data:
                raise RuntimeError(f"OAuth error: {data}")
            _save_token(data)
            return data

async def _refresh_token(tok: Dict[str, Any]) -> Dict[str, Any]:
    _, client_id, client_secret, _ = _env()
    if not tok.get("refresh_token"):
        raise RuntimeError("Нет refresh_token, переустанови приложение (oauth_server.py)")
    payload = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": tok["refresh_token"],
    }
    async with aiohttp.ClientSession() as s:
        async with s.post(OAUTH_TOKEN_URL, data=payload, timeout=25) as r:
            data = await r.json()
            if "access_token" not in data or "refresh_token" not in data:
                raise RuntimeError(f"OAuth refresh error: {data}")
            _save_token(data)
            return data

async def _get_fresh_token() -> Dict[str, Any]:
    tok = _load_token()
    if not tok or "access_token" not in tok:
        raise RuntimeError(f"Файл токена отсутствует/пуст: {TOKEN_FILE.resolve()}")
    # простая автообновлялка (≈50 мин)
    if int(time.time()) - int(tok.get("obtained_at", 0)) > 3000:
        tok = await _refresh_token(tok)
    return tok

async def b24(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    portal, *_ = _env()
    tok = await _get_fresh_token()
    url = f"{portal}/rest/{method.lstrip('/')}"
    params = {"auth": tok["access_token"]}
    async with aiohttp.ClientSession() as s:
        async with s.post(url, params=params, json=payload, timeout=30) as r:
            ct = r.headers.get("Content-Type", "")
            return await (r.json() if "json" in ct else r.text())
