#!/usr/bin/env python3
import os
import sys
import json
import asyncio
from unittest.mock import MagicMock

# Mock missing modules to allow offline cog loading without external dependencies
_mock_modules = [
    "spotify_scraper", "ddgs", "syncedlyrics", "wavelink",
    "fastapi", "fastapi.responses", "uvicorn", "bs4", "beautifulsoup4",
]
for module_name in _mock_modules:
    if module_name not in sys.modules:
        sys.modules[module_name] = MagicMock()

# Mock environment token before importing neixo
os.environ.setdefault("DISCORD_TOKEN", "mock_token")

# Add current path to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))

import discord
from discord.ext import commands
from neixo import bot, load_cogs
from utils import get_help_meta

_CAT_ICONS = {
    "music": "♪",
    "theme": "★",
    "admin": "◆",
    "moderation": "⚔",
    "fun": "♢",
    "minigames": "◈",
    "profile": "●",
    "utility": "■",
    "miscellaneous": "▪",
    "misc": "▪",
    "help": "✦",
    "setup": "⚙",
    "support": "♥",
    "server": "▼",
    "ai": "✦",
    "image": "✦",
    "media": "○",
    "vanity": "◆",
    "reminders": "●",
    "reactions": "♥",
    "confessions": "✎",
    "check": "✓",
    "serverstats": "▧",
    "funimage": "✦",
    "gifs": "○",
    "memory": "◈",
    "config": "⚙",
    "leveling": "▲",
    "staff": "★",
    "general": "☆",
}

_DEFAULT_CAT_DESCRIPTIONS = {
    "music": "High-fidelity audio streaming, queue management, and audio filters.",
    "ai": "AI assisted conversations, text generation, and direct messaging.",
    "profile": "User profile cards, avatars, banners, bot identity, and presence.",
    "admin": "Server administration, moderation, channel locks, and permission controls.",
    "theme": "Server aesthetics, custom embeds, colors, roles, and prefix configuration.",
    "utility": "Diagnostics, latency checks, reminders, translation, and server utilities.",
    "fun": "Actions, anime reactions, ship ratings, quotes, and social interactions.",
    "minigames": "Interactive multiplayer mini-games: Tic-Tac-Toe, Connect Four, Word Bomb, Blackjack, Last Word, and Counting.",
    "leveling": "Activity leveling, XP tracking, rank cards, and leaderboard rankings.",
    "vanity": "Automated vanity URL status tracker, announcements, and supporter roles.",
    "confessions": "Anonymous server confessions with interactive reply threads.",
    "reverse": "AI-powered image search and character identification.",
    "gif_editor": "High-performance GIF and media processing tools.",
    "general": "Core bot utilities, diagnostics, and general commands.",
}

def process_command(cmd, cat_id, cat_label, categories, cog):
    count = 0
    meta = get_help_meta(cmd)

    desc = ""
    usage_str = ""
    owner = False
    admin = False
    staff = False
    perm_tier = "public"
    discord_perms = []
    examples = []
    params = []
    note = None
    section = cat_label

    if meta:
        desc = (meta.get("desc") or cmd.help or "no description.").strip().lower()
        usage_str = meta.get("usage") or f".{cmd.qualified_name}"
        owner = bool(meta.get("owner", False))
        admin = bool(meta.get("admin", False))
        staff = bool(meta.get("staff", False))
        perm_tier = meta.get("perm_tier") or ("creator" if owner else "admin" if admin else "whitelist" if staff else "public")
        discord_perms = meta.get("discord_perms") or []
        examples = meta.get("examples") or []
        params = meta.get("params") or []
        note = meta.get("note")
        section = meta.get("section") or cat_label
    else:
        desc = (cmd.help or "no description.").strip().lower()
        sig = f" {cmd.signature}" if cmd.signature else ""
        usage_str = f".{cmd.qualified_name}{sig}"

    u_clean = usage_str.split("·")[0].strip("` ")
    if u_clean.startswith("."):
        u_clean = u_clean[1:].strip()

    is_subcmd = cmd.parent is not None
    if is_subcmd:
        args = u_clean
    else:
        if u_clean.startswith(cmd.name):
            args = u_clean[len(cmd.name):].strip()
        else:
            args = u_clean

    usage_parts = {
        "prefix": ".",
        "name": cmd.name,
        "args": args
    }

    cog_file = cog.__class__.__module__.split(".")[-1] + ".py"

    # Extract subcommands details if Group
    subcmds_list = []
    if isinstance(cmd, commands.Group):
        for sc in cmd.commands:
            sc_meta = get_help_meta(sc) or {}
            sc_desc = (sc_meta.get("desc") or sc.help or "no description.").strip().lower()
            sc_usage = sc_meta.get("usage") or f".{sc.qualified_name}"
            sc_perm_tier = sc_meta.get("perm_tier") or ("creator" if sc_meta.get("owner") else "admin" if sc_meta.get("admin") else "whitelist" if sc_meta.get("staff") else perm_tier)
            subcmds_list.append({
                "name": sc.name,
                "qualified_name": sc.qualified_name,
                "usage": sc_usage,
                "description": sc_desc,
                "perm_tier": sc_perm_tier,
                "aliases": sc.aliases,
                "params": sc_meta.get("params") or [],
                "examples": sc_meta.get("examples") or [],
            })

    cmd_obj = {
        "name": cmd.name,
        "qualified_name": cmd.qualified_name,
        "usage": usage_str,
        "usage_parts": usage_parts,
        "description": desc,
        "aliases": cmd.aliases,
        "owner": owner,
        "admin": admin,
        "staff": staff,
        "perm_tier": perm_tier,
        "discord_perms": discord_perms,
        "examples": examples,
        "params": params,
        "note": note,
        "category_id": cat_id,
        "section": section,
        "group": cmd.parent.name if is_subcmd else None,
        "is_subcommand": is_subcmd,
        "has_subcommands": isinstance(cmd, commands.Group),
        "subcommands": subcmds_list,
        "cog_file": cog_file
    }

    categories[cat_id]["sections"].setdefault(section, [])
    exists = False
    for existing_cmd in categories[cat_id]["sections"][section]:
        if existing_cmd["name"] == cmd.name and existing_cmd["group"] == cmd_obj["group"]:
            exists = True
            break
    if not exists:
        categories[cat_id]["sections"][section].append(cmd_obj)
        count += 1

    if isinstance(cmd, commands.Group):
        for subcmd in cmd.commands:
            count += process_command(subcmd, cat_id, cat_label, categories, cog)

    return count

async def main():
    print("Loading cogs...")
    await load_cogs()

    categories = {}
    total_cmds = 0

    for cog in bot.cogs.values():
        cog_class = cog.__class__
        meta = getattr(cog_class, "COG_META", None)
        if not meta:
            module = sys.modules.get(cog_class.__module__)
            meta = getattr(module, "COG_META", None)

        if not meta or not isinstance(meta, dict):
            continue

        cat_id = str(meta.get("category", cog_class.__name__.lower())).strip().lower()
        cat_label = str(meta.get("label", cat_id.title())).strip()
        cat_desc = _DEFAULT_CAT_DESCRIPTIONS.get(cat_id) or str(meta.get("desc", "")).strip()

        if cat_id not in categories:
            icon = _CAT_ICONS.get(cat_id.lower(), "▪")
            categories[cat_id] = {
                "label": cat_label,
                "desc": cat_desc,
                "admin": False,
                "owner": False,
                "staff": False,
                "icon": icon,
                "sections": {}
            }

        for cmd in cog.get_commands():
            total_cmds += process_command(cmd, cat_id, cat_label, categories, cog)

    # Sort commands and derive category flags only from command-level metadata
    # (never let one cog's COG_META owner/admin leak onto public commands in the same category)
    for cat in categories.values():
        all_cmds = []
        for sec in cat["sections"]:
            cat["sections"][sec].sort(key=lambda x: x["name"])
            all_cmds.extend(cat["sections"][sec])
        if all_cmds:
            cat["owner"] = all(c.get("owner") or c.get("perm_tier") == "creator" for c in all_cmds)
            cat["admin"] = all(c.get("admin") or c.get("perm_tier") == "admin" for c in all_cmds)
            cat["staff"] = all(c.get("staff") or c.get("perm_tier") in ("whitelist", "staff") for c in all_cmds)

    output = {
        "total_commands": total_cmds,
        "prefix": ".",
        "categories": categories
    }

    target_xo = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "xo", "commands.json"))
    target_local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "commands.json")

    if "--local-only" not in sys.argv:
        print(f"Writing to {target_xo}...")
        os.makedirs(os.path.dirname(target_xo), exist_ok=True)
        with open(target_xo, "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"Writing to {target_local}...")
    with open(target_local, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"Successfully generated {total_cmds} commands across {len(categories)} categories!")
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)

if __name__ == "__main__":
    asyncio.run(main())
