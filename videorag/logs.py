import logging
import os


def setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("VIDEORAG_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(processName)s %(name)s: %(message)s",
    )
    for noisy in ("httpx", "httpcore", "libav"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
