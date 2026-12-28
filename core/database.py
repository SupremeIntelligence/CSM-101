import asyncio
import os
import psycopg
from pathlib import Path
from collections.abc import Callable
from typing import TypeVar
from dotenv import load_dotenv


load_dotenv(Path(__file__).resolve().parents[1] / "config.env")

T = TypeVar("T")


async def run_transaction(operation: Callable[[psycopg.Connection], T]) -> T:

    def worker() -> T:
        with psycopg.connect(
            os.environ["DATABASE_URL"],
            connect_timeout=15
        ) as conn:
            return operation(conn)

    return await asyncio.to_thread(worker)


async def fetch_one(query: str, params: tuple = ()) -> tuple | None:
    return await run_transaction(
        lambda conn: conn.execute(query, params).fetchone()
    )


async def fetch_all(query: str, params: tuple = ()) -> list[tuple]:
    return await run_transaction(
        lambda conn: conn.execute(query, params).fetchall()
    )


async def execute(query: str, params: tuple = ()) -> int:
    return await run_transaction(
        lambda conn: conn.execute(query, params).rowcount
    )