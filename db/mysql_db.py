import os

from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from base_logger import logger
from api_config import DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME


SQLALCHEMY_DATABASE_URL = f"mysql+pymysql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset=utf8mb4"


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    """Read an integer setting without making startup fragile."""
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid %s value, using default %d", name, default)
        return default
    return value if value >= minimum else default


engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=_int_env("DB_POOL_RECYCLE", 900),
    pool_size=_int_env("DB_POOL_SIZE", 5),
    max_overflow=_int_env("DB_MAX_OVERFLOW", 10, minimum=0),
    pool_timeout=_int_env("DB_POOL_TIMEOUT", 30),
    pool_use_lifo=True,
    connect_args={"connect_timeout": _int_env("DB_CONNECT_TIMEOUT", 10)},
)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
Base = declarative_base()
logger.info(f"MySQL connection established to {DB_HOST}/{DB_NAME}")
