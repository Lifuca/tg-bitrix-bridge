# register_connector.py
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv(override=True)   # <= СНАЧАЛА грузим .env!

import asyncio
from bitrix import register_connector, bind_connector_to_line, activate_connector

async def main():
    name = "Telegram Custom Connector"
    icon = ""
    print("1) register:", await register_connector(name=name, icon_url=icon))
    print("2) data.set:", await bind_connector_to_line(name=name, icon_url=icon, enabled=True))
    print("3) activate:", await activate_connector(True))

if __name__ == "__main__":
    asyncio.run(main())
