import logging
import os


logger = logging
if os.getenv("DEBUG") == "1":
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(levelname)s %(asctime)s -> %(message)s',

        datefmt='%Y-%m-%dT%H:%M:%S')
else:
    logging.basicConfig(
        level=logging.INFO,
        format='%(levelname)s %(asctime)s -> %(message)s',
        datefmt='%Y-%m-%dT%H:%M:%S')

# HTTP clients can log signed redirect URLs, including temporary repository
# download tokens. Keep request URLs out of application logs by default.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
