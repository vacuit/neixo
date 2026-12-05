"""
cogs/battleroyale.py — server battle royale text simulation minigame
Multiplayer lobby where players join, and random funny survival/elimination rounds simulate until one victor stands.
"""

import asyncio
import random
import discord
from discord.ext import commands

from discord import ui
from utils import help_meta
from v2ui import (
    OwnedLayoutView,
    action_button,
    panel,
    refresh,
    send_panel,
    sep,
    title_row,
    truncate_text,
)

COG_META = {
    "category": "minigames",
    "label": "Minigames",
    "desc": "Interactive multiplayer mini-games.",
}

SOLO_EVENTS = [
    "{p} searches for supplies and finds clean water",
    "{p} climbs a tall tree to scout the area",
    "{p} questions their sanity while listening to strange noises",
    "{p} constructs a makeshift shelter out of leaves",
    "{p} trips over a rock but escapes unharmed",
    "{p} finds an abandoned chest containing energy drinks",
    "{p} hides in a bush until the coast is clear",
    "{p} spots someone in the distance and retreats quietly",
]

COLLAB_EVENTS = [
    "{p1} and {p2} agree to share resources for the day",
    "{p1} and {p2} hunt for supplies together",
    "{p1} tries to sneak up on {p2}, but {p2} laughs it off",
    "{p1} tells {p2} a ghost story by the campfire",
]

DEATH_EVENTS = [
    "{p1} pushes {p2} off a cliff during a supply dispute",
    "{p} ate mysterious glowing mushrooms and succumbed to the poison",
    "{p} fell into a concealed pit trap while fleeing",
    "{p1} bested {p2} in a duel with a rusty spatula",
    "{p} was startled by a squirrel and stepped on a landmine",
    "{p} froze to death after losing their jacket in the river",
    "{p1} sniped {p2} from the watchtower",
    "{p} forgot how to swim while crossing the rapids",
    "{p1} challenged {p2} to a staring contest, which turned violent",
    "{p} accidentally detonated their own explosive",
]


class BattleRoyaleLobby(ui.LayoutView):
    def __init__(self, host: discord.Member, guild_id: int | None = None):
        super().__init__(timeout=120)
        self.host = host
        self.guild_id = guild_id or (host.guild.id if getattr(host, "guild", None) else None)
        self.players: list[discord.Member] = [host]
        self.started = False
        self.cancelled = False
        self.message: discord.Message | None = None
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.join_btn = discord.ui.Button(label="join", style=discord.ButtonStyle.secondary)
        self.leave_btn = discord.ui.Button(label="leave", style=discord.ButtonStyle.secondary)
        self.start_btn = discord.ui.Button(label="start", style=discord.ButtonStyle.success)
        self.cancel_btn = discord.ui.Button(label="cancel", style=discord.ButtonStyle.danger)

        self.join_btn.callback = self._on_join
        self.leave_btn.callback = self._on_leave
        self.start_btn.callback = self._on_start
        self.cancel_btn.callback = self._on_cancel

    def rebuild(self) -> None:
        self.clear_items()
        player_list = "\n".join(f"-# • **{p.display_name}**" for p in self.players)
        desc = truncate_text(
            f"-# host: **{self.host.display_name}**\n"
            f"-# players joined ({len(self.players)}):\n{player_list}\n\n"
            f"-# need at least 2 players to start",
            3800,
        )
        self.add_item(
            panel(
                self.guild_id,
                title_row("**battle royale — lobby**"),
                sep(),
                ui.TextDisplay(desc),
                sep(),
                ui.ActionRow(self.join_btn, self.leave_btn, self.start_btn, self.cancel_btn),
            )
        )

    async def _on_join(self, interaction: discord.Interaction):
        if self.started:
            return await interaction.response.send_message("-# game already in progress", ephemeral=True)
        if interaction.user in self.players:
            return await interaction.response.send_message("-# already in lobby", ephemeral=True)

        self.players.append(interaction.user)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_leave(self, interaction: discord.Interaction):
        if self.started:
            return await interaction.response.send_message("-# game already in progress", ephemeral=True)
        if interaction.user == self.host:
            return await interaction.response.send_message("-# host cannot leave; click cancel instead", ephemeral=True)
        if interaction.user not in self.players:
            return await interaction.response.send_message("-# not in lobby", ephemeral=True)

        self.players.remove(interaction.user)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_start(self, interaction: discord.Interaction):
        if interaction.user != self.host:
            return await interaction.response.send_message("-# only the host can start", ephemeral=True)
        if len(self.players) < 2:
            return await interaction.response.send_message("-# need at least 2 players to start", ephemeral=True)

        self.started = True
        self.stop()
        await interaction.response.defer()

    async def _on_cancel(self, interaction: discord.Interaction):
        if interaction.user != self.host:
            return await interaction.response.send_message("-# only the host can cancel", ephemeral=True)

        self.cancelled = True
        self.stop()
        view = ui.LayoutView(timeout=None)
        view.add_item(panel(self.guild_id, ui.TextDisplay("-# battle royale cancelled")))
        await interaction.response.edit_message(view=view)

    async def on_timeout(self) -> None:
        self.join_btn.disabled = True
        self.leave_btn.disabled = True
        self.start_btn.disabled = True
        self.cancel_btn.disabled = True
        self.rebuild()
        msg = getattr(self, "message", None)
        if msg is not None:
            try:
                await msg.edit(view=self)
            except Exception:
                pass


class BattleRoyale(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._active: set[int] = set()
        self._tasks: dict[int, asyncio.Task] = {}

    async def cog_unload(self):
        for task in list(self._tasks.values()):
            if task and not task.done():
                task.cancel()
        self._tasks.clear()
        self._active.clear()

    @commands.command(name="battleroyale", aliases=["br"])
    @commands.cooldown(1, 15, commands.BucketType.channel)
    @help_meta(
        usage="`.battleroyale`  ·  `.br`",
        desc="start a text-simulated battle royale minigame",
        section="Minigames",
        perm_tier="public",
        examples=[".battleroyale", ".br"],
        params=[],
        note="multiplayer lobby; requires at least 2 players to start",
    )
    async def battleroyale(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers")

        if ctx.channel.id in self._active:
            return await ctx.send("-# a game is already running in this channel.")

        self._active.add(ctx.channel.id)
        self._tasks[ctx.channel.id] = asyncio.current_task()

        try:
            lobby = BattleRoyaleLobby(ctx.author, guild_id=ctx.guild.id)
            msg = await send_panel(ctx, lobby)

            timed_out = await lobby.wait()
            if timed_out or not lobby.started:
                if not lobby.cancelled:
                    lobby.join_btn.disabled = True
                    lobby.leave_btn.disabled = True
                    lobby.start_btn.disabled = True
                    lobby.cancel_btn.disabled = True
                    lobby.rebuild()
                    try:
                        await msg.edit(view=lobby)
                    except Exception:
                        pass
                return

            # Start game simulation
            alive = list(lobby.players)
            round_num = 1

            while len(alive) > 1:
                events = []
                shuffled = list(alive)
                random.shuffle(shuffled)
                deaths_this_round = 0
                # Ensure at least 1 death per round if >2 players
                max_deaths = max(1, len(alive) // 3)

                i = 0
                while i < len(shuffled):
                    p = shuffled[i]
                    if p not in alive:
                        i += 1
                        continue

                    roll = random.random()
                    if roll < 0.35 and deaths_this_round < max_deaths and len(alive) > 1:
                        # Death event
                        if i + 1 < len(shuffled):
                            d_tmpl = random.choice(DEATH_EVENTS)
                        else:
                            d_tmpl = random.choice([t for t in DEATH_EVENTS if "{p}" in t])
                        if "{p1}" in d_tmpl and i + 1 < len(shuffled):
                            other = shuffled[i + 1]
                            alive.remove(other)
                            deaths_this_round += 1
                            events.append(d_tmpl.format(p1=f"**{p.display_name}**", p2=f"**{other.display_name}**"))
                            i += 2
                            continue
                        else:
                            alive.remove(p)
                            deaths_this_round += 1
                            events.append(d_tmpl.format(p=f"**{p.display_name}**"))
                            i += 1
                            continue
                    elif roll < 0.65 and i + 1 < len(shuffled):
                        other = shuffled[i + 1]
                        c_tmpl = random.choice(COLLAB_EVENTS)
                        events.append(c_tmpl.format(p1=f"**{p.display_name}**", p2=f"**{other.display_name}**"))
                        i += 2
                        continue
                    else:
                        s_tmpl = random.choice(SOLO_EVENTS)
                        events.append(s_tmpl.format(p=f"**{p.display_name}**"))
                        i += 1

                events_text = truncate_text("\n".join(f"-# {ev}" for ev in events[:8]), 3800)
                footer_text = f"-# {len(alive)} survivors remaining"
                round_view = ui.LayoutView(timeout=None)
                round_view.add_item(
                    panel(
                        ctx.guild.id if ctx.guild else None,
                        title_row(f"**battle royale — round {round_num}**"),
                        sep(),
                        ui.TextDisplay(events_text),
                        sep(),
                        ui.TextDisplay(footer_text),
                    )
                )

                try:
                    await msg.edit(view=round_view)
                except discord.HTTPException:
                    msg = await send_panel(ctx, round_view)
                round_num += 1
                if len(alive) > 1:
                    await asyncio.sleep(4)

            # Winner
            winner = alive[0] if alive else lobby.host
            win_view = ui.LayoutView(timeout=None)
            win_view.add_item(
                panel(
                    ctx.guild.id if ctx.guild else None,
                    title_row("**battle royale — champion**"),
                    sep(),
                    ui.TextDisplay(f"**{winner.display_name}** is the lone survivor"),
                )
            )
            try:
                await msg.edit(view=win_view)
                win_msg = msg
            except discord.HTTPException:
                win_msg = await send_panel(ctx, win_view)
            try:
                await win_msg.add_reaction("<:pinklotus:1263556545686405170>")
            except Exception:
                pass
        finally:
            self._active.discard(ctx.channel.id)
            self._tasks.pop(ctx.channel.id, None)


async def setup(bot: commands.Bot):
    await bot.add_cog(BattleRoyale(bot))
