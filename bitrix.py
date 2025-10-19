import os
import time
from typing import Dict, Any, List
from bitrix_oauth import b24


def _line() -> str:
    v = os.getenv("BITRIX_LINE_ID", "").strip()
    if not v:
        raise RuntimeError("BITRIX_LINE_ID не задан в .env")
    return v

def _connector() -> str:
    v = os.getenv("BITRIX_CONNECTOR_ID", "").strip()
    if not v:
        raise RuntimeError("BITRIX_CONNECTOR_ID не задан в .env")
    return v

async def ol_send_text_from_tg(chat_id: int | str, user_id: int | str, text: str) -> Dict[str, Any]:
    now_ts = int(time.time())  # seconds (required)
    msg_id = f"msg_{now_ts}_{user_id}"

    payload: Dict[str, Any] = {
        "connector": _connector(),
        "line": _line(),
        "messages": [
            {
                "user": {
                    "id": str(user_id),           # REQUIRED
                    "name": f"TG-{user_id}",      # optional
                    # "picture": {"url": "..."},
                    # "url": "https://t.me/...",
                },
                "chat": {
                    "id": str(chat_id),           # REQUIRED
                    # "name": "Telegram chat",    # optional
                    # "url": "https://t.me/..."
                },
                "message": {
                    "id": msg_id,                 # REQUIRED
                    "date": now_ts,               # REQUIRED (timestamp, seconds)
                    "text": text                  # REQUIRED (либо text, либо files[])
                    # "files": [{"url": "https://..."}]
                }
            }
        ]
    }

    print("DEBUG payload to imconnector.send.messages:", payload)
    return await b24("imconnector.send.messages", payload)



async def ol_confirm_delivery(external_message_ids: List[str | int]) -> Dict[str, Any]:
    messages = [{"external_message_id": str(mid)} for mid in external_message_ids]
    payload = {"connector": _connector(), "line": _line(), "messages": messages}
    return await b24("imconnector.send.status.delivery", payload)

# bitrix.py (заменить эти функции)

async def register_connector(name: str, icon_url: str = ""):
    """
    Глобальная регистрация коннектора в портале.
    ВАЖНО: метод ждёт поле ID (а не CONNECTOR/CONNECTOR_ID).
    CHAT_GROUP='N' — чтобы сообщения не склеивались в «групповые».
    """
    cid = _connector()
    payload = {
        "ID": cid,                 # <-- ключевое
        "NAME": name,
        "ICON": icon_url or "",
        "CHAT_GROUP": "N",         # рекомендация из доки
        # "DEL_EXTERNAL_MESSAGES": "Y",  # по желанию
        "NEED_SYSTEM_USER_AUTH": 1,  # по желанию
    }
    return await b24("imconnector.register", payload)




async def bind_connector_to_line(name: str = "", icon_url: str = "", enabled: bool = True):
    handler_url = os.getenv("BITRIX_HANDLER_URL", "").strip()
    data = {}

    if name: data["NAME"] = name
    if icon_url: data["ICON"] = icon_url
    data["ENABLED"] = "Y" if enabled else "N"

    if handler_url:
        data["HANDLER"] = handler_url
        data["REGISTER_URL"] = handler_url     # на некоторых облаках нужно дублировать
        data["CUSTOM"] = "Y"
        data["CAN_USE_CUSTOM_DATA"] = "Y"

    return await b24("imconnector.connector.data.set", {
        "CONNECTOR": _connector(),
        "LINE": _line(),
        "DATA": data
    })




async def activate_connector(status: bool = True) -> Dict[str, Any]:
    """
    Активация/деактивация коннектора в линии.
    На твоём портале поле называется ACTIVE, а не STATUS.
    """
    payload = {
        "CONNECTOR": _connector(),
        "LINE": _line(),
        "ACTIVE": "Y" if status else "N"   # <-- заменили
    }
    return await b24("imconnector.activate", payload)

