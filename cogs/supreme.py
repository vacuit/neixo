import discord
from discord.ext import commands
import logging
from utils import (
    help_meta, is_creator, is_owner_or_creator,
    get_supreme_role_id, set_supreme_role
)

log = logging.getLogger("neixo.supreme")

COG_META = {
    "category": "admin",
    "label": "Admin",
    "desc": "Supreme Role authorization tier management.",
    "admin": True,
}

class Supreme(commands.Cog):
    """Supreme Role authorization tier management."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.group(name="supreme", invoke_without_command=True)
    @commands.guild_only()
    @help_meta(
        usage=".supreme",
        desc="shows the current supreme role configured for this server",
        section="Server Management",
        perm_tier="guild_owner",
        owner=True,
        examples=[".supreme", ".supreme set @role", ".supreme clear"],
        params=[],
        note="server owner or creator only"
    )
    async def supreme_group(self, ctx: commands.Context):
        await self.supreme_show(ctx)

    @supreme_group.command(name="set")
    @commands.guild_only()
    @help_meta(
        usage=".supreme set <@role>",
        desc="configures the supreme operator role for this server",
        section="Server Management",
        perm_tier="creator",
        owner=True,
        examples=[".supreme set @Staff", ".supreme set 123456789"],
        params=[{"name": "role", "type": "discord.Role", "required": True, "desc": "the role to designate as supreme"}],
        note="bot creator only"
    )
    async def supreme_set(self, ctx: commands.Context, role: discord.Role = None):
        if not is_creator(ctx.author.id):
            return await ctx.send("-# no perms")
        if role is None:
            return await ctx.send("-# usage: .supreme set <@role>")
        if role.guild.id != ctx.guild.id or role.is_default() or role.managed:
            return await ctx.send("-# invalid role")

        try:
            await set_supreme_role(ctx.guild.id, role.id)
        except Exception:
            return await ctx.send("-# couldn't save, try again")

        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except discord.HTTPException:
            pass

    @supreme_group.command(name="clear")
    @commands.guild_only()
    @help_meta(
        usage=".supreme clear",
        desc="removes the supreme operator role for this server",
        section="Server Management",
        perm_tier="creator",
        owner=True,
        examples=[".supreme clear"],
        params=[],
        note="bot creator only"
    )
    async def supreme_clear(self, ctx: commands.Context):
        if not is_creator(ctx.author.id):
            return await ctx.send("-# no perms")

        try:
            await set_supreme_role(ctx.guild.id, None)
        except Exception:
            return await ctx.send("-# couldn't save, try again")

        try:
            await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
        except discord.HTTPException:
            pass

    @supreme_group.command(name="show")
    @commands.guild_only()
    @help_meta(
        usage=".supreme show",
        desc="shows the current supreme operator role for this server",
        section="Server Management",
        perm_tier="guild_owner",
        owner=True,
        examples=[".supreme show"],
        params=[],
        note="server owner or creator only"
    )
    async def supreme_show(self, ctx: commands.Context):
        if not is_owner_or_creator(ctx):
            return await ctx.send("-# no perms")

        role_id = get_supreme_role_id(ctx.guild.id)
        if role_id is None:
            return await ctx.send("-# no supreme role set")

        role = ctx.guild.get_role(role_id)
        if role:
            await ctx.send(f"-# supreme role is @{role.name}")
        else:
            await ctx.send(f"-# supreme role is deleted/invalid (id: {role_id})")

async def setup(bot: commands.Bot):
    await bot.add_cog(Supreme(bot))
