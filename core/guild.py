import discord

from discord.ext import commands

from core import user
from core.logger import logger

def check_send_permission(member: discord.member, channel: discord.abc.GuildChannel):
    perms = channel.permissions_for(member)
    if perms.view_channel and not member.bot:
        #print(f"{member.display_name} ({member.id})")
        return True
    else:
        return False

def get_channel_members(bot: commands.Bot, guild_id: int, channel_id: int):
    #print(f"Список участников канала {channel.name}:")
    guild = bot.get_guild(guild_id)
    channel = bot.get_channel(channel_id)
    if guild is None:
        logger.critical("Сервер не найден")
        return []
    if channel is None:
        logger.critical("Канал не найден")
        return []
    elif isinstance(channel, discord.TextChannel):
        return [member for member in channel.members if check_send_permission(member, channel)]
    elif isinstance(channel, discord.VoiceChannel):
        return channel.members #доделать
    
def get_users(members: list[discord.Member | discord.User]):
    users = {}
    for member in members:
        users[member.id] = user.User(member.id, member.display_name, 0)
    return users


    
