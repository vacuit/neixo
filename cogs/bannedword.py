"""
cogs/bannedword.py — Last Word chain game
"""
import discord
from discord.ext import commands
import re
import asyncio
import random

COG_META = {
    "category": "minigames",
    "label": "Mini-Games",
    "desc": "BZZT! GOTCHA!.",
}


class JoinView(discord.ui.View):
    def __init__(self, game_channel_id):
        super().__init__(timeout=180)
        self.game_channel_id = game_channel_id

    @discord.ui.button(label="Join Game", style=discord.ButtonStyle.green, emoji="🎮")
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog = interaction.client.get_cog("BannedWordGame")
        if not cog:
            await interaction.response.send_message("Game is currently unavailable.", ephemeral=True)
            return

        game = cog.active_games.get(self.game_channel_id)
        if not game or game["state"] != "lobby":
            await interaction.response.send_message("No active lobby found or game has already started.", ephemeral=True)
            return

        if interaction.user.id in game["players"]:
            await interaction.response.send_message("You have already joined the game.", ephemeral=True)
            return

        try:
            await interaction.user.create_dm()
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ **Cannot join** Your DMS are closed. Please enable DMs from server members.",
                ephemeral=True
            )
            return

        game["players"].append(interaction.user.id)
        await interaction.response.send_message(f"✅ {interaction.user.mention} has joined the game ({len(game['players'])} players)", ephemeral=True)

        embed = interaction.message.embeds[0]
        players_list = [f"<@{uid}>" for uid in game["players"]]
        embed.set_field_at(0, name="Players Joined", value="\n".join(players_list) if players_list else "None yet", inline=False)
        await interaction.message.edit(embed=embed)


class WordModal(discord.ui.Modal, title="Choose Banned Word"):
    def __init__(self, target_user: discord.User, game_channel_id: int, cog_instance):
        super().__init__()
        self.target_user = target_user
        self.game_channel_id = game_channel_id
        self.cog = cog_instance

    word_input = discord.ui.TextInput(
        label="Banned Word",
        placeholder="Type the word this user cannot say...",
        min_length=1,
        max_length=50,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        game = self.cog.active_games.get(self.game_channel_id)
        if not game:
            await interaction.response.send_message("This game session no longer exists.", ephemeral=True)
            return

        # Clean and store lowercase word
        chosen_word = self.word_input.value.strip().lower()
        game["words"][self.target_user.id] = chosen_word

        await interaction.response.send_message(f"✅ Successfully assigned **`{chosen_word}`** as the banned word for {self.target_user.mention}.", ephemeral=True)
        print(f"[DEBUG] Assigned word '{chosen_word}' to target user ID: {self.target_user.id}. Total words set: {len(game['words'])}/{len(game['players'])}")

        # Check if all players have submitted their words
        if len(game["words"]) == len(game["players"]):
            game["state"] = "playing"
            channel = interaction.client.get_channel(self.game_channel_id)
            if channel:
                await channel.send("**All banned words have been chosen. The Game is Starting.**\nType normally in this channel, but watch out—if you say your banned word, you're out.")
            # print(f"[DEBUG] All words submitted. Game state changed to 'playing' for channel {self.game_channel_id}.")


class OpenModalView(discord.ui.View):
    def __init__(self, target_user, channel_id, cog_instance):
        super().__init__(timeout=None)
        self.target_user = target_user
        self.channel_id = channel_id
        self.cog = cog_instance

    @discord.ui.button(label="Choose Banned Word", style=discord.ButtonStyle.primary)
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(WordModal(self.target_user, self.channel_id, self.cog))


class BannedWordGame(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_games = {}

    @commands.command(name="bannedword")
    async def start_banned_word(self, ctx):
        if ctx.channel.id in self.active_games:
            await ctx.send("A game is already running or setting up in this channel.")
            return

        self.active_games[ctx.channel.id] = {
            "state": "lobby",
            "players": [],
            "pairs": [],
            "words": {},
            "eliminated": set()
        }

        embed = discord.Embed(
            title="Banned Word Game",
            description="**How the game works:**\n Im too lazy to explain please just figure it out urself. \n You have 30 seconds left to join the game",

            color=discord.Color.red()
        )
        embed.set_footer(text="Click the button below to join the game.\n⚠️ Important: You must have DMs enabled with this bot.",)
        embed.add_field(name="Players Joined", value="None yet", inline=False)

        view = JoinView(ctx.channel.id)
        await ctx.send(embed=embed, view=view)

        await asyncio.sleep(30)

        game = self.active_games.get(ctx.channel.id)
        if not game or game["state"] != "lobby":
            return

        if len(game["players"]) < 2:
            await ctx.send("Not enough players joined to start the game (minimum 2 required). Game cancelled.", delete_after=30)
            self.active_games.pop(ctx.channel.id, None)
            return

        game["state"] = "choosing"
        players = game["players"]

        random.shuffle(players)
        pairs = []
        for i in range(len(players)):
            giver = players[i]
            receiver = players[(i + 1) % len(players)]
            pairs.append((giver, receiver))

        game["pairs"] = pairs

        await ctx.send(f"Game Starting. \n{len(players)} players registered. \n-# Sending DM forms...")

        for giver_id, receiver_id in pairs:
            giver = self.bot.get_user(giver_id)
            receiver = self.bot.get_user(receiver_id)
            if giver and receiver:
                try:
                    dm_channel = await giver.create_dm()
                    await dm_channel.send(
                        f"Choose a banned word for **{receiver.name}**:\n-# Note: signs are not supported right now.eg.($, ?, %)",
                        view=OpenModalView(receiver, ctx.channel.id, self)
                    )
                except discord.Forbidden:
                    await ctx.send(f"❌ Could not send DM to <@{giver_id}>.")

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot:
            return

        game = self.active_games.get(message.channel.id)
        if not game or game["state"] != "playing":
            return

        author_id = message.author.id
        if author_id not in game["players"] or author_id in game["eliminated"]:
            return

        banned_word = game["words"].get(author_id)
        if not banned_word:
            # print(f"[DEBUG] No banned word found for user ID {author_id} in active game words dictionary: {game['words']}")
            return

        # print(f"[DEBUG] Checking message from {message.author.name} (ID: {author_id}): '{message.content}' against banned word: '{banned_word}'")

        # Convert incoming message content to lowercase for robust matching
        content_lower = message.content.lower()
        pattern = rf"\b{re.escape(banned_word)}\b"

        if re.search(pattern, content_lower, re.IGNORECASE):
            game["eliminated"].add(author_id)
            game_out_embed = discord.Embed(
                title="BZZT.",
                description=f"{message.author.mention} you just said your banned word **{banned_word}**",
                color=discord.Color.red()
            )
            game_out_embed.set_footer(text="and you are out of the game.")
            game_out_embed.set_image(url="https://64.media.tumblr.com/911c589d5ddd9c92fcfab7985108984b/87ad6f3ccb0d4044-c7/s1280x1920/9072e9bcc8a6eacb4b25a11bcd25165b221672d2.png")
            await message.channel.send(
                embed=game_out_embed
            )

            active_players = [pid for pid in game["players"] if pid not in game["eliminated"]]

            if len(active_players) == 1:
                winner = self.bot.get_user(active_players[0])
                winner_mention = winner.mention if winner else "Someone"
                await message.channel.send(f"**Game Over.** {winner_mention} won the game.")
                self.active_games.pop(message.channel.id, None)
            elif len(active_players) == 0:
                await message.channel.send("🏁 **Game Over** Everyone was eliminated.")
                self.active_games.pop(message.channel.id, None)

async def setup(bot):
    await bot.add_cog(BannedWordGame(bot))
