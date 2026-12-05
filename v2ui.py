from __future__ import annotations

from typing import Any, Callable, Sequence

import discord
from discord import ui

from utils import get_embed_color

MAX_COMPONENTS = 40
MAX_CONTENT_LENGTH = 4000
MAX_ACTION_ROW_WIDTH = 5


def truncate_text(text: str, limit: int = MAX_CONTENT_LENGTH) -> str:
    """Clamp text to Discord's TextDisplay character limit."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1] + "…"


def _needs_legacy_clear(msg: Any) -> bool:
    """Return True if msg is a real message object carrying legacy content or embeds."""
    if msg is None:
        return False
    has_content = isinstance(getattr(msg, "content", None), str) and bool(msg.content)
    has_embeds = isinstance(getattr(msg, "embeds", None), (list, tuple)) and bool(msg.embeds)
    return has_content or has_embeds


def check_limits(view: ui.LayoutView) -> None:
    if view.total_children_count > MAX_COMPONENTS or view.content_length() > MAX_CONTENT_LENGTH:
        raise ValueError("view exceeds component or content length limits")
    for item in view.walk_children():
        if isinstance(item, ui.TextDisplay):
            if len(item.content) > MAX_CONTENT_LENGTH:
                raise ValueError("TextDisplay exceeds 4000 characters")
        elif isinstance(item, ui.Container):
            if not item.children:
                raise ValueError("Container cannot be empty")
        elif isinstance(item, ui.Section):
            if not item.children or len(item.children) > 3:
                raise ValueError("Section must contain 1 to 3 text children")
            if item.accessory is None:
                raise ValueError("Section requires an accessory")
        elif isinstance(item, ui.ActionRow):
            if not item.children or len(item.children) > MAX_ACTION_ROW_WIDTH:
                raise ValueError("ActionRow must contain 1 to 5 children")
            if sum(getattr(c, "width", 1) for c in item.children) > MAX_ACTION_ROW_WIDTH:
                raise ValueError("ActionRow exceeds max width of 5")


class OwnedLayoutView(ui.LayoutView):
    def __init__(
        self,
        author_id: int | None = None,
        *,
        allowed_user_ids: set[int] | Sequence[int] | None = None,
        timeout: float = 180.0,
    ):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        if allowed_user_ids is not None:
            self.allowed_user_ids: set[int] | None = {int(uid) for uid in allowed_user_ids}
        elif author_id is not None:
            self.allowed_user_ids = {int(author_id)}
        else:
            self.allowed_user_ids = None
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.allowed_user_ids is not None and interaction.user.id not in self.allowed_user_ids:
            await interaction.response.send_message("-# not yours", ephemeral=True)
            return False
        return True

    def disable_all(self) -> None:
        for item in self.walk_children():
            if hasattr(item, "disabled"):
                item.disabled = True

    async def on_timeout(self) -> None:
        self.disable_all()
        if self.message:
            try:
                edit_kwargs: dict[str, Any] = {"view": self}
                if _needs_legacy_clear(self.message):
                    edit_kwargs["content"] = None
                    edit_kwargs["embeds"] = []
                await self.message.edit(**edit_kwargs)
            except Exception:
                pass


def panel(guild_id: int | str | None = None, *children: ui.Item | str, **kwargs: Any) -> ui.Container:
    effective_gid = kwargs.get("guild_id", guild_id)
    gid = int(effective_gid) if effective_gid is not None else None
    accent_color = get_embed_color(gid)
    items = [ui.TextDisplay(truncate_text(c)) if isinstance(c, str) else c for c in children]
    return ui.Container(*items, accent_color=accent_color)


def title_row(text: str, accessory: ui.Item | None = None) -> ui.Section | ui.TextDisplay:
    cleaned = truncate_text(text.lower())
    if accessory is not None:
        return ui.Section(ui.TextDisplay(cleaned), accessory=accessory)
    return ui.TextDisplay(cleaned)


def setting_row(label: str, sub: str | None, accessory: ui.Item) -> ui.Section:
    content = f"{label.lower()}\n-# {sub.lower()}" if sub else label.lower()
    return ui.Section(ui.TextDisplay(truncate_text(content)), accessory=accessory)


def toggle_button(
    on: bool,
    callback: Callable[..., Any] | None = None,
    *,
    text: str | bool | None = None,
    custom_id: str | None = None,
    disabled: bool = False,
    style: discord.ButtonStyle | None = None,
) -> ui.Button:
    glyph = "●" if on else "○"
    label = f"{glyph} {text}".strip() if isinstance(text, str) and text else glyph
    resolved_style = style if style is not None else discord.ButtonStyle.secondary
    btn = ui.Button(label=label, style=resolved_style, custom_id=custom_id, disabled=disabled)
    if callback:
        btn.callback = callback
    return btn


def edit_button(
    callback: Callable[..., Any] | None = None,
    *,
    custom_id: str | None = None,
    disabled: bool = False,
) -> ui.Button:
    btn = ui.Button(label="✎", style=discord.ButtonStyle.secondary, custom_id=custom_id, disabled=disabled)
    if callback:
        btn.callback = callback
    return btn


def action_button(
    label: str,
    callback: Callable[..., Any] | None = None,
    *,
    style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    emoji: str | discord.Emoji | discord.PartialEmoji | None = None,
    custom_id: str | None = None,
    disabled: bool = False,
) -> ui.Button:
    btn = ui.Button(
        label=label.lower(),
        style=style,
        emoji=emoji,
        custom_id=custom_id,
        disabled=disabled,
    )
    if callback:
        btn.callback = callback
    return btn


def sep(*, visible: bool = True, spacing: discord.SeparatorSpacing = discord.SeparatorSpacing.small) -> ui.Separator:
    return ui.Separator(visible=visible, spacing=spacing)


class ConfirmLayoutView(OwnedLayoutView):
    """Reusable V2 confirmation prompt container with confirm/cancel secondary buttons."""

    def __init__(
        self,
        author_id: int | None = None,
        prompt: str = "are you sure?",
        *,
        guild_id: int | str | None = None,
        allowed_user_ids: set[int] | Sequence[int] | None = None,
        confirm_label: str = "confirm",
        cancel_label: str = "cancel",
        timeout: float = 30.0,
    ):
        super().__init__(author_id=author_id, allowed_user_ids=allowed_user_ids, timeout=timeout)
        self.prompt = prompt
        self.guild_id = guild_id
        self.confirm_label = confirm_label
        self.cancel_label = cancel_label
        self.value: bool | None = None
        self.interaction: discord.Interaction | None = None
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        confirm_btn = action_button(self.confirm_label, self._on_confirm, disabled=self.value is not None)
        cancel_btn = action_button(self.cancel_label, self._on_cancel, disabled=self.value is not None)
        row = ui.ActionRow(confirm_btn, cancel_btn)
        container = panel(
            self.guild_id,
            ui.TextDisplay(self.prompt),
            row,
        )
        self.add_item(container)

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        self.value = True
        self.interaction = interaction
        self.disable_all()
        self.stop()
        await refresh(interaction, self)

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        self.value = False
        self.interaction = interaction
        self.disable_all()
        self.stop()
        await refresh(interaction, self)


def _chunk_paginator_items(
    items: Sequence[str],
    *,
    per_page: int = 10,
    joiner: str = "\n",
    max_chars_per_page: int = 3500,
    empty_text: str = "-# empty",
) -> list[str]:
    """Chunk string items into pages bounded by both item count and character budget."""
    if not items:
        return [empty_text]
    per_page = max(1, int(per_page))
    max_chars = max(100, min(MAX_CONTENT_LENGTH - 200, int(max_chars_per_page)))
    pages: list[str] = []
    cur: list[str] = []
    cur_len = 0
    joiner_len = len(joiner)

    for raw in items:
        item_str = truncate_text(str(raw), max_chars)
        added_len = len(item_str) if not cur else joiner_len + len(item_str)
        if cur and (len(cur) >= per_page or cur_len + added_len > max_chars):
            pages.append(joiner.join(cur))
            cur = [item_str]
            cur_len = len(item_str)
        else:
            cur.append(item_str)
            cur_len += added_len

    if cur:
        pages.append(joiner.join(cur))
    return pages or [empty_text]


class PaginatorLayoutView(OwnedLayoutView):
    """Standard V2 paginator with prev/next buttons and page counter."""

    def __init__(
        self,
        author_id: int | None,
        pages: Sequence[str | Sequence[ui.Item]] | None = None,
        *,
        items: Sequence[str] | None = None,
        per_page: int = 10,
        joiner: str = "\n",
        empty_text: str = "-# empty",
        max_chars_per_page: int = 3500,
        guild_id: int | str | None = None,
        title: str | None = None,
        allowed_user_ids: set[int] | Sequence[int] | None = None,
        timeout: float = 180.0,
    ):
        super().__init__(author_id=author_id, allowed_user_ids=allowed_user_ids, timeout=timeout)
        self.guild_id = guild_id
        self.title = title
        title_budget = len(title) + 32 if title else 0
        effective_max_chars = max(100, min(max_chars_per_page, MAX_CONTENT_LENGTH - title_budget))
        if pages is not None:
            self.pages = list(pages) or [empty_text]
        elif items is not None:
            self.pages = _chunk_paginator_items(
                items,
                per_page=per_page,
                joiner=joiner,
                max_chars_per_page=effective_max_chars,
                empty_text=empty_text,
            )
        else:
            self.pages = [empty_text]
        self.index = 0
        self.rebuild()

    @classmethod
    def from_items(
        cls,
        author_id: int | None,
        items: Sequence[str],
        *,
        per_page: int = 10,
        guild_id: int | str | None = None,
        title: str | None = None,
        empty_text: str = "-# empty",
        joiner: str = "\n",
        max_chars_per_page: int = 3500,
        allowed_user_ids: set[int] | Sequence[int] | None = None,
        timeout: float = 180.0,
    ) -> PaginatorLayoutView:
        title_budget = len(title) + 32 if title else 0
        effective_max_chars = max(100, min(max_chars_per_page, MAX_CONTENT_LENGTH - title_budget))
        pages = _chunk_paginator_items(
            items,
            per_page=per_page,
            joiner=joiner,
            max_chars_per_page=effective_max_chars,
            empty_text=empty_text,
        )
        return cls(
            author_id=author_id,
            pages=pages,
            guild_id=guild_id,
            title=title,
            allowed_user_ids=allowed_user_ids,
            timeout=timeout,
        )

    def rebuild(self) -> None:
        self.clear_items()
        children: list[ui.Item] = []
        title_len = 0
        if self.title:
            title_comp = title_row(self.title)
            title_len = len(self.title)
            children.append(title_comp)
            children.append(sep())

        cur = self.pages[self.index]
        if isinstance(cur, str):
            budget = max(100, MAX_CONTENT_LENGTH - title_len)
            children.append(ui.TextDisplay(truncate_text(cur, budget)))
        else:
            children.extend(cur)

        total = len(self.pages)
        if total > 1:
            children.append(sep())
            prev_btn = action_button("‹", self._on_prev, disabled=(self.index <= 0))
            page_btn = action_button(f"page {self.index + 1}/{total}", None, disabled=True)
            next_btn = action_button("›", self._on_next, disabled=(self.index >= total - 1))
            children.append(ui.ActionRow(prev_btn, page_btn, next_btn))

        self.add_item(panel(self.guild_id, *children))

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        if self.index > 0:
            self.index -= 1
            self.rebuild()
        await refresh(interaction, self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        if self.index < len(self.pages) - 1:
            self.index += 1
            self.rebuild()
        await refresh(interaction, self)


async def send_panel(
    ctx: Any,
    view: OwnedLayoutView | ui.LayoutView,
    *,
    edit_message: discord.Message | None = None,
    **kwargs: Any,
) -> discord.Message:
    check_limits(view)
    if hasattr(view, "has_components_v2") and view.has_components_v2():
        for key in ("content", "embed", "embeds"):
            if key in kwargs:
                if not kwargs[key]:
                    kwargs.pop(key)
                else:
                    raise ValueError(f"Components V2 view cannot be sent with non-empty {key!r}")

    if edit_message is not None:
        edit_kwargs: dict[str, Any] = {"view": view, **kwargs}
        if _needs_legacy_clear(edit_message):
            edit_kwargs.setdefault("content", None)
            edit_kwargs.setdefault("embeds", [])
        msg = await edit_message.edit(**edit_kwargs)
        view.message = msg
        return msg

    if isinstance(ctx, discord.Interaction):
        ephemeral = kwargs.pop("ephemeral", False)
        if not ctx.response.is_done():
            await ctx.response.send_message(view=view, ephemeral=ephemeral, **kwargs)
            msg = await ctx.original_response()
        else:
            msg = await ctx.followup.send(view=view, ephemeral=ephemeral, wait=True, **kwargs)
    else:
        msg = await ctx.send(view=view, **kwargs)
    view.message = msg
    return msg


async def refresh(
    interaction: discord.Interaction,
    view: OwnedLayoutView | ui.LayoutView,
    *,
    clear_legacy: bool = False,
) -> None:
    check_limits(view)
    target_msg = getattr(interaction, "message", None) or getattr(view, "message", None)
    edit_kwargs: dict[str, Any] = {"view": view}
    if clear_legacy or _needs_legacy_clear(target_msg):
        edit_kwargs["content"] = None
        edit_kwargs["embeds"] = []

    if not interaction.response.is_done():
        try:
            await interaction.response.edit_message(**edit_kwargs)
            if getattr(view, "message", None) is None and getattr(interaction, "message", None) is not None:
                view.message = interaction.message
            return
        except (discord.InteractionResponded, discord.HTTPException):
            pass
    if getattr(view, "message", None):
        await view.message.edit(**edit_kwargs)
    elif getattr(interaction, "message", None):
        await interaction.message.edit(**edit_kwargs)
        view.message = interaction.message
    else:
        await interaction.edit_original_response(**edit_kwargs)
