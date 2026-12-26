"""
cogs/minigames.py  —  board + card mini-games: ttt, connect four, word bomb, blackjack
Benchmark parity pack · minimalist monochrome theme.
"""

import asyncio
import logging
import random
import time

import discord
from discord.ext import commands

from gameengines import (
    BOMB_MIN_WORD,
    DEALER_STAND,
    bj_build_deck,
    bj_hand_value,
    bomb_word_valid,
    c4_bot_move,
    c4_drop,
    c4_full,
    c4_winner,
    pick_bomb_fragment,
    record_draw,
    record_score,
    ttt_bot_move,
    ttt_winner,
)
from word_index import get_word_index
from discord import ui
from utils import DATA_DIR, get_embed_color, help_meta, load_json, save_json
from v2ui import (
    OwnedLayoutView,
    action_button,
    panel,
    refresh,
    send_panel,
    sep,
    title_row,
)

log = logging.getLogger(__name__)

MINIGAMES_FILE = f"{DATA_DIR}/minigames.json"
WORDS_PATH = "assets/words_en.txt"

EMBED_COLOR = 0x000000
CHECK = "<:pinklotus:1263556545686405170>"
FAIL = "<:redlotus:1263556248310386800>"

TTT_GLYPH = {None: "⬛", "X": "❌", "O": "⭕"}
C4_GLYPH = {None: "⚫", "X": "🔴", "O": "🟡"}

COG_META = {
    "category": "minigames",
    "label": "Mini-Games",
    "desc": "Tic-tac-toe, connect four, word bomb and blackjack.",
}

GAMES_WITH_LB = ("ttt", "c4", "bomb", "bj")


def _sub(text: str) -> str:
    return text


def _status_layout(text: str, guild_id: int | None = None) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(panel(guild_id, ui.TextDisplay(text)))
    return view


# ── views ────────────────────────────────────────────────────────────


class GameChallengeView(OwnedLayoutView):
    def __init__(self, cog, game_type: str, challenger: discord.Member, opponent: discord.Member):
        self.cog = cog
        self.game_type = game_type
        self.challenger = challenger
        self.opponent = opponent
        self.guild_id = getattr(getattr(challenger, "guild", None), "id", None)
        self.finished = False
        self.channel_id: int | None = None
        self.status_text = f"-# {challenger.mention} challenged {opponent.mention} to a **{game_type.upper()}** duel"
        super().__init__(author_id=opponent.id, allowed_user_ids={challenger.id, opponent.id}, timeout=60)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        self.accept_button = action_button("accept", lambda i: self.accept_btn(i, self.accept_button), disabled=self.finished)
        self.decline_button = action_button("decline", lambda i: self.decline_btn(i, self.decline_button), disabled=self.finished)
        self.add_item(
            panel(
                self.guild_id,
                title_row(f"**{self.game_type.upper()} challenge**"),
                sep(),
                ui.TextDisplay(self.status_text),
                sep(),
                ui.ActionRow(self.accept_button, self.decline_button),
            )
        )

    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if interaction.user.id != self.opponent.id:
            return await interaction.response.send_message("-# no 1 challenged u here.", ephemeral=True)
        self.finished = True
        players = {"X": self.challenger, "O": self.opponent}
        if self.game_type == "ttt":
            view = TTTView(self.cog, self.challenger.id, players, bot_duel=False, guild_id=self.guild_id)
        else:
            view = C4View(self.cog, self.challenger.id, players, bot_duel=False, guild_id=self.guild_id)
        view.channel_id = interaction.channel.id
        view.message = interaction.message
        self.cog._views[interaction.channel.id] = view
        await interaction.response.edit_message(view=view)
        self.stop()

    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if interaction.user.id != self.opponent.id and interaction.user.id != self.challenger.id:
            return await interaction.response.send_message("-# aint yo challenge", ephemeral=True)
        self.finished = True
        self.disable_all()
        self.status_text = "-# declined"
        self.rebuild()
        if self.channel_id:
            self.cog._views.pop(self.channel_id, None)
        await interaction.response.edit_message(view=self)
        self.stop()

    async def on_timeout(self):
        self.finished = True
        self.disable_all()
        self.status_text = "-# expired"
        self.rebuild()
        if self.channel_id:
            self.cog._views.pop(self.channel_id, None)
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


class TTTSelfConfirmView(OwnedLayoutView):
    def __init__(self, cog, ctx: commands.Context, prompt_text: str = "-# is this self pleasure? yes or no."):
        self.cog = cog
        self.ctx = ctx
        self.handled = False
        self.channel_id: int | None = ctx.channel.id if ctx.channel else None
        self.prompt_text = prompt_text
        self.guild_id = ctx.guild.id if ctx.guild else None
        super().__init__(author_id=ctx.author.id, timeout=30)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        self.yes_button = action_button("yes", lambda i: self.yes_btn(i, self.yes_button), disabled=self.handled)
        self.no_button = action_button("no", lambda i: self.no_btn(i, self.no_button), disabled=self.handled)
        self.add_item(
            panel(
                self.guild_id,
                title_row("**tic-tac-toe**"),
                sep(),
                ui.TextDisplay(self.prompt_text),
                sep(),
                ui.ActionRow(self.yes_button, self.no_button),
            )
        )

    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if interaction.user.id != self.ctx.author.id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.handled = True
        try:
            await self.ctx.message.add_reaction(CHECK)
        except Exception:
            pass
        players = {"X": self.ctx.author, "O": self.ctx.author}
        view = TTTView(self.cog, self.ctx.author.id, players, bot_duel=False, self_duel=True, guild_id=self.guild_id)
        view.channel_id = self.ctx.channel.id
        view.message = interaction.message
        self.cog._views[self.ctx.channel.id] = view
        await interaction.response.edit_message(view=view)
        self.stop()

    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if interaction.user.id != self.ctx.author.id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.handled = True
        try:
            await self.ctx.message.add_reaction(FAIL)
        except Exception:
            pass
        self.disable_all()
        self.prompt_text = "-# declined"
        self.rebuild()
        if self.channel_id:
            self.cog._views.pop(self.channel_id, None)
        await interaction.response.edit_message(view=self)
        self.stop()

    async def on_timeout(self):
        if not self.handled:
            self.handled = True
            self.disable_all()
            self.prompt_text = "-# expired"
            self.rebuild()
            if self.channel_id:
                self.cog._views.pop(self.channel_id, None)
            if self.message:
                try:
                    await self.message.edit(view=self)
                except Exception:
                    pass


class TTTView(ui.LayoutView):
    def __init__(self, cog, host_id: int, players: dict, *, bot_duel: bool, self_duel: bool = False, guild_id: int | None = None):
        super().__init__(timeout=300)
        self.cog = cog
        self.host_id = host_id
        # players maps mark -> member (None for the bot)
        self.players = players
        self.bot_duel = bot_duel
        self.self_duel = self_duel
        self.claimed = bot_duel or self_duel or len([m for m in players.values() if m]) == 2
        self.cells: list[str | None] = [None] * 9
        self.turn = "X"
        self.finished = False
        self.status_text: str | None = None
        p1 = players.get("X")
        self.guild_id = guild_id or (getattr(p1, "guild", None).id if getattr(p1, "guild", None) else None)
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.buttons: list[discord.ui.Button] = []
        for idx in range(9):
            btn = discord.ui.Button(
                label="\u200b",
                custom_id=f"ttt_{idx}",
                style=discord.ButtonStyle.secondary,
            )
            btn.callback = self._make_click_cb(idx)
            self.buttons.append(btn)

    def _make_click_cb(self, idx: int):
        async def cb(interaction: discord.Interaction):
            await self._click(interaction, idx)
        return cb

    def _content(self) -> str:
        p1 = self.players.get("X")
        p2 = self.players.get("O")
        p1_name = p1.display_name if p1 else "neixo"
        p2_name = p2.display_name if p2 else ("neixo" if self.bot_duel else "waiting...")
        mover = self.players.get(self.turn)
        mover_mention = mover.mention if mover else "neixo"
        glyph = "❌" if self.turn == "X" else "⭕"
        vs_header = f"**{p1_name}** vs **{p2_name} (ts so dumb bro)**" if self.self_duel else f"**{p1_name}** vs **{p2_name}**"
        return f"{vs_header}\n\n{glyph} {mover_mention}, make your move."

    def mark_button(self, idx: int):
        if 0 <= idx < len(self.buttons):
            return self.buttons[idx]
        for child in self.walk_children():
            if isinstance(child, discord.ui.Button) and child.custom_id == f"ttt_{idx}":
                return child
        return None

    def rebuild_labels(self):
        for i, v in enumerate(self.cells):
            b = self.mark_button(i)
            if b:
                b.label = "❌" if v == "X" else ("⭕" if v == "O" else "\u200b")
                b.style = discord.ButtonStyle.danger if v == "X" else (discord.ButtonStyle.primary if v == "O" else discord.ButtonStyle.secondary)
                b.disabled = v is not None or self.finished
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        r0 = ui.ActionRow(self.buttons[0], self.buttons[1], self.buttons[2])
        r1 = ui.ActionRow(self.buttons[3], self.buttons[4], self.buttons[5])
        r2 = ui.ActionRow(self.buttons[6], self.buttons[7], self.buttons[8])
        content = self.status_text or self._content()
        self.add_item(
            panel(
                self.guild_id,
                title_row("**tic-tac-toe**"),
                sep(),
                ui.TextDisplay(content),
                sep(),
                r0,
                r1,
                r2,
            )
        )

    async def _finish(self, interaction: discord.Interaction | None, winner_mark: str | None):
        self.finished = True
        for child in self.buttons:
            child.disabled = True
        p1 = self.players.get("X")
        p2 = self.players.get("O")
        p1_name = p1.display_name if p1 else "neixo"
        p2_name = p2.display_name if p2 else "neixo"
        vs_header = f"**{p1_name}** vs **{p2_name} (ts so dumb bro)**" if self.self_duel else f"**{p1_name}** vs **{p2_name}**"
        if winner_mark is None:
            note = f"{vs_header}\n\ntie."
            if not self.bot_duel and not self.self_duel:
                ids = [self._id(m) for m in self.players.values() if m]
                if len(ids) == 2 and self.players.get("X") and getattr(self.players["X"], "guild", None):
                    await self.cog._draw(self.players["X"].guild.id, "ttt", *ids)
            elif not self.self_duel:
                await self.cog._casino_bump(-1)
        else:
            winner, loser = self.players[winner_mark], self.players["O" if winner_mark == "X" else "X"]
            bot_won = winner is None or loser is None
            if self.self_duel:
                note = f"{vs_header}\n\n**{winner.display_name}** takes the win! gg"
            elif bot_won:
                await self.cog._casino_bump(1 if winner is not None else -1)
                note = f"{vs_header}\n\n**neixo** im js superior"
            else:
                gid = getattr(self.players["X"], "guild", None).id if getattr(self.players["X"], "guild", None) else 0
                wid, lid = winner.id, loser.id
                if gid:
                    await self.cog._win(gid, "ttt", wid, lid)
                note = f"{vs_header}\n\n**{winner.display_name}** takes the win! gg"
        self.status_text = note
        self.rebuild()
        try:
            if interaction is not None:
                await interaction.response.edit_message(view=self)
        except Exception:
            pass
        self.stop()

    def _id(self, m):
        return m.id if m is not None else 0

    def _name_from(self, uid: int) -> str:
        for p in self.players.values():
            if p is not None and p.id == uid:
                return p.display_name
        return "neixo"

    async def on_timeout(self):
        self.finished = True
        for b in self.buttons:
            b.disabled = True
        self.status_text = "-# tic-tac-toe game expired"
        self.rebuild()
        if getattr(self, "channel_id", None):
            self.cog._views.pop(self.channel_id, None)
        if getattr(self, "message", None):
            try:
                await self.message.edit(view=self)
            except Exception:
                pass
        self.stop()

    async def _click(self, interaction: discord.Interaction, idx: int):
        if self.finished or self.cells[idx] is not None:
            return await interaction.response.defer()
        user = interaction.user
        if user.bot:
            return
        if not self.claimed:
            other = self.players["X"]
            if other and user.id == other.id:
                return await self._deny(interaction, "cant join ur own game.")
            self.players = {"X": self.players["X"], "O": user}
            self.claimed = True
        mover = self.players[self.turn]
        if mover is None:
            return await self._deny(interaction, "my turn.")
        if not self.self_duel and user.id != mover.id:
            return await self._deny(interaction, f"it's {mover.mention}'s turn")

        self.cells[idx] = self.turn
        w = ttt_winner(self.cells)
        full = all(v is not None for v in self.cells)
        if w or full:
            self.rebuild_labels()
            return await self._finish(interaction, w)

        next_mark = "O" if self.turn == "X" else "X"
        self.turn = next_mark
        if self.bot_duel and self.players[self.turn] is None:
            bm = await asyncio.to_thread(ttt_bot_move, self.cells[:])
            self.cells[bm] = "O"
            w2 = ttt_winner(self.cells)
            self.rebuild_labels()
            if w2 or all(v is not None for v in self.cells):
                return await self._finish(interaction, w2)
            self.turn = "X"
        self.rebuild_labels()
        await interaction.response.edit_message(view=self)

    async def _deny(self, interaction: discord.Interaction, why: str):
        try:
            await interaction.response.send_message(f"-# {why}", ephemeral=True)
        except Exception:
            pass


class C4SelfConfirmView(OwnedLayoutView):
    def __init__(self, cog, ctx: commands.Context, prompt_text: str = "-# is this self pleasure? yes or no."):
        self.cog = cog
        self.ctx = ctx
        self.handled = False
        self.channel_id: int | None = ctx.channel.id if ctx.channel else None
        self.prompt_text = prompt_text
        self.guild_id = ctx.guild.id if ctx.guild else None
        super().__init__(author_id=ctx.author.id, timeout=30)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        self.yes_button = action_button("yes", lambda i: self.yes_btn(i, self.yes_button), disabled=self.handled)
        self.no_button = action_button("no", lambda i: self.no_btn(i, self.no_button), disabled=self.handled)
        self.add_item(
            panel(
                self.guild_id,
                title_row("**connect four**"),
                sep(),
                ui.TextDisplay(self.prompt_text),
                sep(),
                ui.ActionRow(self.yes_button, self.no_button),
            )
        )

    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if interaction.user.id != self.ctx.author.id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.handled = True
        try:
            await self.ctx.message.add_reaction(CHECK)
        except Exception:
            pass
        players = {"X": self.ctx.author, "O": self.ctx.author}
        view = C4View(self.cog, self.ctx.author.id, players, bot_duel=False, self_duel=True, guild_id=self.guild_id)
        view.channel_id = self.ctx.channel.id
        view.message = interaction.message
        self.cog._views[self.ctx.channel.id] = view
        await interaction.response.edit_message(view=view)
        self.stop()

    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if interaction.user.id != self.ctx.author.id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.handled = True
        try:
            await self.ctx.message.add_reaction(FAIL)
        except Exception:
            pass
        self.disable_all()
        self.prompt_text = "-# declined"
        self.rebuild()
        if self.channel_id:
            self.cog._views.pop(self.channel_id, None)
        await interaction.response.edit_message(view=self)
        self.stop()

    async def on_timeout(self):
        if not self.handled:
            self.handled = True
            self.disable_all()
            self.prompt_text = "-# expired"
            self.rebuild()
            if self.channel_id:
                self.cog._views.pop(self.channel_id, None)
            if self.message:
                try:
                    await self.message.edit(view=self)
                except Exception:
                    pass
            self.disable_all()
            self.prompt_text = "-# expired"
            self.rebuild()
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


class C4View(ui.LayoutView):
    def __init__(self, cog, host_id: int, players: dict, *, bot_duel: bool, self_duel: bool = False, guild_id: int | None = None):
        super().__init__(timeout=300)
        self.cog = cog
        self.host_id = host_id
        self.players = players
        self.bot_duel = bot_duel
        self.self_duel = self_duel
        self.claimed = bot_duel or self_duel or len([m for m in players.values() if m]) == 2
        self.board = [[None] * 7 for _ in range(6)]
        self.turn = "X"
        self.finished = False
        self.status_text: str | None = None
        p1 = players.get("X")
        self.guild_id = guild_id or (getattr(p1, "guild", None).id if getattr(p1, "guild", None) else None)
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.buttons: list[discord.ui.Button] = []
        for col in range(7):
            btn = discord.ui.Button(
                label=str(col + 1),
                custom_id=f"c4c{col}",
                style=discord.ButtonStyle.primary,
            )
            btn.callback = self._make_drop_cb(col)
            self.buttons.append(btn)

    def _make_drop_cb(self, col: int):
        async def cb(interaction: discord.Interaction):
            await self._drop_flow(interaction, col)
        return cb

    def _render(self) -> str:
        lines = [" ".join(C4_GLYPH[v] for v in row) for row in self.board]
        return "1️⃣ 2️⃣ 3️⃣ 4️⃣ 5️⃣ 6️⃣ 7️⃣\n" + "\n".join(lines)

    def _content(self) -> str:
        p1 = self.players.get("X")
        p2 = self.players.get("O")
        p1_name = p1.display_name if p1 else "neixo"
        p2_name = p2.display_name if p2 else ("neixo" if self.bot_duel else "waiting...")
        mover = self.players.get(self.turn)
        mover_mention = mover.mention if mover else "neixo"
        glyph = "🔴" if self.turn == "X" else "🟡"
        vs_header = f"**{p1_name}** vs **{p2_name} (ts so dumb bro)**" if self.self_duel else f"**{p1_name}** vs **{p2_name}**"
        return f"{vs_header}\n\n{glyph} {mover_mention}, drop a disc\n\n{self._render()}"

    def rebuild(self) -> None:
        self.clear_items()
        r0 = ui.ActionRow(*self.buttons[:5])
        r1 = ui.ActionRow(*self.buttons[5:])
        content = self.status_text or self._content()
        self.add_item(
            panel(
                self.guild_id,
                title_row("**connect four**"),
                sep(),
                ui.TextDisplay(content),
                sep(),
                r0,
                r1,
            )
        )

    async def _finish(self, interaction: discord.Interaction, winner_mark: str | None):
        self.finished = True
        for b in self.buttons:
            b.disabled = True
        p1 = self.players.get("X")
        p2 = self.players.get("O")
        p1_name = p1.display_name if p1 else "neixo"
        p2_name = p2.display_name if p2 else "neixo"
        vs_header = f"**{p1_name}** vs **{p2_name} (ts so dumb bro)**" if self.self_duel else f"**{p1_name}** vs **{p2_name}**"

        if winner_mark is None:
            if not self.self_duel:
                ids = [p.id for p in self.players.values() if p]
                if len(ids) == 2 and self.players.get("X") and getattr(self.players["X"], "guild", None):
                    await self.cog._draw(self.players["X"].guild.id, "c4", *ids)
            note = f"{vs_header}\n\ntie.\n\n{self._render()}"
        else:
            winner, loser = self.players[winner_mark], self.players["O" if winner_mark == "X" else "X"]
            if self.self_duel:
                note = f"{vs_header}\n\n**{winner.display_name}** connects four! gg\n\n{self._render()}"
            elif winner is None or loser is None:
                await self.cog._casino_bump(1 if winner is not None else -1)
                note = f"{vs_header}\n\n**neixo** im js superior\n\n{self._render()}"
            else:
                gid = getattr(winner, "guild", None).id if getattr(winner, "guild", None) else 0
                if gid:
                    await self.cog._win(gid, "c4", winner.id, loser.id)
                note = f"{vs_header}\n\n**{winner.display_name}** connects four! gg\n\n{self._render()}"
        self.status_text = note
        self.rebuild()
        try:
            await interaction.response.edit_message(view=self)
        except Exception:
            pass
        self.stop()

    async def on_timeout(self):
        self.finished = True
        for b in self.buttons:
            b.disabled = True
        self.status_text = "-# connect four game expired"
        self.rebuild()
        if getattr(self, "channel_id", None):
            self.cog._views.pop(self.channel_id, None)
        if getattr(self, "message", None):
            try:
                await self.message.edit(view=self)
            except Exception:
                pass
        self.stop()

    async def _drop_flow(self, interaction: discord.Interaction, col: int):
        if self.finished:
            return await interaction.response.defer()
        user = interaction.user
        if user.bot:
            return
        if not self.claimed:
            other = self.players["X"]
            if other and user.id == other.id:
                return await self._deny(interaction, "cant join ur own game.")
            self.players = {"X": self.players["X"], "O": user}
            self.claimed = True
        mover = self.players[self.turn]
        if mover is None:
            return await self._deny(interaction, "my turn.")
        if not self.self_duel and user.id != mover.id:
            return await self._deny(interaction, f"it's {mover.mention}'s turn")
        if not c4_drop(self.board, col, self.turn):
            return await self._deny(interaction, "column's full find another.")

        w = c4_winner(self.board)
        if w or c4_full(self.board):
            return await self._finish(interaction, w)

        self.turn = "O" if self.turn == "X" else "X"
        if self.bot_duel and self.players[self.turn] is None:
            col_pick = await asyncio.to_thread(c4_bot_move, self.board, bot_disc="O", player_disc="X")
            c4_drop(self.board, col_pick, "O")
            w2 = c4_winner(self.board)
            if w2 or c4_full(self.board):
                return await self._finish(interaction, w2)
            self.turn = "X"
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def _deny(self, interaction: discord.Interaction, why: str):
        try:
            await interaction.response.send_message(f"-# {why}", ephemeral=True)
        except Exception:
            pass


def _copy_board(board):
    return [row[:] for row in board]


class BJView(ui.LayoutView):
    """Casino blackjack with corwinbot's exact rule table, stakes are bragging rights."""

    def __init__(self, cog, player: discord.Member, stake: int):
        super().__init__(timeout=180)
        self.cog = cog
        self.player = player
        self.stake = max(int(stake), 0)
        self.deck = bj_build_deck()
        self.player_hand = [self.deck.pop(), self.deck.pop()]
        self.dealer_hand = [self.deck.pop(), self.deck.pop()]
        self.doubled = False
        self.done = False
        self.verdict_text: str | None = None
        self.guild_id = player.guild.id if getattr(player, "guild", None) else None
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.hit_button = discord.ui.Button(label="hit", custom_id="bj_hit", style=discord.ButtonStyle.secondary)
        self.stand_button = discord.ui.Button(label="stand", custom_id="bj_stand", style=discord.ButtonStyle.secondary)
        self.double_button = discord.ui.Button(label="double", custom_id="bj_double", style=discord.ButtonStyle.secondary)
        self.hit_button.callback = self._on_hit
        self.stand_button.callback = self._on_stand
        self.double_button.callback = self._on_double

    def hand_str(self, hand, hide_hole=False):
        return " ".join(
            f"{r}{s}" if not (hide_hole and i == 1) else "\u25a0\u26a1" for i, (r, s) in enumerate(hand)
        )

    def visible_value(self, hand, hide_hole=False):
        return "?" if hide_hole else str(bj_hand_value(hand))

    def _content(self) -> str:
        pv = bj_hand_value(self.player_hand)
        hole_hidden = not self.done
        lines = []
        if self.stake:
            mult = 2 if self.doubled else 1
            lines.append(f"-# stakes **{self.stake}**" + (" ×2 doubled" if self.doubled else "") + f" · pot {self.stake * mult}")
        lines.append(f"u \u22ee {self.hand_str(self.player_hand)} \u00b7 **{pv}**")
        lines.append(f"dealer \u22ee {self.hand_str(self.dealer_hand, hole_hidden)} \u00b7 **{self.visible_value(self.dealer_hand, hole_hidden)}**")
        if self.verdict_text:
            lines.append(f"\n{self.verdict_text}")
        return "\n".join(lines)

    def rebuild(self) -> None:
        self.clear_items()
        self.double_button.disabled = self.done or len(self.player_hand) != 2
        self.hit_button.disabled = self.done
        self.stand_button.disabled = self.done
        self.add_item(
            panel(
                self.guild_id,
                title_row("**blackjack**"),
                sep(),
                ui.TextDisplay(self._content()),
                sep(),
                ui.ActionRow(self.hit_button, self.stand_button, self.double_button),
            )
        )

    def embed(self):
        pv = bj_hand_value(self.player_hand)
        hole_hidden = not self.done
        d = discord.Embed(title="blackjack", color=EMBED_COLOR)
        if self.stake:
            mult = 2 if self.doubled else 1
            d.description = (
                f"-# stakes **{self.stake}**" + (" ×2 doubled" if self.doubled else "") + f" · pot {self.stake * mult}\n"
            )
        lines = [
            f"u \u22ee {self.hand_str(self.player_hand)} \u00b7 **{pv}**",
            f"dealer \u22ee {self.hand_str(self.dealer_hand, hole_hidden)} \u00b7 **{self.visible_value(self.dealer_hand, hole_hidden)}**",
        ]
        base_desc = d.description or ""
        d.description = base_desc + "\n".join(lines)
        return d

    async def settle(self, interaction: discord.Interaction):
        self.done = True
        pv = bj_hand_value(self.player_hand)
        while bj_hand_value(self.dealer_hand) < DEALER_STAND:
            self.dealer_hand.append(self.deck.pop())
        dv = bj_hand_value(self.dealer_hand)
        if dv > 21:
            verdict = "u win. good job"
            outcome = 1
        elif dv > pv:
            verdict = "dealer takes it. u r cooked."
            outcome = -1
        elif dv < pv:
            verdict = "u win. clean."
            outcome = 1
        else:
            verdict = "**push** \u00b7 bets returned"
            outcome = 0
        extra = ""
        if self.stake:
            amt = self.stake * (2 if self.doubled else 1)
            delta = {"wins": amt, "losses": -amt, "pushes": 0}
            key = {-1: "losses", 0: "pushes", 1: "wins"}[outcome]
            extra = f" \u00b7 {'+' if delta[key] > 0 else ''}{delta[key]}" if key != "pushes" else " \u00b7 \u00b10"
        await self.cog._casino_bump(outcome)
        self.verdict_text = f"-# {verdict}{extra}"
        self.rebuild()
        await interaction.response.edit_message(view=self)
        self.stop()

    async def busted(self, interaction: discord.Interaction):
        self.done = True
        await self.cog._casino_bump(-1)
        self.verdict_text = "-# busted. greedy mf."
        self.rebuild()
        await interaction.response.edit_message(view=self)
        self.stop()

    def _owner_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.player.id

    async def _on_hit(self, interaction: discord.Interaction):
        if self.done:
            return await interaction.response.defer()
        if not self._owner_check(interaction):
            return await self._deny(interaction, "aint ur table.")
        self.player_hand.append(self.deck.pop())
        if bj_hand_value(self.player_hand) > 21:
            return await self.busted(interaction)
        if bj_hand_value(self.player_hand) == 21:
            return await self.settle(interaction)
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def _on_stand(self, interaction: discord.Interaction):
        if self.done:
            return await interaction.response.defer()
        if not self._owner_check(interaction):
            return await self._deny(interaction, "aint ur table.")
        await self.settle(interaction)

    async def _on_double(self, interaction: discord.Interaction):
        if self.done:
            return await interaction.response.defer()
        if not self._owner_check(interaction):
            return await self._deny(interaction, "aint ur table.")
        if len(self.player_hand) != 2:
            return await self._deny(interaction, "can only double on opening hand.")
        self.doubled = True
        self.player_hand.append(self.deck.pop())
        if bj_hand_value(self.player_hand) > 21:
            return await self.busted(interaction)
        await self.settle(interaction)

    async def _deny(self, interaction: discord.Interaction, why: str):
        try:
            await interaction.response.send_message(f"-# {why}", ephemeral=True)
        except Exception:
            pass

    async def on_timeout(self):
        self.done = True
        self.rebuild()
        if getattr(self, "channel_id", None):
            self.cog._views.pop(self.channel_id, None)
        if getattr(self, "message", None):
            try:
                await self.message.edit(view=self)
            except Exception:
                pass
        self.stop()


class BombLobbyView(ui.LayoutView):
    def __init__(self, cog, channel_id: int, host_id: int, guild_id: int | None = None):
        super().__init__(timeout=90)
        self.cog = cog
        self.channel_id = channel_id
        self.host_id = host_id
        self.guild_id = guild_id
        self.player_ids: list[int] = [host_id]
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.join_button = discord.ui.Button(label="join", custom_id="bomb_join", style=discord.ButtonStyle.secondary)
        self.leave_button = discord.ui.Button(label="leave", custom_id="bomb_leave", style=discord.ButtonStyle.secondary)
        self.start_button = discord.ui.Button(label="start", custom_id="bomb_start", style=discord.ButtonStyle.success)
        self.cancel_button = discord.ui.Button(label="cancel", custom_id="bomb_cancel", style=discord.ButtonStyle.danger)
        self.join_button.callback = lambda i: self.join(i, self.join_button)
        self.leave_button.callback = lambda i: self.leave(i, self.leave_button)
        self.start_button.callback = lambda i: self.start(i, self.start_button)
        self.cancel_button.callback = lambda i: self.cancel(i, self.cancel_button)

    def _players_line(self):
        names = []
        for pid in self.player_ids:
            u = self.cog.bot.get_user(pid) if hasattr(self.cog, "bot") else None
            name = getattr(u, "display_name", None)
            if isinstance(name, str):
                names.append(name)
            else:
                names.append(f"<@{pid}>")
        return " · ".join(names) or "—"

    def embed(self):
        host_user = self.cog.bot.get_user(self.host_id)
        e = discord.Embed(
            title="word bomb — lobby",
            description=(
                f"**host**: <@{self.host_id}>\n"
                f"**players** ({len(self.player_ids)}/8): {self._players_line()}\n"
                f"**rules**: type a word containing the target letters before the fuse burns · 30s start fuse · −2s per word"
            ),
            color=EMBED_COLOR,
        )
        if host_user:
            icon_url = host_user.display_avatar.url if hasattr(host_user, "display_avatar") else (host_user.avatar.url if host_user.avatar else None)
            e.set_footer(text=f"hosted by {host_user.display_name} · auto-starts in 90s", icon_url=icon_url)
        else:
            e.set_footer(text="last word standing wins · auto-starts in 90s")
        return e

    def rebuild(self) -> None:
        self.clear_items()
        desc = (
            f"**host**: <@{self.host_id}>\n"
            f"**players** ({len(self.player_ids)}/8): {self._players_line()}\n"
            f"**rules**: type a word containing the target letters before the fuse burns · 30s start fuse · −2s per word\n"
            f"-# auto-starts in 90s"
        )
        self.add_item(
            panel(
                self.guild_id,
                title_row("**word bomb — lobby**"),
                sep(),
                ui.TextDisplay(desc),
                sep(),
                ui.ActionRow(self.join_button, self.leave_button, self.start_button, self.cancel_button),
            )
        )

    async def join(self, interaction: discord.Interaction, _btn=None):
        if interaction.user.id in self.player_ids:
            return await self._deny(interaction, "u r already in bro.")
        if len(self.player_ids) >= 8:
            return await self._deny(interaction, "circle's full (8)")
        self.player_ids.append(interaction.user.id)
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def leave(self, interaction: discord.Interaction, _btn=None):
        if interaction.user.id not in self.player_ids:
            return await self._deny(interaction, "bro u aint even in the game.")
        self.player_ids.remove(interaction.user.id)
        if not self.player_ids:
            self.cog._bomb_lobbies.pop(self.channel_id, None)
            self.stop()
            return await interaction.response.edit_message(view=_status_layout("-# lobby dissolved.", self.guild_id))
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def start(self, interaction: discord.Interaction, _btn=None):
        if interaction.user.id != self.host_id:
            return await self._deny(interaction, "u aint the host sit down.")
        if len(self.player_ids) < 2:
            return await self._deny(interaction, "playing with urself again? need 2+ ppl.")
        await interaction.response.defer()
        await self.cog._start_bomb(self.channel_id, list(self.player_ids), interaction.message)

    async def cancel(self, interaction: discord.Interaction, _btn=None):
        if interaction.user.id != self.host_id:
            return await self._deny(interaction, "only host can cancel.")
        self.cog._bomb_lobbies.pop(self.channel_id, None)
        self.stop()
        await interaction.response.edit_message(view=_status_layout("-# lobby cancelled.", self.guild_id))

    async def _deny(self, interaction: discord.Interaction, why: str):
        try:
            await interaction.response.send_message(f"-# {why}", ephemeral=True)
        except Exception:
            pass

    async def on_timeout(self):
        cid = self.channel_id
        lobby = self.cog._bomb_lobbies.pop(cid, None)
        if lobby is self and len(self.player_ids) >= 2:
            msg = self.cog._bomb_msgs.get(cid)
            try:
                await self.cog._start_bomb(cid, list(self.player_ids), msg)
            except Exception:
                log.exception("bomb autostart failed")


# ── cog ──────────────────────────────────────────────────────────────


class MiniGames(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.data: dict = {}
        self.word_index = None
        self.word_set = None
        self.buckets: dict = {}
        self._bomb_lobbies: dict[int, BombLobbyView] = {}
        self._bomb_msgs: dict[int, discord.Message] = {}
        self._bomb_votekicks: dict[int, dict] = {}
        self._games: dict[int, dict] = {}
        self._views: dict[int, ui.LayoutView] = {}
        self._lock = asyncio.Lock()

    async def _ensure_words(self) -> None:
        if self.word_index is None:
            self.word_index = await get_word_index(WORDS_PATH, with_bomb_buckets=True)
        if self.word_index and not self.buckets:
            self.buckets = await self.word_index.aget_bomb_buckets()
        if self.word_index:
            log.info("minigames: %d words indexed for word bomb (shared)", len(self.word_index))

    def _active_word_set(self):
        return self.word_set if self.word_set is not None else self.word_index

    async def cog_load(self):
        self.data = load_json(MINIGAMES_FILE) or {}
        self.data.setdefault("games", {})
        self.data.setdefault("casino", {})
        await self._ensure_words()

    def cog_unload(self):
        for g in list(self._games.values()):
            task = g.get("timer_task")
            if task:
                task.cancel()
        self._games.clear()
        for v in list(self._views.values()):
            if hasattr(v, "disable_all"):
                v.disable_all()
            else:
                for c in (v.walk_children() if hasattr(v, "walk_children") else getattr(v, "children", [])):
                    if hasattr(c, "disabled"):
                        c.disabled = True
            v.stop()
        self._views.clear()
        for l in list(self._bomb_lobbies.values()):
            if hasattr(l, "disable_all"):
                l.disable_all()
            else:
                for c in (l.walk_children() if hasattr(l, "walk_children") else getattr(l, "children", [])):
                    if hasattr(c, "disabled"):
                        c.disabled = True
            l.stop()
        self._bomb_lobbies.clear()
        self._bomb_msgs.clear()
        self._bomb_votekicks.clear()


    def _save_async(self):
        save_json(MINIGAMES_FILE, self.data)

    # score plumbing -------------------------------------------------

    async def _win(self, guild_id, game, winner_id, loser_id):
        async with self._lock:
            record_score(self.data, game, winner_id, loser_id)
            self._save_async()

    async def _draw(self, guild_id, game, uid_a, uid_b):
        async with self._lock:
            record_draw(self.data, game, uid_a, uid_b)
            self._save_async()

    async def _casino_bump(self, outcome: int):
        async with self._lock:
            rec = self.data.setdefault("casino", {})
            cur = rec.setdefault("_agg", {"w": 0, "l": 0, "p": 0})
            if outcome == 1:
                cur["w"] += 1
            elif outcome == -1:
                cur["l"] += 1
            else:
                cur["p"] += 1
            self._save_async()

    async def _replace_active_view(self, channel, new_view):
        old = self._views.pop(channel.id, None)
        if old is not None:
            if hasattr(old, "disable_all"):
                old.disable_all()
            if hasattr(old, "rebuild"):
                try:
                    old.rebuild()
                except Exception:
                    pass
            old.stop()
            old_msg = getattr(old, "message", None)
            if old_msg is not None:
                try:
                    await old_msg.edit(view=old)
                except Exception:
                    pass
        if new_view is not None:
            self._views[channel.id] = new_view

    # hub ------------------------------------------------------------

    @commands.command(name="minigames", aliases=["games", "mg"])
    @help_meta(
        usage="`.minigames`",
        desc="Interactive hub showcasing all available mini-games and how to play.",
        section="Mini-Games",
        perm_tier="public",
        examples=[".minigames", ".games", ".mg"],
        params=[],
        note="Use `.mgtop <game>` or `.lwstats` to view ladders and records.",
    )
    async def minigames_cmd(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        color = get_embed_color(ctx.guild.id)
        embed = discord.Embed(
            title="mini-games",
            description=(
                "**`·`** `.ttt [@user|bot]`\n"
                "-# 3x3 tic-tac-toe duel against members or unbeatable minimax AI\n\n"
                "**`·`** `.c4 [@user|bot]`\n"
                "-# 7x6 connect four with 4-ply lookahead tactical AI\n\n"
                "**`·`** `.bomb`\n"
                "-# word bomb party — type words containing target letters before the fuse burns\n\n"
                "**`·`** `.lw` · `.lastword`\n"
                "-# word-chain survival lobby with live cards and customizable lives/timer\n\n"
                "**`·`** `.bj [stakes]`\n"
                "-# casino blackjack table with hit, stand, double down, dealer stands on 17\n\n"
                "**`·`** `.counting <#channel>`\n"
                "-# dedicated counting channel with turn validation and streaks\n\n"
                "**`·`** `.mgtop <ttt|c4|bomb|bj>` · `.lwstats`\n"
                "-# game ladders, win streaks, and player statistics"
            ),
            color=color,
        )
        embed.set_footer(text="neixo mini-games · play with friends or duel the bot")
        await ctx.send(embed=embed)

    # ttt ------------------------------------------------------------

    @commands.command(name="ttt", aliases=["tictactoe"])
    @help_meta(
        usage="`.ttt [@user|bot]`",
        desc="Classic tic-tac-toe on a button grid. Challenge someone, post an open challenge, or duel the bot.",
        section="Mini-Games",
        perm_tier="public",
        examples=[".ttt @mia", ".ttt", ".ttt bot"],
        params=[{"name": "opponent", "type": "member", "required": False, "desc": "Whoever you want to face. `bot` duels the bot, omit for an open challenge."}],
        note="Streaks tracked via `.mgtop ttt`.",
    )
    async def ttt_cmd(self, ctx: commands.Context, opponent: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if opponent and (opponent.bot or opponent.id == ctx.author.id) and opponent.id != self.bot.user.id:
            if opponent.bot and opponent.id != self.bot.user.id:
                bot_msg = random.choice([
                    "-# maybe in another life when u r also a bot try that",
                    "-# unfortunately discord didint give bots ability to play with u",
                    "-# wait like 5 more years and bots might actually be able to interact with u.",
                ])
                return await ctx.send(bot_msg)
            if opponent.id == ctx.author.id:
                prompt_text = random.choice([
                    "-# is this self pleasure? yes or no.",
                    "-# r u dumb? yes or no.",
                ])
                confirm_view = TTTSelfConfirmView(self, ctx, prompt_text=prompt_text)
                await self._replace_active_view(ctx.channel, confirm_view)
                msg = await send_panel(ctx, confirm_view)
                confirm_view.message = msg

                async def _text_listener():
                    def check_msg(m: discord.Message):
                        return (
                            m.author.id == ctx.author.id
                            and m.channel.id == ctx.channel.id
                            and m.content.lower().strip() in ("yes", "no")
                        )
                    try:
                        reply = await self.bot.wait_for("message", timeout=30, check=check_msg)
                        if not confirm_view.handled:
                            confirm_view.handled = True
                            confirm_view.stop()
                            if reply.content.lower().strip() == "yes":
                                try:
                                    await ctx.message.add_reaction(CHECK)
                                    await reply.add_reaction(CHECK)
                                except Exception:
                                    pass
                                players = {"X": ctx.author, "O": ctx.author}
                                view = TTTView(self, ctx.author.id, players, bot_duel=False, self_duel=True, guild_id=ctx.guild.id)
                                view.channel_id = ctx.channel.id
                                view.message = msg
                                self._views[ctx.channel.id] = view
                                await msg.edit(view=view)
                            else:
                                try:
                                    await ctx.message.add_reaction(FAIL)
                                    await reply.add_reaction(FAIL)
                                except Exception:
                                    pass
                                confirm_view.disable_all()
                                confirm_view.prompt_text = "-# declined"
                                confirm_view.rebuild()
                                self._views.pop(ctx.channel.id, None)
                                await msg.edit(view=confirm_view)
                    except (asyncio.TimeoutError, asyncio.CancelledError):
                        pass

                asyncio.create_task(_text_listener())
                return
        if opponent and opponent.id != self.bot.user.id:
            view = GameChallengeView(self, "ttt", ctx.author, opponent)
            view.channel_id = ctx.channel.id
            await self._replace_active_view(ctx.channel, view)
            msg = await send_panel(ctx, view)
            view.message = msg
            return
        players = {"X": ctx.author, "O": None}
        bot_duel = opponent is not None and opponent.id == self.bot.user.id
        await self._replace_active_view(ctx.channel, None)
        view = TTTView(self, ctx.author.id, players, bot_duel=bot_duel, guild_id=ctx.guild.id)
        view.channel_id = ctx.channel.id
        self._views[ctx.channel.id] = view
        msg = await send_panel(ctx, view)
        view.message = msg

    # c4 --------------------------------------------------------------

    @commands.command(name="c4", aliases=["connectfour"])
    @help_meta(
        usage="`.c4 [@user|bot]`",
        desc="Connect four on a monochrome grid — drop discs by tapping columns.",
        section="Mini-Games",
        perm_tier="public",
        examples=[".c4 @kai", ".c4", ".c4 bot"],
        params=[{"name": "opponent", "type": "member", "required": False, "desc": "Face a member, `bot`, or leave open."}],
        note="Streaks tracked via `.mgtop c4`.",
    )
    async def c4_cmd(self, ctx: commands.Context, opponent: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if opponent and (opponent.bot or opponent.id == ctx.author.id) and opponent.id != self.bot.user.id:
            if opponent.bot and opponent.id != self.bot.user.id:
                bot_msg = random.choice([
                    "-# maybe in another life when u r also a bot try that",
                    "-# unfortunately discord didint give bots ability to play with u",
                    "-# wait like 5 more years and bots might actually be able to interact with u.",
                ])
                return await ctx.send(bot_msg)
            if opponent.id == ctx.author.id:
                prompt_text = random.choice([
                    "-# is this self pleasure? yes or no.",
                    "-# r u dumb? yes or no.",
                ])
                confirm_view = C4SelfConfirmView(self, ctx, prompt_text=prompt_text)
                await self._replace_active_view(ctx.channel, confirm_view)
                msg = await send_panel(ctx, confirm_view)
                confirm_view.message = msg

                async def _text_listener():
                    def check_msg(m: discord.Message):
                        return (
                            m.author.id == ctx.author.id
                            and m.channel.id == ctx.channel.id
                            and m.content.lower().strip() in ("yes", "no")
                        )
                    try:
                        reply = await self.bot.wait_for("message", timeout=30, check=check_msg)
                        if not confirm_view.handled:
                            confirm_view.handled = True
                            confirm_view.stop()
                            if reply.content.lower().strip() == "yes":
                                try:
                                    await ctx.message.add_reaction(CHECK)
                                    await reply.add_reaction(CHECK)
                                except Exception:
                                    pass
                                players = {"X": ctx.author, "O": ctx.author}
                                view = C4View(self, ctx.author.id, players, bot_duel=False, self_duel=True, guild_id=ctx.guild.id)
                                view.channel_id = ctx.channel.id
                                view.message = msg
                                self._views[ctx.channel.id] = view
                                await msg.edit(view=view)
                            else:
                                try:
                                    await ctx.message.add_reaction(FAIL)
                                    await reply.add_reaction(FAIL)
                                except Exception:
                                    pass
                                confirm_view.disable_all()
                                confirm_view.prompt_text = "-# declined"
                                confirm_view.rebuild()
                                self._views.pop(ctx.channel.id, None)
                                await msg.edit(view=confirm_view)
                    except (asyncio.TimeoutError, asyncio.CancelledError):
                        pass

                asyncio.create_task(_text_listener())
                return
        if opponent and opponent.id != self.bot.user.id:
            view = GameChallengeView(self, "c4", ctx.author, opponent)
            view.channel_id = ctx.channel.id
            await self._replace_active_view(ctx.channel, view)
            msg = await send_panel(ctx, view)
            view.message = msg
            return
        players = {"X": ctx.author, "O": None}
        bot_duel = opponent is not None and opponent.id == self.bot.user.id
        await self._replace_active_view(ctx.channel, None)
        view = C4View(self, ctx.author.id, players, bot_duel=bot_duel, guild_id=ctx.guild.id)
        view.channel_id = ctx.channel.id
        self._views[ctx.channel.id] = view
        msg = await send_panel(ctx, view)
        view.message = msg

    # bomb ------------------------------------------------------------

    @commands.command(name="bomb", aliases=["bombparty", "wb", "wordbomb"])
    @help_meta(
        usage="`.bomb`  ·  `.wb`  ·  `.wordbomb`",
        desc="fast-paced word game where players type a word containing the prompt",
        section="Mini-Games",
        perm_tier="public",
        examples=[".bomb", ".wb", ".wordbomb"],
        params=[],
        note="30s opening fuse, shrinks 2s per survived word down to 10s",
    )
    async def bomb_cmd(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        await self._ensure_words()
        if not self._active_word_set():
            return await ctx.send("-# dictionary broke. cant play rn.")
        if ctx.channel.id in self._games:
            return await ctx.send("-# a bomb is already ticking here.")
        if ctx.channel.id in self._bomb_lobbies:
            existing = self._bomb_lobbies.get(ctx.channel.id)
            if existing and not existing.is_finished():
                return await ctx.send("-# lobby's already open below.")
            self._bomb_lobbies.pop(ctx.channel.id, None)
            self._bomb_msgs.pop(ctx.channel.id, None)
        view = BombLobbyView(self, ctx.channel.id, ctx.author.id, guild_id=ctx.guild.id if ctx.guild else None)

        self._bomb_lobbies[ctx.channel.id] = view
        msg = await send_panel(ctx, view)
        self._bomb_msgs[ctx.channel.id] = msg

    async def _start_bomb(self, channel_id: int, player_ids: list[int], lobby_msg: discord.Message | None):
        if channel_id in self._games:
            return
        lobby = self._bomb_lobbies.pop(channel_id, None)
        if lobby:
            lobby.stop()
        if lobby_msg:
            try:
                guild_id = lobby_msg.guild.id if lobby_msg.guild else None
                await lobby_msg.edit(view=_status_layout("-# fuse lit.", guild_id))
            except Exception:
                pass
        channel = self.bot.get_channel(channel_id)
        frag = await asyncio.to_thread(pick_bomb_fragment, self.buckets, used_words=set(), bombs_played=0)
        g = {
            "order": list(player_ids),
            "idx": 0,
            "alive": {pid for pid in player_ids},
            "strikes": {},
            "fragment": frag,
            "used": set(),
            "fuse": 30.0,
            "round": 0,
            "gen": 0,
            "timer_task": None,
            "host_channel": channel_id,
        }
        self._games[channel_id] = g
        await self._announce_turn(channel_id, word_used=None)
        self._arm_timer(channel_id, g["gen"])

    def _next_alive_idx(self, g: dict, from_idx: int) -> int:
        for step in range(1, len(g["order"]) + 1):
            i = (from_idx + step) % len(g["order"])
            if g["order"][i] in g["alive"]:
                return i
        return from_idx

    def _player_name(self, uid: int) -> str:
        u = self.bot.get_user(uid)
        return u.display_name if u else "someone"

    def _bomb_embed(self, g: dict, *, eliminated: int | None = None, note: str | None = None):
        alive_names = " \u00b7 ".join(self._player_name(pid) for pid in g["order"] if pid in g["alive"])
        desc = (
            f"target \u2192 **{g['fragment'].upper()}**\n"
            f"fuse \u22ee **{int(g['fuse'])}s**\n"
            f"alive \u22ee {alive_names}"
        )
        if note:
            desc += f"\n-# {note}"
        if eliminated:
            desc += f"\n-# **{self._player_name(eliminated)}** blew up. rip."
        e = discord.Embed(title="word bomb", description=desc, color=EMBED_COLOR)
        nxt = self._player_name(g["order"][g["idx"]])
        e.set_footer(text=f"{nxt}, speak up \u00b7 used words reset per match")
        return e

    async def _announce_turn(self, channel_id: int, *, word_used: str | None = None, note: str | None = None, eliminated: int | None = None):
        g = self._games.get(channel_id)
        if not g:
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            return
        content = f"-# **{word_used}** absorbed the spark \u00b7 fuse tightened" if word_used else None
        msg = await channel.send(
            content=content or note,
            embed=self._bomb_embed(g, eliminated=eliminated),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _advance(self, channel_id: int):
        g = self._games.get(channel_id)
        if not g:
            return
        g["idx"] = self._next_alive_idx(g, g["idx"])
        g["round"] += 1
        g["fuse"] = max(10.0, g["fuse"] - 2.0)
        g["gen"] += 1
        g["fragment"] = await asyncio.to_thread(pick_bomb_fragment, self.buckets, g["used"], g["round"])
        await self._announce_turn(channel_id)
        self._arm_timer(channel_id, g["gen"])

    def _arm_timer(self, channel_id: int, gen: int):
        g = self._games.get(channel_id)
        if not g:
            return
        task = g.get("timer_task")
        if task:
            task.cancel()
        g["timer_task"] = asyncio.create_task(self._fuse_timer(channel_id, gen))

    async def _fuse_timer(self, channel_id: int, gen: int):
        g = self._games.get(channel_id)
        if not g:
            return
        try:
            await asyncio.sleep(g["fuse"])
        except asyncio.CancelledError:
            return
        g = self._games.get(channel_id)
        if not g or g["gen"] != gen:
            return
        uid = g["order"][g["idx"]]
        strikes = g["strikes"].get(uid, 0) + 1
        g["strikes"][uid] = strikes
        if strikes >= 2:
            await self._eliminate(channel_id, uid, reason="took too long. blew up.")
        else:
            await self._announce_turn(channel_id, note=f"too slow — strike {strikes}/2, fuse stays lit")
            self._arm_timer(channel_id, gen)

    async def _eliminate(self, channel_id: int, uid: int, reason: str):
        g = self._games.get(channel_id)
        if not g or uid not in g["alive"]:
            return
        was_current_turn = (g["order"][g["idx"]] == uid)
        g["alive"].discard(uid)
        g["gen"] += 1
        task = g.get("timer_task")
        if task:
            task.cancel()
        if len(g["alive"]) <= 1:
            winner = next(iter(g["alive"]), None)
            self._games.pop(channel_id, None)
            channel = self.bot.get_channel(channel_id)
            if channel and winner:
                record_score(self.data, "bomb", winner, None)
                self._save_async()
                name = self._player_name(winner)
                streak = self.data["games"]["bomb"]["streaks"].get(str(winner), {})
                best = streak.get("best", 1)
                await channel.send(
                    f"-# **{name}** stands alone \u00b7 bomb defused {best}x best streak",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            elif channel:
                await channel.send("-# yall all died. tragic.")
            return
        if was_current_turn or g["order"][g["idx"]] not in g["alive"]:
            g["idx"] = self._next_alive_idx(g, g["idx"])
            g["round"] += 1
            g["fragment"] = await asyncio.to_thread(pick_bomb_fragment, self.buckets, g["used"], g["round"])
        await self._announce_turn(channel_id, eliminated=uid, note=reason)
        self._arm_timer(channel_id, g["gen"])

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        cid = message.channel.id
        g = self._games.get(cid)
        if not g:
            return
        if message.author.id != g["order"][g["idx"]] or message.author.id not in g["alive"]:
            return
        wset = self._active_word_set()
        if not wset:
            await self._ensure_words()
            wset = self._active_word_set()
        word_raw = message.content.strip()
        ok, result = bomb_word_valid(g["fragment"], word_raw, wset or set(), g["used"])
        if not ok:
            uid = message.author.id
            strikes = g["strikes"].get(uid, 0) + 1
            g["strikes"][uid] = strikes
            if strikes >= 2:
                try:
                    await message.add_reaction(FAIL)
                except Exception:
                    pass
                await self._eliminate(cid, uid, reason=f"\u2717 **{result}**")
            else:
                try:
                    await message.add_reaction(FAIL)
                except Exception:
                    pass
                await self._announce_turn(cid, note=f"\u2717 {result} \u00b7 strike {strikes}/2 clock ticking.")
            return
        g["used"].add(result)
        g["gen"] += 1
        try:
            await message.add_reaction(CHECK)
        except Exception:
            pass
        if BOMB_MIN_WORD and len(result) >= 12:
            g["fuse"] = max(10.0, g["fuse"] - 1.0)   # long words earn back a second
        if cid in self._bomb_votekicks:
            self._bomb_votekicks.pop(cid, None)
        await self._advance(cid)

    @commands.command(name="bombvotekick", aliases=["bvk", "bombvk"])
    @help_meta(
        usage="`.bvk @player`",
        desc="vote to kick an inactive player from an active word bomb game",
        section="Mini-Games",
        examples=[".bvk @someone"],
        params=[{"name": "player", "type": "member", "required": True, "desc": "The player to vote kick"}],
    )
    async def bombvotekick_cmd(self, ctx: commands.Context, player: discord.Member):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        cid = ctx.channel.id
        g = self._games.get(cid)
        if not g:
            lw_cog = self.bot.get_cog("LastWord")
            if lw_cog and cid in getattr(lw_cog, "_games", {}):
                return await lw_cog.lwvotekick_cmd(ctx, player)
            return await ctx.send("-# no active game here.")
        alive_pids = g.get("alive", set())
        if ctx.author.id not in alive_pids:
            return await ctx.send("-# u dead or not in game. cant vote.")
        if player.id not in alive_pids:
            return await ctx.send("-# they aint even alive in the game.")
        if player.id == ctx.author.id:
            return await ctx.send("-# kicking urself? js leave.")

        now = time.time()
        vk = self._bomb_votekicks.get(cid)

        # Clear expired vote-kick (>30s)
        if vk and now - vk.get("start_time", 0) > 30:
            vk = None
            self._bomb_votekicks.pop(cid, None)

        if vk and vk.get("target_id") != player.id:
            return await ctx.send("-# already votekicking someone else chill.")

        if not vk:
            vk = {
                "target_id": player.id,
                "votes": set(),
                "start_time": now,
            }
            self._bomb_votekicks[cid] = vk

        vk["votes"].add(ctx.author.id)
        other_alive = [pid for pid in alive_pids if pid != player.id]
        needed = (len(other_alive) // 2) + 1
        current_votes = len(vk["votes"])

        if current_votes >= needed:
            self._bomb_votekicks.pop(cid, None)
            await ctx.send(f"-# {player.mention} kicked by popular demand.")
            await self._eliminate(cid, player.id, reason="vote-kicked")
        else:
            await ctx.send(
                f"-# vote to kick {player.mention} recorded ({current_votes}/{needed} needed)."
            )

    # blackjack --------------------------------------------------------


    @commands.command(name="bj", aliases=["blackjack"])
    @help_meta(
        usage="`.bj [stakes]`",
        desc="Fast casino blackjack — Hit, Stand, Double. Dealer stands on 17, pushes give nothing.",
        section="Mini-Games",
        perm_tier="public",
        examples=[".bj 500", ".bj"],
        params=[{"name": "stakes", "type": "int", "required": False, "desc": "Notional stakes printed on the table. No currency economy yet — glory counts."}],
        note="Double fires once on your opening pair and draws exactly one card.",
    )
    @commands.cooldown(2, 30, commands.BucketType.user)
    async def bj_cmd(self, ctx: commands.Context, stake: int = 0):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if stake < 0:
            return await ctx.send("-# negative stakes? nice try.")
        await self._replace_active_view(ctx.channel, None)
        view = BJView(self, ctx.author, min(stake, 100000))
        view.channel_id = ctx.channel.id
        self._views[ctx.channel.id] = view
        msg = await send_panel(ctx, view)
        view.message = msg

    # leaderboards ------------------------------------------------------

    @commands.group(name="mgtop", invoke_without_command=True)
    @help_meta(
        usage="`.mgtop <ttt|c4|bomb|bj>`",
        desc="Mini-game leaderboard — wins, losses and best win-streaks per game.",
        section="Mini-Games",
        perm_tier="public",
        examples=[".mgtop ttt", ".mgtop c4"],
        params=[{"name": "game", "type": "str", "required": False, "desc": "One of ttt, c4, bomb, bj."}],
        note="Draw-safe: draws count but don't break best streaks — they do reset current ones.",
    )
    async def mgtop(self, ctx: commands.Context, game: str = "ttt"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        game = game.lower()
        if game not in GAMES_WITH_LB:
            return await ctx.send("-# pick from `ttt c4 bomb bj`")
        store = self.data.get("games", {}).get(game)
        if not store or not store.get("users"):
            return await ctx.send(f"-# no {game} matches recorded yet.")
        casino_only = game == "bj" and not store["users"]
        if game == "bj":
            agg = self.data.get("casino", {}).get("_agg")
            if not agg or not (agg.get("w") or agg.get("l")):
                return await ctx.send("-# no hands played yet.")
            users_store = {}
            # aggregate remains anonymous until per-user tracking activates
            total = agg["w"] + agg["l"] + agg["p"]
            await ctx.send(
                f"-# house ledger \u00b7 {total} hands \u00b7 "
                f"{agg['w']} won / {agg['l']} lost / {agg['p']} pushed"
            )
            return
        raw_user_entries = store["users"].items()
        has_guild_members = any(ctx.guild.get_member(int(uid)) for uid, _ in raw_user_entries)
        if has_guild_members:
            filtered_users = [(uid, s) for uid, s in raw_user_entries if ctx.guild.get_member(int(uid))]
        else:
            filtered_users = list(raw_user_entries)
        rows = sorted(((int(uid), s["wins"]) for uid, s in filtered_users), key=lambda x: -x[1])

        if store.get("streaks"):
            if has_guild_members:
                filtered_streaks = [(uid, st) for uid, st in store["streaks"].items() if ctx.guild.get_member(int(uid))]
            else:
                filtered_streaks = list(store["streaks"].items())
            top_streak_user = max(filtered_streaks, key=lambda kv: kv[1]["best"]) if filtered_streaks else None
        else:
            top_streak_user = None

        subtitle = f"wins in {ctx.guild.name}"
        if top_streak_user:
            subtitle += f" \u00b7 longest streak: {self._player_name(int(top_streak_user[0]))} ({top_streak_user[1]['best']})"
        title_map = {
            "ttt": "Tic-Tac-Toe Ladder",
            "c4": "Connect Four Ladder",
            "bomb": "Bomb Squad Ladder",
            "bj": "Blackjack Ledger",
        }
        lb_title = title_map.get(game, f"{game.upper()} Ladder")
        from cogs.serverstats import LBPageView
        view = LBPageView(
            self.bot, ctx, rows,
            title=lb_title,
            subtitle=subtitle,
            unit=" wins",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(MiniGames(bot))
