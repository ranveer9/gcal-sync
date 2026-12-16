import logging

def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # every request logged by httpx at INFO, because poller running is too noisy
    logging.getLogger("httpx").setLevel(logging.WARNING)