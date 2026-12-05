from __future__ import annotations

import discord
from discord.ui import Button, Modal, Select, TextInput, View

from utils import get_embed_color
from v2ui import (
    OwnedLayoutView,
    action_button,
    check_limits,
    panel,
    refresh,
    send_panel,
    sep,
    title_row,
)


# ── Role mapping modal ───────────────────────────────────────────

class RoleSlotModal(Modal, title="Add Role Slot"):
    slot_name = TextInput(
        label="Slot name (e.g. Owner, Head of Security)",
        placeholder="Owner",
        max_length=40,
    )

    def __init__(self, callback):
        super().__init__()
        self._cb = callback

    async def on_submit(self, interaction: discord.Interaction):
        await self._cb(interaction, self.slot_name.value.strip())


# ── Role picker view ─────────────────────────────────────────────

class RolePickerView(OwnedLayoutView):
    def __init__(self, guild: discord.Guild, slot_name: str, author_id: int, on_pick, *, prompt: str = ""):
        super().__init__(author_id=author_id, timeout=60)
        self.slot_name = slot_name
        self.guild = guild
        self._cb = on_pick
        self.prompt = prompt
        self.page = 0
        self.per_page = 25
        # Full list, not truncated — supports pagination for >25 roles
        self._all_roles = [r for r in reversed(guild.roles) if r.name != "@everyone"]
        self.total_pages = max(1, (len(self._all_roles) + self.per_page - 1) // self.per_page)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        start = self.page * self.per_page
        chunk = self._all_roles[start : start + self.per_page]
        options = [
            discord.SelectOption(label=r.name[:100], value=str(r.id))
            for r in chunk
        ]

        items: list[discord.ui.Item] = []
        prompt_text = self.prompt or f"-# pick the role for slot: **{self.slot_name}**"
        items.append(discord.ui.TextDisplay(prompt_text))

        if options:
            self.select = Select(
                placeholder=(
                    f"Pick role: {self.slot_name} (page {self.page+1}/{self.total_pages})"
                    if self.total_pages > 1
                    else f"Pick role: {self.slot_name}"
                ),
                options=options,
            )
            self.select.callback = self._selected
            items.append(discord.ui.ActionRow(self.select))

        nav_and_skip: list[Button] = []
        if self.total_pages > 1:
            prev_btn = action_button("‹", self._prev_page, disabled=self.page <= 0)
            next_btn = action_button("›", self._next_page, disabled=self.page >= self.total_pages - 1)
            nav_and_skip.extend([prev_btn, next_btn])

        skip_btn = action_button("skip this slot", self._skip)
        nav_and_skip.append(skip_btn)
        items.append(discord.ui.ActionRow(*nav_and_skip))

        container = panel(self.guild.id, *items)
        self.add_item(container)

    async def _prev_page(self, interaction: discord.Interaction):
        if self.page > 0:
            self.page -= 1
            self.rebuild()
            await refresh(interaction, self)
        else:
            await interaction.response.defer()

    async def _next_page(self, interaction: discord.Interaction):
        if self.page < self.total_pages - 1:
            self.page += 1
            self.rebuild()
            await refresh(interaction, self)
        else:
            await interaction.response.defer()

    async def _selected(self, interaction: discord.Interaction):
        role_id = int(self.select.values[0])
        await self._cb(interaction, self.slot_name, role_id)
        self.stop()

    async def _skip(self, interaction: discord.Interaction):
        await self._cb(interaction, self.slot_name, None)
        self.stop()


# ── Confirmation view ────────────────────────────────────────────

class ConfirmView(OwnedLayoutView):
    def __init__(self, author_id: int, prompt: str = "-# confirm this action?", *, guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=60)
        self.confirmed = False
        self.prompt = prompt
        self.guild_id = guild_id
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        confirm_btn = action_button("confirm", self.confirm)
        cancel_btn = action_button("cancel", self.cancel)
        container = panel(
            self.guild_id,
            discord.ui.TextDisplay(self.prompt),
            discord.ui.ActionRow(confirm_btn, cancel_btn),
        )
        self.add_item(container)

    async def confirm(self, interaction: discord.Interaction, button: Button = None):
        self.confirmed = True
        self.disable_all()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            await interaction.response.defer()
        self.stop()

    async def cancel(self, interaction: discord.Interaction, button: Button = None):
        self.confirmed = False
        self.disable_all()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            await interaction.response.defer()
        self.stop()


ThemeConfirmView = ConfirmView
UndoConfirmView = ConfirmView


# ── Preview view ─────────────────────────────────────────────────

class PreviewView(OwnedLayoutView):
    def __init__(
        self,
        author_id: int,
        op_label: str,
        changes: list[tuple[str, str]],
        warn: str = "",
        guild_id: int | None = None,
    ):
        super().__init__(author_id=author_id, timeout=60)
        self.op_label = op_label
        self.changes = changes
        self.warn = warn
        self.guild_id = guild_id
        self.confirmed = False
        self.rebuild()

    def build_embed(self) -> discord.Embed:
        lines = []
        if self.warn:
            lines.append(self.warn)
        for before, after in self.changes[:3]:
            lines.append(f"`{before}` → `{after}`")
        if len(self.changes) > 3:
            lines.append(f"-# ... and {len(self.changes) - 3} more — click show more")
        color = get_embed_color(self.guild_id) if self.guild_id else 0x000000
        e = discord.Embed(
            title=f"preview: {self.op_label}",
            description="\n".join(lines),
            color=color,
        )
        e.set_footer(text=f"{len(self.changes)} channel(s) affected")
        return e

    def rebuild(self) -> None:
        self.clear_items()
        lines = []
        if self.warn:
            lines.append(self.warn)
        for before, after in self.changes[:3]:
            lines.append(f"`{before}` → `{after}`")
        if len(self.changes) > 3:
            lines.append(f"-# ... and {len(self.changes) - 3} more — click show more")
        desc = "\n".join(lines) if lines else "-# no changes"

        confirm_btn = action_button("confirm", self.confirm)
        cancel_btn = action_button("cancel", self.cancel)
        buttons = [confirm_btn, cancel_btn]
        if len(self.changes) > 3:
            buttons.append(action_button("show more", self._show_more))

        container = panel(
            self.guild_id,
            title_row(f"**preview: {self.op_label}**"),
            sep(),
            discord.ui.TextDisplay(desc + f"\n-# {len(self.changes)} channel(s) affected"),
            sep(),
            discord.ui.ActionRow(*buttons),
        )
        self.add_item(container)

    async def confirm(self, interaction: discord.Interaction, button: Button = None):
        self.confirmed = True
        self.disable_all()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            await interaction.response.defer()
        self.stop()

    async def cancel(self, interaction: discord.Interaction, button: Button = None):
        self.confirmed = False
        self.disable_all()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            await interaction.response.defer()
        self.stop()

    async def _show_more(self, interaction: discord.Interaction):
        pag = PreviewPaginatorView(self.author_id, self.op_label, self.changes, guild_id=self.guild_id)
        check_limits(pag)
        await interaction.response.send_message(view=pag, ephemeral=True)


# ── Preview paginator ────────────────────────────────────────────

class PreviewPaginatorView(OwnedLayoutView):
    def __init__(self, author_id: int, op_label: str, changes: list[tuple[str, str]], guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=120)
        self.op_label = op_label
        self.changes = changes
        self.guild_id = guild_id
        self.page = 0
        self.per_page = 10
        self.total = max(1, (len(changes) + self.per_page - 1) // self.per_page if changes else 1)
        self.rebuild()

    def build_embed(self) -> discord.Embed:
        start = self.page * self.per_page
        chunk = self.changes[start : start + self.per_page]
        lines = [f"`{b}` → `{a}`" for b, a in chunk] if chunk else ["-# no changes"]
        color = get_embed_color(self.guild_id) if self.guild_id else 0x000000
        e = discord.Embed(
            title=f"full preview: {self.op_label}",
            description="\n".join(lines),
            color=color,
        )
        e.set_footer(text=f"page {self.page + 1}/{self.total} · {len(self.changes)} total")
        return e

    def rebuild(self) -> None:
        self.clear_items()
        start = self.page * self.per_page
        chunk = self.changes[start : start + self.per_page]
        lines = [f"`{b}` → `{a}`" for b, a in chunk] if chunk else ["-# no changes"]
        desc = "\n".join(lines)

        prev_btn = action_button("‹", self.prev_btn, disabled=self.page <= 0)
        page_btn = action_button(f"{self.page + 1}/{self.total}", None, disabled=True)
        next_btn = action_button("›", self.next_btn, disabled=self.page >= self.total - 1)

        container = panel(
            self.guild_id,
            title_row(f"**full preview: {self.op_label}**"),
            sep(),
            discord.ui.TextDisplay(desc + f"\n-# page {self.page + 1}/{self.total} · {len(self.changes)} total"),
            sep(),
            discord.ui.ActionRow(prev_btn, page_btn, next_btn),
        )
        self.add_item(container)

    async def prev_btn(self, interaction: discord.Interaction, button: Button = None):
        if self.page > 0:
            self.page -= 1
            self.rebuild()
            await refresh(interaction, self)
        else:
            await interaction.response.defer()

    async def next_btn(self, interaction: discord.Interaction, button: Button = None):
        if self.page < self.total - 1:
            self.page += 1
            self.rebuild()
            await refresh(interaction, self)
        else:
            await interaction.response.defer()
