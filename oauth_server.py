# oauth_server.py
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv(override=True)            # ← СНАЧАЛА грузим .env!

from aiohttp import web
import logging
from bitrix_oauth import exchange_code_for_token  # ← ПОТОМ импортируем

logging.basicConfig(level=logging.INFO)

PORTAL = os.getenv("BITRIX_PORTAL", "").rstrip("/")
CLIENT_ID = os.getenv("BITRIX_CLIENT_ID", "")
REDIRECT = os.getenv("BITRIX_REDIRECT", "http://localhost:8081/oauth")

INSTALL_URL = f"{PORTAL}/marketplace/local/app/{CLIENT_ID}/install/"

async def handle_root(request: web.Request):
    text = (
        "OAuth server is running.<br>"
        f"1) Open: <a href='{INSTALL_URL}' target='_blank'>{INSTALL_URL}</a><br>"
        f"2) Redirect URI: <code>{REDIRECT}</code>"
    )
    return web.Response(text=text, content_type="text/html")

async def handle_oauth(request: web.Request):
    code = request.query.get("code")
    if not code:
        return web.Response(text="No code in query", status=400)
    try:
        logging.info("Got code, exchanging...")
        await exchange_code_for_token(code)
        return web.Response(text="OK. Token saved to bitrix_token.json.")
    except Exception as e:
        logging.exception("OAuth exchange failed")
        return web.Response(text=f"Error: {e}", status=500)

app = web.Application()
app.router.add_get("/", handle_root)
app.router.add_get("/oauth", handle_oauth)

if __name__ == "__main__":
    print("======== Open this in browser: http://localhost:8081/ ========")
    web.run_app(app, port=8081)
