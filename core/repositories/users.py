from core.database import fetch_one, fetch_all, execute
from core.user import User

async def get_user(user_id: int) -> User:
    row = await fetch_one(
        "SELECT id, username, wins FROM users WHERE id = %s", 
        (user_id,)
    )

    return User(*row) if row is not None else None

async def get_all_users() -> dict[int, User]:
    rows = await fetch_all(
        "SELECT id, username, wins FROM users"
    )
    return {row[0]: User(*row) for row in rows}

async def upsert_user(user_id: int, username: str) -> int:
    return await execute(
        """
        INSERT INTO users (id, username, wins)
        VALUES (%s, %s, 0)
        ON CONFLICT (id)
        DO UPDATE SET username = EXCLUDED.username
        """,
        (user_id, username)
    )

async def increment_wins(user_id: int) -> User | None:
    row =  await fetch_one(
        """
        UPDATE users
        SET wins = wins + 1
        WHERE id = %s
        RETURNING id, username, wins
        """,
        (user_id,)
    )
    return User(*row) if row is not None else None

async def get_top_users(limit: int) -> list[User]:
    rows = await fetch_all(
        """
        SELECT id, username, wins
        FROM users
        WHERE wins > 0
        ORDER BY wins DESC, id ASC
        LIMIT %s
        """,
        (limit,)
    )

    return [User(*row) for row in rows]

