import logging
import os
from logging.handlers import ConcurrentRotatingFileHandler

os.makedirs('logs', exist_ok=True)

logger = logging.getLogger('alerta_inundacion_backend')
logger.setLevel(logging.DEBUG)

formatter = logging.Formatter(
    fmt='%(asctime)s.%(msecs)03d | %(levelname)-8s | PID:%(process)d | %(module)s:%(funcName)s:%(lineno)d | %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(formatter)

try:
    from concurrent_log_handler import ConcurrentRotatingFileHandler
    file_handler = ConcurrentRotatingFileHandler(
        filename='logs/backend_core.log',
        maxBytes=52428800,
        backupCount=20,
        encoding='utf-8'
    )
except ImportError:
    from logging.handlers import RotatingFileHandler
    file_handler = RotatingFileHandler(
        filename='logs/backend_core.log',
        maxBytes=52428800,
        backupCount=20,
        encoding='utf-8'
    )

file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(formatter)

logger.addHandler(console_handler)
logger.addHandler(file_handler)

logger.propagate = False

__all__ = ['logger']