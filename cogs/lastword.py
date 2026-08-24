"""
cogs/lastword.py — Last Word chain game
"""

import asyncio
import io
import logging
import random
import re
import string
import time
from pathlib import Path

import aiohttp
import discord
import numpy as np
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from utils import DATA_DIR, help_meta, load_json, save_json

log = logging.getLogger(__name__)

COG_META = {
    "category": "fun",
    "label": "Last Word",
    "desc": "Word-chain survival — last letter becomes next first, timer ticks, last standing wins.",
}

WORDS_PATH = Path(__file__).parent.parent / "assets/words_en.txt"
FONT_PATH = Path(__file__).parent.parent / "assets/BarberChop.otf"
STATS_FILE = f"{DATA_DIR}/lwstats.json"

COLOR_PRESETS = {
    "pink": ((255, 160, 190), (215, 38, 96)),
    "red": ((255, 100, 100), (180, 0, 30)),
    "purple": ((210, 140, 255), (110, 20, 180)),
    "blue": ((130, 200, 255), (20, 80, 220)),
    "cyan": ((150, 255, 240), (0, 160, 170)),
    "gold": ((255, 225, 130), (210, 130, 0)),
    "green": ((160, 255, 160), (30, 150, 50)),
    "sunset": ((255, 120, 80), (160, 20, 90)),
    "ocean": ((0, 210, 255), (10, 30, 90)),
    "neon": ((180, 255, 0), (0, 120, 60)),
    "violet": ((170, 120, 255), (60, 10, 110)),
    "peach": ((255, 180, 140), (220, 70, 60)),
    "mint": ((130, 255, 190), (10, 120, 110)),
    "amber": ((255, 190, 60), (180, 60, 0)),
    "rose": ((255, 130, 170), (130, 20, 70)),
    "midnight": ((120, 140, 220), (15, 20, 50)),
    "lavender": ((220, 180, 255), (90, 60, 150)),
}

# ── image helpers (ported from tiercard, nextcord → discord.py) ──

def center_crop_1to1(img: Image.Image) -> Image.Image:
    w, h = img.size
    if w == h:
        return img
    d = min(w, h)
    return img.crop(((w - d) // 2, (h - d) // 2, (w + d) // 2, (h + d) // 2))


def get_fitted_font(text: str, font_path: Path, max_width: int, initial_size: int = 90):
    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    size = initial_size
    # fallback chain: BarberChop → DejaVu → default
    candidates = []
    if font_path.exists():
        candidates.append(str(font_path))
    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    ]
    chosen = candidates[0] if candidates else None
    while size > 10:
        try:
            font = ImageFont.truetype(chosen, size) if chosen else ImageFont.load_default()
        except Exception:
            font = ImageFont.load_default()
        bbox = dummy.textbbox((0, 0), text, font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if w <= max_width:
            return font, w, h
        size -= 4
    try:
        font = ImageFont.truetype(chosen, 10) if chosen else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    bbox = dummy.textbbox((0, 0), text, font=font)
    return font, bbox[2] - bbox[0], bbox[3] - bbox[1]


def generate_gradient_card(base_img_bytes: bytes, title: str, name: str, preset_name: str = "pink") -> io.BytesIO:
    color_mid, color_bottom = COLOR_PRESETS.get(preset_name.lower(), COLOR_PRESETS["pink"])
    color_top_left = (255, 255, 255)
    raw_img = Image.open(io.BytesIO(base_img_bytes)).convert("RGBA")
    base_img = center_crop_1to1(raw_img)
    title_str = title.upper()
    name_str = name.upper()
    side_margin = int(base_img.width * 0.09)
    max_text_width = base_img.width - (side_margin * 2)
    font_title, w1, h1 = get_fitted_font(title_str, FONT_PATH, max_text_width, initial_size=90)
    font_name, w2, h2 = get_fitted_font(name_str, FONT_PATH, max_text_width, initial_size=90)
    padding_x = side_margin
    padding_y = 40
    max_w = max(w1, w2)
    overlap_offset = -10
    total_text_h = h1 + h2 - overlap_offset
    width = int(max_w + padding_x * 2)
    height = int(total_text_h + padding_y * 2)
    top_y = padding_y + (h1 // 2)
    bottom_y = top_y + (h1 // 2) + (h2 // 2) - overlap_offset
    x_grid, y_grid = np.meshgrid(np.linspace(0, 1, width), np.linspace(0, 1, height))
    raw_diag = (x_grid + y_grid) / 2.0
    gamma = 2.2
    diag_ratio = np.power(raw_diag, gamma)
    diag_ratio = np.clip(diag_ratio, 0.0, 1.0)[:, :, None]
    c_top = np.array(color_top_left, dtype=np.float32)
    c_mid = np.array(color_mid, dtype=np.float32)
    c_bot = np.array(color_bottom, dtype=np.float32)
    gradient_rgb = np.zeros((height, width, 3), dtype=np.float32)
    mask_upper = diag_ratio < 0.35
    r_upper = diag_ratio / 0.35
    gradient_rgb += mask_upper * ((1 - r_upper) * c_top + r_upper * c_mid)
    mask_lower = diag_ratio >= 0.35
    r_lower = np.clip((diag_ratio - 0.35) / 0.65, 0.0, 1.0)
    gradient_rgb += mask_lower * ((1 - r_lower) * c_mid + r_lower * c_bot)
    gradient_img = Image.fromarray(gradient_rgb.astype(np.uint8), mode="RGB")
    title_mask = Image.new("L", (width, height), 0)
    draw_tmask = ImageDraw.Draw(title_mask)
    draw_tmask.text((width // 2, top_y), title_str, font=font_title, fill=255, anchor="mm")
    gradient_img.putalpha(title_mask)
    name_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_name = ImageDraw.Draw(name_layer)
    draw_name.text((width // 2, bottom_y), name_str, font=font_name, fill=(250, 245, 250, 255), anchor="mm")
    shadow_mask = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_shadow = ImageDraw.Draw(shadow_mask)
    draw_shadow.text((width // 2, top_y), title_str, font=font_title, fill=(0, 0, 0, 240), anchor="mm", stroke_width=5, stroke_fill=(0, 0, 0, 255))
    draw_shadow.text((width // 2, bottom_y), name_str, font=font_name, fill=(0, 0, 0, 240), anchor="mm", stroke_width=5, stroke_fill=(0, 0, 0, 255))
    shadow_layer = shadow_mask.filter(ImageFilter.GaussianBlur(radius=5))
    pos_x = (base_img.width - width) // 2
    pos_y = base_img.height - height - int(base_img.height * 0.05)
    base_img.alpha_composite(shadow_layer, (pos_x, pos_y + 5))
    base_img.alpha_composite(gradient_img, (pos_x, pos_y))
    base_img.alpha_composite(name_layer, (pos_x, pos_y))
    buffer = io.BytesIO()
    base_img.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


# ── helpers ──

def _clean_word(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.strip().lower())


def _lives_str(n: int, total: int = 3) -> str:
    return "♥ " * n + "♡ " * (total - n)


TITLE_LADDER = [
    (0, "ROOKIE"),
    (3, "WORDSMITH"),
    (8, "SLAYER"),
    (15, "LEXICON LORD"),
    (25, "LAST WORD LEGEND"),
]


def _title_for(streak: int, duration_s: float) -> str:
    score = streak + int(duration_s / 60)
    title = TITLE_LADDER[0][1]
    for thresh, name in TITLE_LADDER:
        if score >= thresh:
            title = name
    return title


# ── Player ──

class Player:
    def __init__(self, user: discord.abc.User):
        self.user = user
        self.name = user.display_name
        self.id = user.id
        self.lifes = 3
        self.penalty = 0
        self.passes = 1

    async def remove_life(self, channel: discord.TextChannel) -> bool:
        self.lifes -= 1
        if self.lifes <= 0:
            await channel.send(f"**{self.name}** — out of the game.")
            return True
        await channel.send(f"**{self.name}** lost a life. {_lives_str(self.lifes)}")
        return False

    async def add_penalty(self, channel: discord.TextChannel) -> bool:
        self.penalty += 1
        if self.penalty >= 3:
            self.penalty = 0
            return await self.remove_life(channel)
        return False


# ── Views ──

class JoinGameView(discord.ui.View):
    def __init__(self, cog, channel: discord.TextChannel):
        super().__init__(timeout=60)
        self.cog = cog
        self.channel = channel

    async def on_timeout(self):
        if not self.cog._lobby_players.get(self.channel.id):
            try:
                await self.channel.send("-# No players joined. Game canceled.")
            except Exception:
                pass
            self.cog._lobbies.pop(self.channel.id, None)
            return
        # auto-start with current lobby
        await self.cog._start_from_lobby(self.channel.id)

    @discord.ui.button(label="Join Game", style=discord.ButtonStyle.gray, emoji="♥")
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        cid = self.channel.id
        players = self.cog._lobby_players.setdefault(cid, [])
        if any(p.id == interaction.user.id for p in players):
            await interaction.response.send_message("You are already in the game.", ephemeral=True)
            return
        if len(players) >= 10:
            await interaction.response.send_message("Lobby is full (10 max).", ephemeral=True)
            return
        players.append(Player(interaction.user))
        await interaction.response.send_message("You joined.", ephemeral=True)
        # update lobby embed count
        try:
            await self.cog._update_lobby_embed(cid)
        except Exception:
            pass


class LobbyView(discord.ui.View):
    def __init__(self, cog, channel: discord.TextChannel):
        super().__init__(timeout=90)
        self.cog = cog
        self.channel = channel
        # host config defaults
        self.lives = 3
        self.strikes = 3
        self.timer = 30
        self.passes = 1

    async def on_timeout(self):
        self.cog._lobbies.pop(self.channel.id, None)
        self.cog._lobby_players.pop(self.channel.id, None)

    def _make_embed(self):
        count = len(self.cog._lobby_players.get(self.channel.id, []))
        desc = (
            f"Players: **{count}/10**\n"
            f"—\n"
            f"Lives: **{self.lives}**  ·  Strikes: **{self.strikes}**\n"
            f"Timer: **{self.timer}s**  ·  Passes: **{self.passes}**\n"
            f"—\n"
            f"Host: use menus to tweak, **Join** to enter, **Start** when ready."
        )
        return discord.Embed(title="Last Word — Lobby", description=desc, color=0x121516)

    @discord.ui.select(
        placeholder="Lives",
        options=[
            discord.SelectOption(label="1 life", value="1"),
            discord.SelectOption(label="2 lives", value="2"),
            discord.SelectOption(label="3 lives", value="3", default=True),
            discord.SelectOption(label="5 lives", value="5"),
        ],
    )
    async def lives_sel(self, interaction: discord.Interaction, select: discord.ui.Select):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("Only the host can change settings.", ephemeral=True)
            return
        self.lives = int(select.values[0])
        await interaction.response.edit_message(embed=self._make_embed(), view=self)

    @discord.ui.select(
        placeholder="Strikes per life",
        options=[
            discord.SelectOption(label="2 strikes", value="2"),
            discord.SelectOption(label="3 strikes", value="3", default=True),
            discord.SelectOption(label="4 strikes", value="4"),
        ],
    )
    async def strikes_sel(self, interaction: discord.Interaction, select: discord.ui.Select):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("Only the host can change settings.", ephemeral=True)
            return
        self.strikes = int(select.values[0])
        await interaction.response.edit_message(embed=self._make_embed(), view=self)

    @discord.ui.select(
        placeholder="Timer",
        options=[
            discord.SelectOption(label="15s", value="15"),
            discord.SelectOption(label="30s", value="30", default=True),
            discord.SelectOption(label="45s", value="45"),
            discord.SelectOption(label="60s", value="60"),
        ],
    )
    async def timer_sel(self, interaction: discord.Interaction, select: discord.ui.Select):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("Only the host can change settings.", ephemeral=True)
            return
        self.timer = int(select.values[0])
        await interaction.response.edit_message(embed=self._make_embed(), view=self)

    @discord.ui.button(label="Join", style=discord.ButtonStyle.gray, emoji="♥")
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        cid = self.channel.id
        players = self.cog._lobby_players.setdefault(cid, [])
        if any(p.id == interaction.user.id for p in players):
            await interaction.response.send_message("Already joined.", ephemeral=True)
            return
        if len(players) >= 10:
            await interaction.response.send_message("Lobby full.", ephemeral=True)
            return
        players.append(Player(interaction.user))
        await interaction.response.send_message("Joined.", ephemeral=True)
        try:
            await self.cog._update_lobby_embed(cid)
        except Exception:
            pass

    @discord.ui.button(label="Start", style=discord.ButtonStyle.green)
    async def start_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("Only the host can start.", ephemeral=True)
            return
        players = self.cog._lobby_players.get(self.channel.id, [])
        if len(players) < 2:
            await interaction.response.send_message("Need at least 2 players.", ephemeral=True)
            return
        await interaction.response.defer()
        self.stop()
        await self.cog._start_from_lobby(self.channel.id)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.red)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("Only the host can cancel.", ephemeral=True)
            return
        self.cog._lobbies.pop(self.channel.id, None)
        self.cog._lobby_players.pop(self.channel.id, None)
        self.cog._lobby_host.pop(self.channel.id, None)
        await interaction.response.edit_message(content="Game canceled.", embed=None, view=None)
        self.stop()


class LetterSelectView(discord.ui.View):
    def __init__(self, options: list[str], author_id: int):
        super().__init__(timeout=15)
        self.selected_letter: str | None = None
        self.author_id = author_id
        for letter in options:
            btn = discord.ui.Button(label=letter, style=discord.ButtonStyle.secondary, custom_id=f"letter_{letter}")
            btn.callback = self._make_cb(letter)
            self.add_item(btn)

    def _make_cb(self, letter: str):
        async def cb(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                await interaction.response.send_message("Not your choice.", ephemeral=True)
                return
            self.selected_letter = letter
            for c in self.children:
                if isinstance(c, discord.ui.Button):
                    c.disabled = True
            await interaction.response.edit_message(content=f"Selected: **{self.selected_letter}**", view=self)
            self.stop()
        return cb


# ── Cog ──

class LastWord(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # channel_id -> GameState
        self._games: dict[int, dict] = {}
        # lobby state
        self._lobbies: dict[int, LobbyView] = {}
        self._lobby_players: dict[int, list[Player]] = {}
        self._lobby_host: dict[int, int] = {}
        self._lobby_msg: dict[int, discord.Message] = {}
        try:
            self.word_set = set(WORDS_PATH.read_text(encoding="utf-8").splitlines())
        except FileNotFoundError:
            self.word_set = set()
            log.warning("words file not found: %s", WORDS_PATH)

    # ── helpers ──

    def _get_game(self, channel_id: int) -> dict | None:
        return self._games.get(channel_id)

    async def _update_lobby_embed(self, channel_id: int):
        view = self._lobbies.get(channel_id)
        msg = self._lobby_msg.get(channel_id)
        if view and msg:
            try:
                await msg.edit(embed=view._make_embed(), view=view)
            except Exception:
                pass

    async def _start_from_lobby(self, channel_id: int):
        view = self._lobbies.pop(channel_id, None)
        players = self._lobby_players.pop(channel_id, [])
        host_id = self._lobby_host.pop(channel_id, None)
        msg = self._lobby_msg.pop(channel_id, None)
        if view:
            view.stop()
        if len(players) < 2:
            ch = self.bot.get_channel(channel_id)
            if ch:
                await ch.send("-# Not enough players.")
            return
        # apply lobby config to players
        lives = view.lives if view else 3
        for p in players:
            p.lifes = lives
            p.passes = view.passes if view else 1
        # store game
        ch = self.bot.get_channel(channel_id)
        if not ch:
            return
        # disable lobby view
        if msg:
            try:
                await msg.edit(view=None)
            except Exception:
                pass
        # letter selection by host (or first player if host left)
        chooser_id = host_id if any(p.id == host_id for p in players) else players[0].id
        letter = await self._get_first_letter(ch, chooser_id)
        if not letter:
            await ch.send("Game canceled — no starting letter.")
            return
        self._games[channel_id] = {
            "players": players,
            "order": {i: p for i, p in enumerate(players)},
            "idx": 0,
            "letter": letter.lower(),
            "used": set(),
            "board_msg": None,
            "timer_task": None,
            "timer": view.timer if view else 30,
            "strikes_per_life": view.strikes if view else 3,
            "total_lives": lives,
            "start_ts": time.time(),
            "clean_streak": 0,
            "best_streak": 0,
            "longest_word": "",
            "achievements": set(),
        }
        g = self._games[channel_id]
        g["current"] = g["order"][0]
        await ch.send(f"Game starting! First up: **{g['current'].name}** — word starting with **{letter.upper()}**")
        await self._update_board(channel_id)
        self._reset_timer(channel_id)

    async def _get_first_letter(self, ctx, author_id: int) -> str | None:
        opts = random.sample(string.ascii_uppercase, 3)
        view = LetterSelectView(options=opts, author_id=author_id)
        try:
            m = await ctx.send("Choose a starting letter:", view=view)
        except Exception:
            return None
        await view.wait()
        if view.selected_letter is None:
            for c in view.children:
                if isinstance(c, discord.ui.Button):
                    c.disabled = True
            try:
                await m.edit(content="Time ran out. No letter selected.", view=view)
            except Exception:
                pass
            return None
        return view.selected_letter

    def _validate(self, channel_id: int, word: str) -> tuple[bool, str]:
        clean = _clean_word(word)
        if not clean:
            return False, "empty"
        g = self._games.get(channel_id)
        if not g:
            return False, "no game"
        if len(clean) < 3:
            return False, "too short (min 3)"
        if clean in g["used"]:
            return False, "already used"
        if not clean.startswith(g["letter"]):
            return False, f"must start with {g['letter'].upper()}"
        if clean not in self.word_set:
            return False, "not in dictionary — try `.lwcheck {}`".format(clean)
        return True, ""

    def _next_player(self, channel_id: int):
        g = self._games[channel_id]
        g["idx"] = (g["idx"] + 1) % len(g["order"])
        g["current"] = g["order"][g["idx"]]

    def _reset_timer(self, channel_id: int):
        g = self._games.get(channel_id)
        if not g:
            return
        if g.get("timer_task"):
            g["timer_task"].cancel()
        # sudden death: halve timer when 2 remain
        secs = g["timer"] // 2 if len(g["order"]) == 2 else g["timer"]
        g["timer_task"] = asyncio.create_task(self._timer_expired(channel_id, secs))

    async def _timer_expired(self, channel_id: int, secs: int):
        try:
            await asyncio.sleep(secs)
        except asyncio.CancelledError:
            return
        g = self._games.get(channel_id)
        if not g:
            return
        ch = self.bot.get_channel(channel_id)
        if not ch:
            self._games.pop(channel_id, None)
            return
        player = g["current"]
        await ch.send(f"Time's up — **{player.name}** didn't answer in {secs}s.")
        eliminated = await player.remove_life(ch)
        if eliminated:
            await self._eliminate(channel_id, player, ch)
            if channel_id not in self._games:
                return
        # next turn, same letter (no word was played)
        g = self._games.get(channel_id)
        if g:
            self._next_player(channel_id)
            await self._update_board(channel_id)
            self._reset_timer(channel_id)

    async def _eliminate(self, channel_id: int, player: Player, ch: discord.TextChannel):
        g = self._games.get(channel_id)
        if not g:
            return
        try:
            # remove from players list and reindex
            g["players"].remove(player)
        except ValueError:
            pass
        if len(g["players"]) <= 1:
            if len(g["players"]) == 1:
                winner = g["players"][0]
                duration = int(time.time() - g["start_ts"])
                title = _title_for(g["best_streak"], duration)
                await ch.send(f"**{winner.name}** wins — {title}!  Game lasted {duration // 60}m {duration % 60}s")
                await self._award_winner_card(ch, winner, title, g)
                self._save_stats(winner, g)
            else:
                await ch.send("Game over — no one remains.")
            # cleanup
            if g.get("timer_task"):
                g["timer_task"].cancel()
            self._games.pop(channel_id, None)
            return
        # reindex order
        g["order"] = {i: p for i, p in enumerate(g["players"])}
        g["idx"] %= len(g["order"])
        g["current"] = g["order"][g["idx"]]

    def _save_stats(self, winner: Player, g: dict):
        try:
            data = load_json(STATS_FILE) or {}
            uid = str(winner.id)
            rec = data.get(uid, {"wins": 0, "games": 0, "best_streak": 0, "longest_word": ""})
            rec["wins"] = rec.get("wins", 0) + 1
            rec["games"] = rec.get("games", 0) + 1
            rec["best_streak"] = max(rec.get("best_streak", 0), g.get("best_streak", 0))
            if len(g.get("longest_word", "")) > len(rec.get("longest_word", "")):
                rec["longest_word"] = g["longest_word"]
            data[uid] = rec
            save_json(STATS_FILE, data)
        except Exception:
            log.exception("failed to save lw stats")

    async def _award_winner_card(self, ch: discord.TextChannel, winner: Player, title: str, g: dict):
        try:
            url = winner.user.display_avatar.url
            async with aiohttp.ClientSession() as sess:
                async with sess.get(url) as resp:
                    if resp.status != 200:
                        return
                    img_bytes = await resp.read()
            # run blocking PIL work off the loop
            preset = random.choice(list(COLOR_PRESETS.keys()))
            buf = await self.bot.loop.run_in_executor(None, generate_gradient_card, img_bytes, title, winner.name, preset)
            await ch.send(file=discord.File(fp=buf, filename="winner.png"))
        except Exception:
            log.exception("winner card failed")

    async def _update_board(self, channel_id: int):
        g = self._games.get(channel_id)
        if not g:
            return
        ch = self.bot.get_channel(channel_id)
        if not ch:
            return
        # build board text — minimal, clean
        players_line = "  ".join(f"{p.name} {_lives_str(p.lifes, g['total_lives'])}" for p in g["order"].values())
        timer_line = f"Letter: **{g['letter'].upper()}**  ·  Timer: **{g['timer'] // 2 if len(g['order']) == 2 else g['timer']}s**"
        cur = g["current"]
        content = f"{timer_line}\n{players_line}\n—\n**{cur.name}** your turn."
        # try edit existing board, else send new
        try:
            if g.get("board_msg"):
                await g["board_msg"].edit(content=content)
            else:
                g["board_msg"] = await ch.send(content)
        except Exception:
            try:
                g["board_msg"] = await ch.send(content)
            except Exception:
                pass

    # ── commands ──

    @commands.command(name="lastword", aliases=["lw"])
    @help_meta(
        usage="`.lw`",
        desc="Starts a Last Word lobby — host picks lives/strikes/timer, players join, winner gets a card.",
        section="Fun",
        examples=[".lw"],
        params=[],
    )
    async def lastword(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("-# guild only.")
            return
        if ctx.channel.id in self._games:
            await ctx.send("A game is already active in this channel.")
            return
        if ctx.channel.id in self._lobbies:
            await ctx.send("A lobby is already open in this channel.")
            return
        view = LobbyView(self, ctx.channel)
        self._lobbies[ctx.channel.id] = view
        self._lobby_players[ctx.channel.id] = []
        self._lobby_host[ctx.channel.id] = ctx.author.id
        embed = view._make_embed()
        msg = await ctx.send(embed=embed, view=view)
        self._lobby_msg[ctx.channel.id] = msg

    @commands.command(name="lwstop")
    @help_meta(
        usage="`.lwstop`",
        desc="Stops the active Last Word game in this channel (host/whitelist).",
        section="Fun",
        examples=[".lwstop"],
        params=[],
    )
    async def lwstop(self, ctx: commands.Context):
        g = self._games.get(ctx.channel.id)
        if not g:
            # also allow canceling lobby
            if ctx.channel.id in self._lobbies:
                self._lobbies.pop(ctx.channel.id, None)
                self._lobby_players.pop(ctx.channel.id, None)
                self._lobby_host.pop(ctx.channel.id, None)
                await ctx.send("Lobby canceled.")
                return
            await ctx.send("No game in this channel.")
            return
        # only host or whitelisted/owner can stop — simple check: host is first player
        host_id = g["players"][0].id if g["players"] else None
        from utils import is_owner_or_creator

        if ctx.author.id != host_id and not is_owner_or_creator(ctx):
            # also allow anyone whitelisted
            from utils import load_json, CONFIG_FILE

            cfg = load_json(CONFIG_FILE).get(str(ctx.guild.id), {}) if ctx.guild else {}
            wl = {str(x) for x in cfg.get("whitelist", [])}
            if str(ctx.author.id) not in wl:
                await ctx.send("Only the host can stop this game.")
                return
        if g.get("timer_task"):
            g["timer_task"].cancel()
        self._games.pop(ctx.channel.id, None)
        await ctx.send("Game stopped.")

    @commands.command(name="lwcheck")
    @help_meta(
        usage="`.lwcheck <word>`",
        desc="Checks if a word is valid for Last Word (dictionary + length).",
        section="Fun",
        examples=[".lwcheck apple"],
        params=[{"name": "word", "type": "str", "required": True, "desc": "Word to check."}],
    )
    async def lwcheck(self, ctx: commands.Context, *, word: str = ""):
        w = _clean_word(word)
        if not w:
            await ctx.send("Give me a word to check.")
            return
        if len(w) < 3:
            await ctx.send(f"`{w}` — too short (min 3).")
            return
        if w in self.word_set:
            await ctx.send(f"`{w}` — valid.")
        else:
            await ctx.send(f"`{w}` — not in dictionary.")

    @commands.command(name="lwstats")
    @help_meta(
        usage="`.lwstats [@user]`",
        desc="Shows Last Word stats — wins, games, best streak, longest word.",
        section="Fun",
        examples=[".lwstats", ".lwstats @someone"],
        params=[{"name": "user", "type": "user", "required": False, "desc": "User to check."}],
    )
    async def lwstats(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        data = load_json(STATS_FILE) or {}
        rec = data.get(str(target.id))
        if not rec:
            await ctx.send(f"No stats for **{target.display_name}** yet.")
            return
        embed = discord.Embed(title=f"{target.display_name} — Last Word", color=0x121516)
        embed.add_field(name="Wins", value=str(rec.get("wins", 0)))
        embed.add_field(name="Games", value=str(rec.get("games", 0)))
        embed.add_field(name="Best streak", value=str(rec.get("best_streak", 0)))
        lw = rec.get("longest_word", "")
        if lw:
            embed.add_field(name="Longest word", value=lw)
        await ctx.send(embed=embed)

    # ── game input ──

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        g = self._games.get(message.channel.id)
        if not g:
            return
        # ignore commands
        if message.content.startswith("."):
            return
        if message.author.id != g["current"].id:
            return
        content = message.content.strip()
        # pass handling
        if content.lower() in ("pass", "skip") and g["current"].passes > 0:
            g["current"].passes -= 1
            try:
                await message.add_reaction("✓")
            except Exception:
                pass
            await message.channel.send(f"**{g['current'].name}** passed. Passes left: {g['current'].passes}")
            self._next_player(message.channel.id)
            await self._update_board(message.channel.id)
            self._reset_timer(message.channel.id)
            return
        ok, reason = self._validate(message.channel.id, content)
        if ok:
            try:
                await message.add_reaction("✓")
            except Exception:
                pass
            clean = _clean_word(content)
            g["used"].add(clean)
            # track longest
            if len(clean) > len(g.get("longest_word", "")):
                g["longest_word"] = clean
            g["clean_streak"] = g.get("clean_streak", 0) + 1
            g["best_streak"] = max(g.get("best_streak", 0), g["clean_streak"])
            # next letter = last letter of the played word
            g["letter"] = clean[-1]
            self._next_player(message.channel.id)
            await self._update_board(message.channel.id)
            self._reset_timer(message.channel.id)
        else:
            try:
                await message.add_reaction("✗")
            except Exception:
                pass
            # penalty
            g["clean_streak"] = 0
            is_elim = await g["current"].add_penalty(message.channel)
            if is_elim:
                await self._eliminate(message.channel.id, g["current"], message.channel)
                if message.channel.id not in self._games:
                    return
            # stay on same player's turn (unless eliminated, _eliminate already advanced)
            if message.channel.id in self._games:
                # if not eliminated, same player retries
                await message.channel.send(f"Still **{g['current'].name}**'s turn — **{g['letter'].upper()}** · {reason}")
                await self._update_board(message.channel.id)
                self._reset_timer(message.channel.id)


async def setup(bot: commands.Bot):
    await bot.add_cog(LastWord(bot))
