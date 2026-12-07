"""Create the three local accounts and deterministic observations once."""
import json

from src.config import settings
from src.database import pool
from src.domain.contract import NEXT_STOP_SAMPLE_FILE, SAMPLE_FILE
from src.domain.fixture import next_stop_rows, sample_rows
from src.enums import Role
from src.models import datasets, users
from src.schemas.datasets import DatasetInput
from src.security import password_digest
from src.services.datasets import prepare


def seed():
    if len(settings.demo_password) < 12:
        raise RuntimeError("Set DEMO_PASSWORD before seeding.")
    rows, checksum = prepare(DatasetInput(name=SAMPLE_FILE, rows=sample_rows()))
    next_rows, next_checksum = prepare(DatasetInput(name=NEXT_STOP_SAMPLE_FILE, rows=next_stop_rows()))
    with pool.connection() as conn:
        for role in Role:
            if users.by_username(conn, role.value) is None:
                users.insert(conn, role.value, role.value, password_digest(settings.demo_password))
        datasets.insert(conn, SAMPLE_FILE, checksum, rows, None)
        datasets.insert(conn, NEXT_STOP_SAMPLE_FILE, next_checksum, next_rows, None)
        return conn.execute(
            "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM datasets) AS datasets"
        ).fetchone()


if __name__ == "__main__":
    pool.open(wait=True)
    try:
        print(json.dumps(seed()))
    finally:
        pool.close()
