"""
cogs/hangman.py — interactive button-driven hangman minigame
Guess letters using discord UI buttons to solve the hidden word before the gallows are completed.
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
)

COG_META = {
    "category": "minigames",
    "label": "Minigames",
    "desc": "Interactive multiplayer and solo mini-games.",
}

STAGES = [
    """```
  +---+
  |   |
      |
      |
      |
      |
=========```""",
    """```
  +---+
  |   |
  O   |
      |
      |
      |
=========```""",
    """```
  +---+
  |   |
  O   |
  |   |
      |
      |
=========```""",
    """```
  +---+
  |   |
  O   |
 /|   |
      |
      |
=========```""",
    """```
  +---+
  |   |
  O   |
 /|\\  |
      |
      |
=========```""",
    """```
  +---+
  |   |
  O   |
 /|\\  |
 /    |
      |
=========```""",
    """```
  +---+
  |   |
  O   |
 /|\\  |
 / \\  |
      |
=========```""",
]

WORDS = {
    "anime": [
        "naruto", "bleach", "onepiece", "gintama", "jujutsu", "chainsaw",
        "evangelion", "haikyuu", "inuyasha", "berserk", "toradora", "clannad"
    ],
    "gaming": [
        "zelda", "pokemon", "metroid", "skyrim", "portal", "fallout",
        "valorant", "fortnite", "roblox", "overwatch", "minecraft", "terraria"
    ],
    "general": [
        "galaxy", "whisper", "crystal", "shadow", "lantern", "velvet",
        "harmony", "phantom", "sapphire", "eclipse", "horizon", "thunder"
    ]
}


class LetterButton(discord.ui.Button):
    def __init__(self, letter: str, row: int = 0):
        super().__init__(
            label=letter,
            style=discord.ButtonStyle.secondary,
            custom_id=f"hangman_{letter}"
        )
        self.letter = letter

    async def callback(self, interaction: discord.Interaction):
        view: HangmanView = self.view
        if interaction.user.id != view.author_id and not view.allow_anyone:
            return await interaction.response.send_message("-# this game was started by someone else", ephemeral=True)

        await view.process_guess(interaction, self.letter)


class HangmanView(OwnedLayoutView):
    def __init__(self, author_id: int, word: str, category: str, allow_anyone: bool = True, guild_id: int | None = None):
        super().__init__(author_id=author_id, allowed_user_ids=None if allow_anyone else {author_id}, timeout=180)
        if allow_anyone:
            self.allowed_user_ids = None
        self.author_id = author_id
        self.word = word.upper()
        self.category = category
        self.allow_anyone = allow_anyone
        self.guild_id = guild_id
        self.guessed: set[str] = set()
        self.wrong_guesses = 0
        self.max_wrong = len(STAGES) - 1
        self.page = 0
        self._lock = asyncio.Lock()
        self.timed_out = False
        self._build_buttons()

    def _build_buttons(self):
        self.clear_items()
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        chunk = alphabet[:13] if self.page == 0 else alphabet[13:]

        game_ended = self.is_won() or self.is_lost() or self.timed_out

        letter_buttons: list[LetterButton] = []
        for letter in chunk:
            btn = LetterButton(letter, row=0)
            if letter in self.guessed or game_ended:
                btn.disabled = True
                if letter in self.guessed and letter in self.word:
                    btn.style = discord.ButtonStyle.success
                else:
                    btn.style = discord.ButtonStyle.secondary
            letter_buttons.append(btn)

        row0 = ui.ActionRow(*letter_buttons[:5])
        row1 = ui.ActionRow(*letter_buttons[5:10])
        row2 = ui.ActionRow(*letter_buttons[10:])

        prev_btn = discord.ui.Button(
            label="a - m",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page == 0 or game_ended)
        )
        prev_btn.callback = self._go_page_0

        next_btn = discord.ui.Button(
            label="n - z",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page == 1 or game_ended)
        )
        next_btn.callback = self._go_page_1

        nav_row = ui.ActionRow(prev_btn, next_btn)

        if self.is_won():
            status_line = "-# you solved the word"
        elif self.is_lost():
            status_line = f"-# out of attempts · the word was `{self.word}`"
        elif self.timed_out:
            status_line = f"-# game timed out · the word was `{self.word}`"
        else:
            status_line = f"-# attempts left: `{self.max_wrong - self.wrong_guesses}`"

        stage_art = STAGES[min(self.wrong_guesses, self.max_wrong)]
        body = f"{stage_art}\n\n**`{self.display_word()}`**\n\n{status_line}"

        self.add_item(
            panel(
                self.guild_id,
                title_row(f"**hangman — {self.category}**"),
                sep(),
                ui.TextDisplay(body),
                sep(),
                row0,
                row1,
                row2,
                nav_row,
            )
        )

    async def on_timeout(self) -> None:
        self.timed_out = True
        self._build_buttons()
        await super().on_timeout()

    async def _go_page_0(self, interaction: discord.Interaction):
        self.page = 0
        self._build_buttons()
        await refresh(interaction, self)

    async def _go_page_1(self, interaction: discord.Interaction):
        self.page = 1
        self._build_buttons()
        await refresh(interaction, self)

    def display_word(self) -> str:
        return " ".join(c if c in self.guessed else "\\_" for c in self.word)

    def is_won(self) -> bool:
        return all(c in self.guessed for c in self.word)

    def is_lost(self) -> bool:
        return self.wrong_guesses >= self.max_wrong

    async def process_guess(self, interaction: discord.Interaction, letter: str):
        async with self._lock:
            if letter in self.guessed or self.is_won() or self.is_lost() or self.timed_out:
                return await interaction.response.defer()

            self.guessed.add(letter)
            if letter not in self.word:
                self.wrong_guesses = min(self.max_wrong, self.wrong_guesses + 1)

            if self.is_won() or self.is_lost():
                self.stop()

            self._build_buttons()
            await refresh(interaction, self)


class Hangman(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="hangman", aliases=["hm"])
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage="`.hangman [category]`  ·  `.hm [category]`",
        desc="interactive button-driven hangman word game",
        section="Minigames",
        perm_tier="public",
        examples=[".hangman", ".hm", ".hm anime"],
        params=[
            {
                "name": "category",
                "type": "str",
                "required": False,
                "desc": "Word category: anime, gaming, or general. Defaults to random.",
            }
        ],
        note="use button controls to guess letters before 6 misses",
    )
    async def hangman(self, ctx: commands.Context, category: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers")

        cat = (category or "").lower().strip()
        if cat not in WORDS:
            cat = random.choice(list(WORDS.keys()))

        word = random.choice(WORDS[cat])
        view = HangmanView(ctx.author.id, word, cat, guild_id=ctx.guild.id)
        await send_panel(ctx, view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Hangman(bot))
