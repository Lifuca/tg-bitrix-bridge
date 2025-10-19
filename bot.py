import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message
from dotenv import load_dotenv

from bitrix import ol_send_text_from_tg

load_dotenv()
logging.basicConfig(level=logging.INFO)

bot = Bot(os.getenv("TELEGRAM_BOT_TOKEN"))
dp = Dispatcher()

# bot.py — внутри handle_text
@dp.message(F.text)
async def handle_text(m: Message):
    from bitrix import ol_send_text_from_tg
    res = await ol_send_text_from_tg(chat_id=m.chat.id, user_id=m.from_user.id, text=m.text)
    print("SEND TO OL RESPONSE:", res)  # <-- добавили, чтобы видеть ответ Bitrix

    if res.get("error"):
        await m.answer(f"❌ Bitrix error: {res.get('error_description') or res.get('error')}")
    else:
        await m.answer("✅ Сообщение отправлено в Bitrix24 (Открытая линия).")



async def main():
    try:
        # На всякий случай: снимаем webhook и чистим неподтверждённые апдейты
        await bot.delete_webhook(drop_pending_updates=True)

        # Стартуем polling (только один инстанс!)
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
