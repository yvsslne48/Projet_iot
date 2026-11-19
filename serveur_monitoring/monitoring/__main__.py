"""Lancement : python -m monitoring"""
import logging

import uvicorn

from .config import charger_reglages
from .main import creer_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    # httpx écrit chaque URL appelée : celles de Telegram contiennent le jeton du bot, à garder hors des journaux.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    reglages = charger_reglages()
    uvicorn.run(creer_app(reglages), host=reglages.hote, port=reglages.port, log_level="info",
                proxy_headers=True)


if __name__ == "__main__":
    main()
