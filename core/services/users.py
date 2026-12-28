import asyncio
import psycopg

from discord.ext import commands

from core import user
from core import globals
from core.logger import logger
from core.cache.users import save_users, load_users
from core.guild import get_channel_members
from core.repositories import users as users_repository


def sync_users(bot: commands.Bot, guild_id: int, channel_id: int, users: dict[int, user.User]):
    guild = bot.get_guild(guild_id)
    channel = bot.get_channel(channel_id)
    if guild is None:
        logger.critical("Сервер не найден")
        return
    if channel is None:
        logger.critical("Канал не найден")
        return
    for member in get_channel_members(bot, guild_id, channel_id):
        if member.id not in users:
            users[member.id] = user.User(member.id, member.display_name)
    save_users(users, globals.USER_DATA_FILE)


def sync_stats (bot: commands.Bot) -> None:
    globals.users = load_users(filename=globals.USER_DATA_FILE)
    logger.info("Данные users.json загружены")
    sync_users(bot, globals.SERVER_ID, globals.LAMP_CHANNEL_ID, globals.users)
    logger.info("Данные users.json синхронизированы с данными Discord")


async def initialize_users(filename: str = globals.USER_DATA_FILE) -> tuple[dict[int, user.User], bool]:
    try:
        users = await users_repository.get_all_users()

    except psycopg.OperationalError:
        logger.warning(
            "PostgreSQL недоступна. "
            "Загрузка локальной копии пользователей."
        )
        users = await asyncio.to_thread(load_users, filename)
        return users, False

    logger.info("Данные пользователей загружены из PostgreSQL")

    try:
        await asyncio.to_thread(save_users, users, filename)
        logger.info("Локальная копия пользователей обновлена")

    except OSError as error:
        logger.error(f"Не удалось обновить локальную копию: {error}")

    return users, True