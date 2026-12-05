"""
cogs/acromania.py — acronym expansion & voting minigame
Players submit creative phrases for a randomly generated acronym, then the channel votes on the funniest expansion.
"""

import asyncio
import random
import re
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

COMMON_LETTERS = "ABCDEFGHIJKLMNOPRSTW"
MAX_SUBMISSIONS = 20


def generate_acronym(length: int = 3) -> str:
    return "".join(random.choice(COMMON_LETTERS) for _ in range(length))


def validate_phrase(acronym: str, phrase: str) -> tuple[bool, str]:
    words = re.findall(r"\b[A-Za-z]+\b", phrase.strip())
    if len(words) != len(acronym):
        return False, f"phrase must have exactly {len(acronym)} words"

    for i, (char, word) in enumerate(zip(acronym, words)):
        if word[0].upper() != char.upper():
            return False, f"word {i + 1} ('{word}') must start with '{char}'"

    return True, " ".join(words).title()


class AcroModal(discord.ui.Modal):
    def __init__(self, acronym: str, callback_fn):
        super().__init__(title=f"acronym: {' · '.join(acronym)}")
        self.acronym = acronym
        self.callback_fn = callback_fn

        self.phrase_input = discord.ui.TextInput(
            label=f"enter {len(acronym)} words starting with {acronym}",
            placeholder=f"e.g. {' '.join(acronym)}...",
            min_length=len(acronym) * 2,
            max_length=100,
            required=True
        )
        self.add_item(self.phrase_input)

    async def on_submit(self, interaction: discord.Interaction):
        valid, result = validate_phrase(self.acronym, self.phrase_input.value)
        if not valid:
            return await interaction.response.send_message(f"-# {result}", ephemeral=True)

        await self.callback_fn(interaction, result)


class AcroSubmitView(ui.LayoutView):
    def __init__(self, acronym: str, guild_id: int | None = None):
        super().__init__(timeout=45)
        self.acronym = acronym
        self.guild_id = guild_id
        self.submissions: dict[int, tuple[str, discord.User]] = {}
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.submit_button = discord.ui.Button(label="submit phrase", style=discord.ButtonStyle.secondary)
        self.submit_button.callback = self.submit_btn

    def rebuild(self) -> None:
        self.clear_items()
        desc = (
            f"-# click below to secretly submit an expansion for **{self.acronym}**\n"
            f"-# submission window closes in 45 seconds"
        )
        self.add_item(
            panel(
                self.guild_id,
                title_row(f"**acromania — {' · '.join(self.acronym)}**"),
                sep(),
                ui.TextDisplay(desc),
                sep(),
                ui.ActionRow(self.submit_button),
            )
        )

    async def submit_btn(self, interaction: discord.Interaction):
        if self.is_finished():
            return await interaction.response.send_message("-# submission window closed", ephemeral=True)
        if interaction.user.id not in self.submissions and len(self.submissions) >= MAX_SUBMISSIONS:
            return await interaction.response.send_message(f"-# max {MAX_SUBMISSIONS} submissions reached", ephemeral=True)

        async def on_valid_phrase(inter: discord.Interaction, phrase: str):
            if self.is_finished():
                return await inter.response.send_message("-# submission window closed", ephemeral=True)
            if inter.user.id not in self.submissions and len(self.submissions) >= MAX_SUBMISSIONS:
                return await inter.response.send_message(f"-# max {MAX_SUBMISSIONS} submissions reached", ephemeral=True)
            self.submissions[inter.user.id] = (phrase, inter.user)
            await inter.response.send_message(f"-# submitted: `{phrase}`", ephemeral=True)

        modal = AcroModal(self.acronym, on_valid_phrase)
        await interaction.response.send_modal(modal)


class AcroVoteView(ui.LayoutView):
    def __init__(self, acronym: str, numbered_entries: list[tuple[int, str, discord.User]], guild_id: int | None = None):
        super().__init__(timeout=30)
        self.acronym = acronym
        self.numbered_entries = numbered_entries[:25]
        self.guild_id = guild_id
        self.votes: dict[int, int] = {}
        self.vote_buttons: list[discord.ui.Button] = []
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.vote_buttons = []
        for num, _, author in self.numbered_entries:
            btn = discord.ui.Button(label=str(num), style=discord.ButtonStyle.secondary)
            btn.callback = self._make_vote_cb(num, author.id)
            self.vote_buttons.append(btn)

    def _make_vote_cb(self, option_num: int, author_id: int):
        async def cb(interaction: discord.Interaction):
            if interaction.user.id == author_id:
                return await interaction.response.send_message("-# you cannot vote for your own phrase", ephemeral=True)
            self.votes[interaction.user.id] = option_num
            await interaction.response.send_message(f"-# voted for option {option_num}", ephemeral=True)
        return cb

    def rebuild(self) -> None:
        self.clear_items()
        lines = "\n".join(f"-# **{num}.** {phrase}" for num, phrase, _ in self.numbered_entries)
        desc = truncate_text(
            f"{lines}\n\n"
            f"-# click a number below to vote for your favorite expansion\n"
            f"-# voting window closes in 30 seconds",
            3800,
        )
        rows: list[ui.Item] = []
        for i in range(0, len(self.vote_buttons), 5):
            rows.append(ui.ActionRow(*self.vote_buttons[i:i+5]))

        self.add_item(
            panel(
                self.guild_id,
                title_row(f"**acromania — vote on {' · '.join(self.acronym)}**"),
                sep(),
                ui.TextDisplay(desc),
                sep(),
                *rows,
            )
        )


class Acromania(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._active: set[int] = set()
        self._tasks: dict[int, asyncio.Task] = {}
        self.scores: dict[int, int] = {}

    async def cog_unload(self):
        for task in list(self._tasks.values()):
            if task and not task.done():
                task.cancel()
        self._tasks.clear()
        self._active.clear()

    @commands.command(name="acromania", aliases=["acro"])
    @commands.cooldown(1, 15, commands.BucketType.channel)
    @help_meta(
        usage=".acromania [length]",
        desc="Play the acronym expansion and voting game.",
        section="Minigames",
        perm_tier="public",
        examples=[".acromania", ".acromania 4"],
        params=[
            {
                "name": "length",
                "type": "int",
                "required": False,
                "desc": "Length of the acronym (3 or 4 letters). Defaults to 3.",
            }
        ],
        note="Multiplayer minigame; secret modal submissions followed by anonymous voting.",
    )
    async def acromania(self, ctx: commands.Context, length: int = 3):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers")

        if ctx.channel.id in self._active:
            return await ctx.send("-# a game is already running in this channel.")

        self._active.add(ctx.channel.id)
        self._tasks[ctx.channel.id] = asyncio.current_task()

        try:
            acro_len = max(3, min(length, 4))
            acronym = generate_acronym(acro_len)

            # ── Phase 1: Submission Window ──
            submit_view = AcroSubmitView(acronym, guild_id=ctx.guild.id)
            msg = await send_panel(ctx, submit_view)
            await submit_view.wait()

            submit_view.submit_button.disabled = True
            submit_view.rebuild()
            try:
                await msg.edit(view=submit_view)
            except Exception:
                pass

            if len(submit_view.submissions) < 2:
                return await ctx.send("-# not enough submissions to vote (need at least 2).")

            # ── Phase 2: Voting Window ──
            submissions_list = list(submit_view.submissions.values())
            random.shuffle(submissions_list)
            numbered_entries = [(i + 1, phrase, author) for i, (phrase, author) in enumerate(submissions_list)]

            vote_view = AcroVoteView(acronym, numbered_entries, guild_id=ctx.guild.id)
            vote_msg = await send_panel(ctx, vote_view)
            await vote_view.wait()

            for b in vote_view.vote_buttons:
                b.disabled = True
            vote_view.rebuild()
            try:
                await vote_msg.edit(view=vote_view)
            except Exception:
                pass

            # ── Phase 3: Tally and Results ──
            tally: dict[int, int] = {num: 0 for num, _, _ in numbered_entries}
            for _, chosen_num in vote_view.votes.items():
                if chosen_num in tally:
                    tally[chosen_num] += 1

            max_votes = max(tally.values()) if tally else 0
            best_score = max_votes
            winners = [entry for entry in numbered_entries if tally[entry[0]] == max_votes]

            # Award 1 point to all players tied for max_votes (if max_votes > 0)
            points: dict[int, int] = {}
            if max_votes > 0:
                for _, _, author in winners:
                    points[author.id] = points.get(author.id, 0) + 1
                    self.scores[author.id] = self.scores.get(author.id, 0) + 1

            results_lines = []
            for num, phrase, author in numbered_entries:
                votes_count = tally.get(num, 0)
                suffix = " vote" if votes_count == 1 else " votes"
                results_lines.append(f"-# **{phrase}** — **{author.display_name}** (`{votes_count}{suffix}`)")

            if best_score == 0:
                headline = "-# no votes recorded · it's a draw"
            elif len(winners) == 1:
                win_num, win_phrase, win_author = winners[0]
                headline = f"**{win_author.display_name}** won with `{win_phrase}` ({best_score} votes)"
            else:
                tied_names = ", ".join(f"**{w[2].display_name}**" for w in winners)
                headline = f"tie between {tied_names} ({best_score} votes each)"

            res_view = ui.LayoutView(timeout=None)
            res_view.add_item(
                panel(
                    ctx.guild.id,
                    title_row(f"**acromania — results ({' · '.join(acronym)})**"),
                    sep(),
                    ui.TextDisplay(truncate_text(f"{headline}\n\n" + "\n".join(results_lines), 3800)),
                )
            )
            fin = await send_panel(ctx, res_view)
            try:
                await fin.add_reaction("<:pinklotus:1263556545686405170>")
            except Exception:
                pass
        finally:
            self._active.discard(ctx.channel.id)
            self._tasks.pop(ctx.channel.id, None)


async def setup(bot: commands.Bot):
    await bot.add_cog(Acromania(bot))
