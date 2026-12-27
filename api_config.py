import os
import dotenv
import socket
from base_logger import logger


dotenv.load_dotenv()
ACCEPTED_LANGUAGES = ["chs", "cht", "de", "en", "es", "fr", "id", "jp", "kr", "pt", "ru", "th", "vi",
                      "zh-cn", "zh-tw", "de-de", "en-us", "es-es", "fr-fr", "id-id", "ja-jp", "ko-kr", "pt-pt", "ru-ru",
                      "th-th", "vi-vn"]
CORE_LANGUAGES = ["chs", "cht", "de", "en", "es", "fr", "id", "jp", "kr", "pt", "ru", "th", "vi"]
LANGUAGE_PAIRS = {
    "chs": "zh-cn",
    "cht": "zh-tw",
    "de": "de-de",
    "en": "en-us",
    "es": "es-es",
    "fr": "fr-fr",
    "id": "id-id",
    "jp": "ja-jp",
    "kr": "ko-kr",
    "pt": "pt-pt",
    "ru": "ru-ru",
    "th": "th-th",
    "vi": "vi-vn",
    "zh-cn": "chs",
    "zh-tw": "cht",
    "de-de": "de",
    "en-us": "en",
    "es-es": "es",
    "fr-fr": "fr",
    "id-id": "id",
    "ja-jp": "jp",
    "ko-kr": "kr",
    "pt-pt": "pt",
    "ru-ru": "ru",
    "th-th": "th",
    "vi-vn": "vi",
    "all": "all",
    "md5": "md5"
}
# App Settings
TOKEN = os.getenv("TOKEN", "")
DOCS_URL = os.getenv("DOCS_URL", "/api/v1/docs")
API_VERSION = os.getenv("API_VERSION", "v1")

# A wildcard origin cannot be combined safely with credentialed CORS. Keep the
# existing wildcard default for compatibility and disable credentials for it.
CORS_ALLOW_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOW_ORIGINS", "*").split(",")
    if origin.strip()
]

# MySQL Settings
DB_HOST = os.getenv('DB_HOST', None)
if DB_HOST is None:
    try:
        DB_HOST = socket.gethostbyname('host.docker.internal')
    except socket.gaierror:
        DB_HOST = '127.0.0.1'
        logger.warning("host.docker.internal is unavailable, using localhost for DB_HOST")
logger.info(f"Using Docker gateway: {DB_HOST} as the MySQL host")
DB_PORT = 3306
DB_USER = os.getenv('DB_USER', '')
DB_PASSWORD = os.getenv('DB_PASSWORD', '')
DB_NAME = os.getenv('DB_NAME', '')

game_name_id_map = {
    "genshin": 1,
    "starrail": 2,
    "zzz": 3,
    "ugc": 4,
}
VIRTUAL_GAMES = frozenset({"genshinfull"})
READABLE_GAMES = frozenset(game_name_id_map) | VIRTUAL_GAMES
REFRESHABLE_GAMES = frozenset({"genshin", "starrail", "zzz"})
GENSHIN_DATA_PACKAGES = ("genshin", "ugc")
GENSHIN_ALL_PACKAGES = ("genshin", "ugc", "genshinfull")
LEGACY_VIRTUAL_GAME_IDS = {"genshinfull": 5}
SENTRY_FULL_URL = os.getenv("SENTRY_FULL_URL", None)
