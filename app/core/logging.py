import logging


def setup_logging(instance: str) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format=f"%(asctime)s {instance} %(levelname)s %(name)s: %(message)s",
    )
