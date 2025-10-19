import os
import json
import logging
import base64
import re

import time
from typing import Any, Dict, List
from collections import OrderedDict

import aiohttp
from aiohttp import web
from dotenv import load_dotenv

# ────────────────────────────────────────────────────────────────────────────────
# bootstrap
# ────────────────────────────────────────────────────────────────────────────────
load_dotenv()
logging.basicConfig(level=logging.INFO)

# env
CONNECTOR_ID    = os.getenv("BITRIX_CONNECTOR_ID", "custom_tg_bridge").strip()
LINE_ID_DEFAULT = (os.getenv("BITRIX_LINE_ID") or "").strip()
APP_PORT        = int(os.getenv("APP_PORT", "8082"))

# для отправки назад в Telegram
TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}" if TELEGRAM_BOT_TOKEN else None

# отключить редкий, не всегда доступный на облаке метод
ENABLE_READ_STATUS = False

# ────────────────────────────────────────────────────────────────────────────────
# простой in-memory дедуп с TTL
# ────────────────────────────────────────────────────────────────────────────────
_DEDUP_TTL_SEC = 60 * 5
class DedupCache:
    def __init__(self, maxsize=5000, ttl=_DEDUP_TTL_SEC):
        self.store = OrderedDict()
        self.maxsize = maxsize
        self.ttl = ttl

    def seen(self, key: str) -> bool:
        now = time.time()
        # очистим протухшее (LRU с TTL)
        drop = []
        for k, (ts, _) in list(self.store.items()):
            if now - ts > self.ttl:
                drop.append(k)
            else:
                break
        for k in drop:
            self.store.pop(k, None)

        if key in self.store:
            ts, cnt = self.store.pop(key)
            self.store[key] = (ts, cnt + 1)
            return True

        # добавим
        self.store[key] = (now, 1)
        # обрежем по LRU
        while len(self.store) > self.maxsize:
            self.store.popitem(last=False)
        return False

DEDUP = DedupCache()

# ────────────────────────────────────────────────────────────────────────────────
# helpers
# ────────────────────────────────────────────────────────────────────────────────

def svg_data_url(svg_str: str) -> str:
    b64 = base64.b64encode(svg_str.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"

def _public_base(request: web.Request) -> str:
    proto = request.headers.get("X-Forwarded-Proto") or request.scheme
    host  = request.headers.get("Host") or f"localhost:{APP_PORT}"
    return f"{proto}://{host}"

async def _post_json(url: str, *, params=None, json_body=None, form_body=None, timeout=30):
    async with aiohttp.ClientSession() as s:
        async with s.post(url, params=params, json=json_body, data=form_body, timeout=timeout) as r:
            ct = r.headers.get("Content-Type", "")
            try:
                return await (r.json() if "json" in ct else r.text())
            except Exception:
                return await r.text()

async def _b24_call_json(domain: str, access_token: str, method: str, payload: dict):
    url = f"https://{domain}/rest/{method.lstrip('/')}"
    res = await _post_json(url, params={"auth": access_token}, json_body=payload)
    logging.info("B24 %s -> %s", method, res)
    return res

async def _b24_call_form(domain: str, access_token: str, method: str, payload: dict):
    url = f"https://{domain}/rest/{method.lstrip('/')}"
    res = await _post_json(url, params={"auth": access_token}, form_body=payload)
    logging.info("B24 %s (form) -> %s", method, res)
    return res

def _normalize_install_payload(post: Dict[str, Any]) -> Dict[str, Any]:
    """
    Превращаем:
      auth[access_token] -> payload['auth']['access_token']
      data[ACTIVE]       -> payload['data']['ACTIVE']
    Остальное не критично.
    """
    data, auth = {}, {}
    br = re.compile(r"^([^\[]+)\[([^\]]+)\]$")
    for k, v in post.items():
        m = br.match(k)
        if not m:
            continue
        top, sub = m.group(1), m.group(2)
        if top == "data":
            data[sub] = v
        elif top == "auth":
            auth[sub] = v

    return {
        "event": post.get("event") or "",
        "event_handler_id": post.get("event_handler_id") or "",
        "data": data,
        "auth": auth,
        "domain": auth.get("domain"),
    }

def _unbracket_form(flat: Dict[str, Any]) -> Dict[str, Any]:
    """
    Универсальный распаковщик плоской формы вида:
      data[MESSAGES][0][im][chat_id] = 123
    в иерархию словарей/списков.
    """
    root: Dict[str, Any] = {}
    for k, v in flat.items():
        # разобьём на базовый ключ и цепочку под-ключей в []
        parts: List[str] = []
        base, *brackets = re.split(r"(\[[^\]]*\])", k)
        base = base.strip()
        if base:
            parts.append(base)
        for b in brackets:
            if not b:
                continue
            if b[0] == '[' and b[-1] == ']':
                parts.append(b[1:-1])  # без скобок

        # спускаемся по дереву
        cur = root
        for i, p in enumerate(parts):
            is_last = (i == len(parts) - 1)

            # если индекс-число → работаем со списком
            if p.isdigit():
                idx = int(p)
                if not isinstance(cur, list):
                    raise ValueError(f"Unexpected list index at non-list node for key {k}")

                while len(cur) <= idx:
                    cur.append({})
                if is_last:
                    cur[idx] = v
                else:
                    if not isinstance(cur[idx], (dict, list)):
                        cur[idx] = {}
                    cur = cur[idx]
            else:
                if is_last:
                    if isinstance(cur, list):
                        raise ValueError(f"Unexpected dict key after list for key {k}")
                    cur[p] = v
                else:
                    nxt = parts[i + 1]
                    if nxt.isdigit():
                        cur.setdefault(p, [])
                        if not isinstance(cur[p], list):
                            cur[p] = []
                        cur = cur[p]
                    else:
                        cur.setdefault(p, {})
                        if not isinstance(cur[p], dict):
                            cur[p] = {}
                        cur = cur[p]

    return root

def _safe_int(value, default=None):
    try:
        return int(value)
    except Exception:
        return default

# ────────────────────────────────────────────────────────────────────────────────
# ДОП. ПОМОЩНИКИ ДЛЯ ОБРАБОТЧИКА
# ────────────────────────────────────────────────────────────────────────────────

def _get_str(v) -> str:
    return str(v) if v is not None else ""

def _mk_messages_payload(msg_items):
    """
    Превращаем список словарей вида:
      { "b24_mid": "...", "chat_id": "...", "external_id": "..." }
    в плоский payload MESSAGES[] для imconnector.send.status.delivery.
    Используем external_message_id (совместимо с облаком).
    """
    payload = {}
    for idx, it in enumerate(msg_items):
        i = str(idx)
        payload[f"MESSAGES[{i}][im][message_id]"] = _get_str(it["b24_mid"])
        if it.get("chat_id"):
            payload[f"MESSAGES[{i}][im][chat_id]"] = _get_str(it["chat_id"])
        payload[f"MESSAGES[{i}][external_message_id]"] = _get_str(it["external_id"])
    return payload

async def _send_delivery(domain, token, connector_id, line_id, items, tag=""):
    """
    items = [{ b24_mid: str, chat_id: str|None, external_id: str }]
    """
    base = {
        "CONNECTOR": connector_id or CONNECTOR_ID,
        "LINE": line_id or LINE_ID_DEFAULT,
    }
    base.update(_mk_messages_payload(items))
    res = await _b24_call_form(domain, token, "imconnector.send.status.delivery", base)
    logging.info("DELIVERY STATUS %s -> %s", tag, res)
    return res

async def _send_tg_text(bot_token, chat_id, text):
    if not bot_token:
        logging.error("TG: TELEGRAM_BOT_TOKEN пуст — отправка невозможна")
        return False, None, {"error": "no_bot_token"}
    try:
        chat_id_int = int(str(chat_id))
    except Exception:
        logging.error("TG: некорректный chat_id=%r — пропускаю", chat_id)
        return False, None, {"error": "bad_chat_id"}

    async with aiohttp.ClientSession() as s:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        try:
            async with s.post(url, json={"chat_id": chat_id_int, "text": text}, timeout=30) as r:
                data = await r.json()
        except Exception as e:
            logging.exception("TG sendMessage exception")
            return False, None, {"error": str(e)}

    logging.info("TG sendMessage -> %s", data)
    ok = bool(data.get("ok"))
    mid = data.get("result", {}).get("message_id")
    return ok, (str(mid) if mid is not None else None), data

# ────────────────────────────────────────────────────────────────────────────────
# HTTP handlers
# ────────────────────────────────────────────────────────────────────────────────

async def handle_install(request: web.Request):
    """
    - placement.list → выбираем SETTING_CONNECTOR (или совместимый)
    - placement.bind  → привязываем наш /b24/events как UI handler
    - imconnector.register → регистрируем коннектор с ICON[DATA_IMAGE] и явным PLACEMENT
    - (опция) connector.data.set + activate для LINE_ID_DEFAULT
    - (опция) event.bind на OnImConnectorMessageAdd (идемпотентно)
    """
    post = dict(await request.post())
    logging.info("INSTALL RAW: %s", json.dumps(post, ensure_ascii=False))
    payload = _normalize_install_payload(post)
    logging.info("INSTALL NORMALIZED: %s", json.dumps(payload, ensure_ascii=False))

    auth   = payload.get("auth") or {}
    domain = payload.get("domain") or auth.get("domain")
    token  = auth.get("access_token")
    if not domain or not token:
        return web.json_response({"error": "no_auth", "desc": "no domain/access_token"}, status=400)

    public_base = _public_base(request)
    handler_url = f"{public_base}/b24/events"

    # 1) placement.list
    plist = await _b24_call_form(domain, token, "placement.list", {})
    raw   = (plist.get("result") or [])
    available = set()
    if raw and isinstance(raw[0], str):
        available = set(raw)
    else:
        for it in raw:
            p = it.get("placement") or it.get("PLACEMENT")
            if p:
                available.add(p)

    CANDIDATES = [
        "IMCONNECTOR_CONNECTOR_SETTINGS",
        "IMCONNECTOR_CONNECTOR",
        "IMCONNECTOR",
        "SETTING_CONNECTOR",
    ]
    placement_to_bind = next((p for p in CANDIDATES if p in available), None)
    if not placement_to_bind:
        return web.json_response({
            "error": "no_placement",
            "available": sorted(list(available)),
        }, status=200)

    # 2) placement.bind (идемпотентно)
    bind = await _b24_call_form(domain, token, "placement.bind", {
        "PLACEMENT": placement_to_bind,
        "HANDLER": handler_url,
        "TITLE": f"Telegram Bridge ({placement_to_bind})",
        "DESCRIPTION": "Custom Telegram connector",
    })
    if isinstance(bind, dict) and bind.get("error"):
        if "already binded" in str(bind.get("error_description", "")).lower():
            logging.info("PLACEMENT already bound for %s -> %s, продолжаем", placement_to_bind, handler_url)
        else:
            return web.json_response({"error": "placement_bind_failed", "desc": bind}, status=200)

    # 3) register коннектора с иконкой
    svg_icon = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">
      <circle cx="24" cy="24" r="24" fill="#2AABEE"/>
      <path fill="#fff" d="M36.4 13.8L9.9 24.2c-1 .4-1 1.8.1 2.2l6.7 2.3 2.6 8c.3 1 1.6 1.3 2.3.6l3.8-3.8 6.9 5.1c.9.7 2.2.2 2.5-.9l4-19.1c.3-1.2-.9-2.3-2.4-1.8zM18 26.2l13.4-8.4-9.9 10.8-.3 4.8-3.2-7.2z"/>
    </svg>
    """.strip()
    icon_data = svg_data_url(svg_icon)

    reg = await _b24_call_form(domain, token, "imconnector.register", {
        "ID": CONNECTOR_ID,
        "NAME": "Telegram Bridge",
        "ICON[DATA_IMAGE]": icon_data,
        "ICON_DISABLED[DATA_IMAGE]": icon_data,
        "CHAT_GROUP": "N",
        "PLACEMENT": placement_to_bind,
        "PLACEMENT_HANDLER": handler_url,
    })
    logging.info("REGISTER RESULT: %s", reg)

    # (необязательно) автопривязка к линии и активация
    if LINE_ID_DEFAULT:
        ds = await _b24_call_json(domain, token, "imconnector.connector.data.set", {
            "CONNECTOR": CONNECTOR_ID,
            "LINE": LINE_ID_DEFAULT,
            "DATA": {
                "ENABLED": "Y",
                "HANDLER": handler_url,
                "REGISTER_URL": handler_url,
                "CUSTOM": "Y",
                "CAN_USE_CUSTOM_DATA": "Y",
            },
        })
        logging.info("connector.data.set: %s", ds)

        act = await _b24_call_json(domain, token, "imconnector.activate", {
            "CONNECTOR": CONNECTOR_ID,
            "LINE": LINE_ID_DEFAULT,
            "ACTIVE": "Y",
        })
        logging.info("imconnector.activate: %s", act)

    # (идемпотентно) подпишемся на событие
    await _b24_call_form(domain, token, "event.bind", {
        "EVENT": "OnImConnectorMessageAdd",
        "HANDLER": handler_url,  # тот же endpoint
    })
    logging.info("EVENT.BIND OnImConnectorMessageAdd -> done (or already bound)")

    return web.json_response({"result": "ok"})

# --- ПОМОЩНИКИ ДЛЯ handle_events уже объявлены выше ---

async def handle_events(request: web.Request):
    """
    Обрабатывает исходящее из Б24 событие:
      event = ONIMCONNECTORMESSAGEADD (оператор отправил в ОЛ)
      data[MESSAGES][i][im][message_id] — ID, который подтверждаем
      data[MESSAGES][i][im][chat_id]    — полезно передавать в payload
      data[MESSAGES][i][message][text]  — текст
      data[MESSAGES][i][chat][id]       — внешний чат (в вашей схеме — TG user id)
    """
    # Bitrix может прислать form-data, а может JSON; парсим оба варианта
    try:
        raw = await request.json()
        is_json = True
    except Exception:
        raw = dict(await request.post())
        is_json = False

    if is_json:
        logging.info("B24 EVENT (JSON): %s", json.dumps(raw, ensure_ascii=False))
        post = raw

        def get(path, default=None):
            ref = post
            for p in path:
                if not isinstance(ref, dict) or p not in ref:
                    return default
                ref = ref[p]
            return ref

        event = _get_str(get(["event"])).upper()
        auth = get(["auth"], {}) or {}
        domain = auth.get("domain") or get(["DOMAIN"])
        token = auth.get("access_token")

        connector_id = get(["data", "CONNECTOR"]) or get(["CONNECTOR"]) or CONNECTOR_ID
        line_id = get(["data", "LINE"]) or get(["LINE"]) or LINE_ID_DEFAULT
        messages = get(["data", "MESSAGES"], []) or []
    else:
        logging.info("B24 EVENT (FORM): %s", json.dumps(raw, ensure_ascii=False))
        event = _get_str(raw.get("event")).upper()

        # auth
        auth = {"access_token": raw.get("auth[access_token]"), "domain": raw.get("auth[domain]")}
        domain = auth.get("domain") or raw.get("DOMAIN")
        token = auth.get("access_token")

        connector_id = raw.get("data[CONNECTOR]") or raw.get("CONNECTOR") or CONNECTOR_ID
        line_id = raw.get("data[LINE]") or raw.get("LINE") or LINE_ID_DEFAULT

        # соберём список индексов для data[MESSAGES][i]...
        idxs = set()
        pat = re.compile(r"^data\[MESSAGES\]\[(\d+)\]\[")
        for k in raw.keys():
            m = pat.match(k)
            if m:
                idxs.add(int(m.group(1)))

        messages = []
        for i in sorted(list(idxs)):
            msg = {
                "im": {
                    "message_id": raw.get(f"data[MESSAGES][{i}][im][message_id]"),
                    "chat_id":    raw.get(f"data[MESSAGES][{i}][im][chat_id]"),
                },
                "message": {
                    "user_id": raw.get(f"data[MESSAGES][{i}][message][user_id]"),
                    "text":    raw.get(f"data[MESSAGES][{i}][message][text]"),
                },
                "chat": {
                    "id": raw.get(f"data[MESSAGES][{i}][chat][id]"),
                }
            }
            messages.append(msg)

    # интересует только исходящее из ОЛ
    if event != "ONIMCONNECTORMESSAGEADD":
        return web.json_response({"result": "ok"})

    if not (domain and token):
        logging.error("EVENT: no domain/token")
        return web.json_response({"result": "ok"})

    if not (connector_id and line_id):
        logging.error("EVENT: no CONNECTOR/LINE")
        return web.json_response({"result": "ok"})

    # Собираем партии сообщений
    items_temp = []   # для временной квитанции
    items_final = []  # для финальной квитанции
    tg_requests = []  # [(b24_mid, ext_chat, text, chat_id)]

    # ДЕДУП исходящих от Б24 (по im.message_id)
    for m in messages:
        im = m.get("im") or {}
        b24_mid = _get_str(im.get("message_id"))
        if not b24_mid:
            continue

        dedup_key = f"b24_out:{b24_mid}"
        if DEDUP.seen(dedup_key):
            logging.info("DEDUP: skip duplicate message_id=%s", b24_mid)
            continue

        chat_id  = _get_str(im.get("chat_id")) or None      # для payload
        ext_chat = _get_str((m.get("chat") or {}).get("id"))  # внешний чат (TG user id)
        text     = _get_str((m.get("message") or {}).get("text"))

        # TEMP квитанция — сразу (гасим «часики»)
        items_temp.append({"b24_mid": b24_mid, "chat_id": chat_id, "external_id": f"tmp:{b24_mid}"})

        if not ext_chat:
            logging.warning("EVENT: no external chat id for message_id=%s; skip TG send", b24_mid)
            continue
        tg_requests.append((b24_mid, ext_chat, text, chat_id))

    # Темповая доставка
    if items_temp:
        await _send_delivery(domain, token, connector_id, line_id, items_temp, tag="(temp)")

    # Отправляем в TG и набираем финальный пакет
    for b24_mid, ext_chat, text, chat_id in tg_requests:
        ok, tg_mid, _ = await _send_tg_text(TELEGRAM_BOT_TOKEN, ext_chat, text)
        if not ok or not tg_mid:
            logging.error("TG send failed for b24_mid=%s", b24_mid)
            continue

        # ДЕДУП финалки — если та же финалка уже уходила, пропустим
        final_key = f"b24_out_final:{b24_mid}"
        if DEDUP.seen(final_key):
            logging.info("DEDUP: skip final delivery for message_id=%s", b24_mid)
            continue

        items_final.append({"b24_mid": b24_mid, "chat_id": chat_id, "external_id": tg_mid})

    # Финальная доставка — перепривязка на реальный external id (telegram.message_id)
    if items_final:
        await _send_delivery(domain, token, connector_id, line_id, items_final, tag="(final)")

    # (опционально) read-статус
    if ENABLE_READ_STATUS and items_final:
        try:
            read_payload = {"CONNECTOR": connector_id, "LINE": line_id}
            # соберём плоско: MESSAGES[i][im][message_id] = b24_mid
            for idx, it in enumerate(items_final):
                i = str(idx)
                read_payload[f"MESSAGES[{i}][im][message_id]"] = it["b24_mid"]
            res3 = await _b24_call_form(domain, token, "imconnector.send.status.read", read_payload)
            logging.info("READ STATUS -> %s", res3)
        except Exception:
            logging.exception("read status send failed")

    return web.json_response({"result": "ok"})

async def health(_):
    return web.json_response({"ok": True})

async def root(_):
    return web.json_response({"ok": True, "endpoints": ["/install.php", "/b24/events", "/health"]})

# ────────────────────────────────────────────────────────────────────────────────
# app
# ────────────────────────────────────────────────────────────────────────────────
app = web.Application()
app.router.add_post("/install.php", handle_install)
app.router.add_post("/b24/events", handle_events)
app.router.add_get("/health", health)
app.router.add_get("/", root)

if __name__ == "__main__":
    logging.info(f"Starting on http://0.0.0.0:{APP_PORT}")
    web.run_app(app, host="0.0.0.0", port=APP_PORT)
