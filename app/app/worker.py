"""Queue worker. Uses SimpleWorker so the models stay loaded between recordings."""
import logging
import time

from redis import Redis
from rq import SimpleWorker
from sqlalchemy.exc import OperationalError

from . import taxonomy
from .config import settings
from .db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main() -> None:
    for _ in range(30):
        try:
            init_db()
            break
        except OperationalError:
            time.sleep(2)
    taxonomy.seed_from_yaml()
    taxonomy.upgrade_descriptions()
    conn = Redis.from_url(settings.redis_url)
    SimpleWorker(["audio"], connection=conn).work(with_scheduler=False)


if __name__ == "__main__":
    main()
