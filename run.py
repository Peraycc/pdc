"""Запуск: python run.py (или run.bat)."""
import asyncio
import sys

from pur.app import Restart, main

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Restart:
        sys.exit(1)
