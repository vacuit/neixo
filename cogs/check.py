import asyncio
import time

import aiohttp
import discord
from discord.ext import commands

from utils import get_embed_color, help_meta

COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "API status checks and utilities.",
}


class Check(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession()

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    @commands.command(name="anilist", aliases=["check"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.anilist`  ·  `.check`",
        desc="checks operational status, latency, and rate limits of the anilist graphql api",
        section="Utility",
        perm_tier="public",
        examples=[".anilist", ".check"],
        params=[],
        note="performs live introspection request against graphql.anilist.co.",
    )
    async def anilist(self, ctx: commands.Context):
        """Check AniList API status."""
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession()
        url = "https://graphql.anilist.co"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        # Minimal introspection query — always works, no auth needed, no custom UA.
        payload = {
            "query": "{ __typename }"
        }

        color = get_embed_color(ctx.guild.id if ctx.guild else None)
        embed = discord.Embed(color=color)
        embed.set_author(
            name="anilist api status",
            icon_url="https://anilist.co/img/icons/android-chrome-512x512.png",
        )

        start = time.perf_counter()
        try:
            async with self.session.post(
                url,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                latency = round((time.perf_counter() - start) * 1000)
                rl_remaining = resp.headers.get("X-RateLimit-Remaining")
                rl_limit = resp.headers.get("X-RateLimit-Limit")

                if resp.status == 200:
                    try:
                        data = await resp.json()
                    except Exception:
                        data = None

                    has_data = isinstance(data, dict) and data.get("data")
                    has_errors = isinstance(data, dict) and bool(data.get("errors"))

                    if has_data and not has_errors:
                        embed.add_field(name="status", value="● online", inline=True)
                        embed.add_field(name="latency", value=f"{latency}ms", inline=True)
                    elif has_errors:
                        first_err = data["errors"][0].get("message", "unknown error")
                        embed.add_field(name="status", value="◐ degraded", inline=True)
                        embed.add_field(name="latency", value=f"{latency}ms", inline=True)
                        embed.add_field(
                            name="graphql error", value=str(first_err)[:200].lower(), inline=False
                        )
                    else:
                        embed.add_field(name="status", value="◐ degraded", inline=True)
                        embed.add_field(name="latency", value=f"{latency}ms", inline=True)

                elif resp.status == 429:
                    retry_after = resp.headers.get("Retry-After", "n/a")
                    # Retry-After may be seconds or HTTP-date; only append "s" for numeric
                    retry_display = f"{retry_after}s" if str(retry_after).isdigit() else str(retry_after)
                    embed.add_field(name="status", value="◐ rate limited", inline=True)
                    embed.add_field(name="latency", value=f"{latency}ms", inline=True)
                    embed.add_field(
                        name="retry after", value=retry_display, inline=True
                    )

                elif resp.status in (500, 502, 503, 504):
                    embed.add_field(name="status", value="○ offline", inline=True)
                    embed.add_field(name="code", value=f"http {resp.status}", inline=True)
                    embed.add_field(name="latency", value=f"{latency}ms", inline=True)

                elif resp.status in (400, 422):
                    # Server is up but rejected the query — count as degraded
                    embed.add_field(name="status", value="◐ degraded", inline=True)
                    embed.add_field(name="code", value=f"http {resp.status}", inline=True)
                    embed.add_field(name="latency", value=f"{latency}ms", inline=True)

                else:
                    embed.add_field(name="status", value="◐ unknown", inline=True)
                    embed.add_field(name="code", value=f"http {resp.status}", inline=True)
                    embed.add_field(name="latency", value=f"{latency}ms", inline=True)

                if rl_remaining and rl_limit:
                    embed.set_footer(text=f"rate limit: {rl_remaining}/{rl_limit}")

        except asyncio.TimeoutError:
            embed.add_field(name="status", value="○ offline", inline=True)
            embed.add_field(name="error", value="request timed out (>10s)", inline=True)

        except aiohttp.ClientConnectorError:
            embed.add_field(name="status", value="○ offline", inline=True)
            embed.add_field(name="error", value="connection failed", inline=True)

        except Exception:
            embed.add_field(name="status", value="○ error", inline=True)
            embed.add_field(name="error", value="request failed", inline=True)

        await ctx.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Check(bot))
