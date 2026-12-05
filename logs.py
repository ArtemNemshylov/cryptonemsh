"""Console + rotating file log in DATA_DIR/logs/<name>.log (5 files of 5 MB)."""
import logging, os, sys, time
from logging.handlers import RotatingFileHandler

import bot


def get(name):
    log = logging.getLogger(name)
    if not log.handlers:
        folder = os.path.join(bot.DATA, "logs")
        os.makedirs(folder, exist_ok=True)
        fmt = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        fmt.converter = time.gmtime
        for handler in (logging.StreamHandler(sys.stdout),
                        RotatingFileHandler(os.path.join(folder, name + ".log"), maxBytes=5_000_000, backupCount=5)):
            handler.setFormatter(fmt)
            log.addHandler(handler)
        log.setLevel(logging.INFO)
    return log
