# dashboard/app.py
import asyncio
import logging
import re as _re
import shlex
import subprocess
import threading
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

from cogs.giveaways import GIVEAWAYS_FILE
from cogs.warns import WARNS_FILE
from utils import (
    AUDIT_FILE,
    CONFIG_FILE,
    CONFESSIONS_FILE,
    invalidate_config,
    load_json,
    load_json_strict,
    log_audit,
    save_json_strict,
)

from . import config
from .auth import NotAuthenticatedError

log = logging.getLogger(__name__)
_FILE_LOCKS: dict[str, threading.Lock] = {}
_FILE_LOCKS_GUARD = threading.Lock()


def _lock_for(path: str) -> threading.Lock:
    key = str(path)
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _FILE_LOCKS[key] = lock
        return lock


def _extract_warn_entries(raw_user_warns) -> list[dict]:
    if isinstance(raw_user_warns, dict):
        entries = raw_user_warns.get("warns")
        return entries if isinstance(entries, list) else []
    if isinstance(raw_user_warns, list):
        return raw_user_warns
    return []


def _is_guild_scoped(gid) -> bool:
    return str(gid or "").strip() not in ("", "0", "global", "None")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "style-src 'self' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "script-src 'self'; "
            "img-src 'self' https:; "
            "frame-ancestors 'none'"
        )
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp


def create_app(bot=None) -> FastAPI:
    from fastapi.staticfiles import StaticFiles
    from fastapi.templating import Jinja2Templates

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.bot = bot
    app.add_middleware(SecurityHeadersMiddleware)

    base = Path(__file__).parent
    app.state.templates = Jinja2Templates(directory=str(base / "templates"))
    app.mount("/static", StaticFiles(directory=str(base / "static")), name="static")

    @app.exception_handler(NotAuthenticatedError)
    async def _not_auth(request: Request, exc: NotAuthenticatedError):
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz")
    async def healthz():
        return JSONResponse({"ok": True})

    # ── Auth routes ──────────────────────────────────────────
    from fastapi import APIRouter, Depends

    from . import auth
    from .security import login_limiter

    router = APIRouter()

    @router.get("/whoami")
    async def whoami(uid: int = Depends(auth.require_admin)):
        return {"user_id": uid}

    @router.get("/login")
    async def login(request: Request, go: str = ""):
        ip = auth.client_ip(request)
        if not login_limiter.allow(f"login:{ip}"):
            raise HTTPException(status_code=429, detail="slow down")
        if not (config.DISCORD_CLIENT_ID and config.OAUTH_REDIRECT_URI):
            return app.state.templates.TemplateResponse(
                request, "login.html", {"configured": False}
            )
        state = auth.make_state()
        resp = RedirectResponse(auth.authorize_url(state), status_code=303)
        resp.set_cookie(
            config.STATE_COOKIE_NAME,
            state,
            max_age=600,
            httponly=True,
            samesite="lax",
        )
        return resp

    @router.get("/callback")
    async def callback(request: Request, code: str = "", state: str = ""):
        ip = auth.client_ip(request)
        if not login_limiter.allow(f"cb:{ip}"):
            raise HTTPException(status_code=429, detail="slow down")
        cookie_state = request.cookies.get(config.STATE_COOKIE_NAME, "")
        if not auth.verify_state(state, cookie_state):
            raise HTTPException(status_code=403, detail="bad state")
        token = await auth.exchange_code(code)
        user = await auth.fetch_discord_user(token) if token else None
        if not user or not str(user.get("id", "")).isdigit():
            raise HTTPException(status_code=502, detail="discord exchange failed")
        discord_uid = int(user["id"])
        if not auth.is_dashboard_admin(discord_uid):
            raise HTTPException(status_code=403, detail="not allowed")
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            config.SESSION_COOKIE,
            auth.session_value(discord_uid),
            max_age=config.SESSION_MAX_AGE,
            httponly=True,
            secure=True,
            samesite="lax",
        )
        resp.delete_cookie(config.STATE_COOKIE_NAME)
        return resp

    @router.post("/logout")
    async def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(config.SESSION_COOKIE)
        return resp

    # ── Helpers & Pages ──────────────────────────────────────
    from .boards import (
        bumps_board,
        fmt_hours,
        messages_board,
        reactions_board,
        vc_board,
        xp_board,
    )
    from .data_access import (
        async_giveaways_view,
        async_reminders_view,
        async_set_xp,
    )
    from .names import resolve_name
    from .stats import async_overview_stats

    def _named(bot, rows):
        for r in rows:
            gid = r.get("guild_id") or 0
            r["display"], r["handle"] = resolve_name(bot, gid, r["user_id"])
        return rows

    @router.get("/")
    async def overview(request: Request, uid: int = Depends(auth.require_admin)):
        stats = await async_overview_stats(app.state.bot)
        return app.state.templates.TemplateResponse(
            request, "overview.html", {"stats": stats}
        )

    @router.get("/api/telemetry")
    async def api_telemetry(uid: int = Depends(auth.require_admin)):
        return JSONResponse(await async_overview_stats(app.state.bot))

    @router.get("/guilds")
    async def guilds(request: Request, uid: int = Depends(auth.require_admin)):
        from utils import is_guild_approved

        guild_objs = sorted(app.state.bot.guilds, key=lambda x: -(x.member_count or 0))
        guild_ids = [g.id for g in guild_objs]
        approved_flags = await asyncio.to_thread(
            lambda: [is_guild_approved(gid) for gid in guild_ids]
        )
        rows = [
            {
                "id": g.id,
                "name": g.name,
                "members": g.member_count or 0,
                "icon": g.icon.url if g.icon else None,
                "approved": approved,
            }
            for g, approved in zip(guild_objs, approved_flags)
        ]
        return app.state.templates.TemplateResponse(request, "guilds.html", {"rows": rows})

    @router.get("/guilds/{guild_id:int}")
    async def guild_detail(
        request: Request, guild_id: int, uid: int = Depends(auth.require_admin)
    ):
        from utils import is_guild_approved

        g = app.state.bot.get_guild(guild_id)
        if g is None:
            raise HTTPException(status_code=404, detail="unknown guild")

        def _load_guild_data():
            cfg_all = load_json(CONFIG_FILE) or {}
            warns_all = load_json(WARNS_FILE) or {}
            confs_all = load_json(CONFESSIONS_FILE) or {}
            gw_all = load_json(GIVEAWAYS_FILE) or {}
            return (
                cfg_all.get(str(guild_id), {}) if isinstance(cfg_all, dict) else {},
                warns_all if isinstance(warns_all, dict) else {},
                confs_all if isinstance(confs_all, dict) else {},
                gw_all if isinstance(gw_all, dict) else {},
                xp_board(guild_id),
                messages_board(guild_id),
                vc_board(guild_id),
                bumps_board(guild_id),
                reactions_board(guild_id),
                is_guild_approved(guild_id),
            )

        (
            gc,
            warns,
            confs_all,
            gw_all,
            xp_rows,
            msg_rows,
            vc_rows,
            bump_rows,
            react_rows,
            approved,
        ) = await asyncio.to_thread(_load_guild_data)

        warn_rows = []
        guild_warns = warns.get(str(guild_id)) or {}
        if isinstance(guild_warns, dict):
            for wid, raw_entries in guild_warns.items():
                name, handle = resolve_name(app.state.bot, guild_id, wid)
                for i, e in enumerate(_extract_warn_entries(raw_entries)):
                    warn_rows.append(
                        {
                            "user_id": wid,
                            "display": name,
                            "handle": handle,
                            "idx": i,
                            "reason": (e or {}).get("reason", "?"),
                            "when": str((e or {}).get("timestamp") or (e or {}).get("at") or "?")[:10],
                        }
                    )

        confs = [
            v for v in confs_all.values()
            if isinstance(v, dict) and str(v.get("guild_id", "")) == str(guild_id)
        ]
        confs.sort(key=lambda c: c.get("timestamp", ""), reverse=True)

        giveaways = [
            {
                "prize": (gg or {}).get("prize", "?"),
                "ended": bool((gg or {}).get("ended")),
                "end_iso": str((gg or {}).get("end_iso", ""))[:16],
            }
            for mid, gg in ((gw_all.get(str(guild_id))) or {}).items()
            if isinstance(gg, dict)
        ]

        def _chan(cid):
            try:
                ch = app.state.bot.get_channel(int(cid))
            except (TypeError, ValueError):
                return None
            return getattr(ch, "name", None)

        wl_view = []
        for wid in gc.get("whitelist", []):
            name, handle = resolve_name(app.state.bot, guild_id, wid)
            wl_view.append({"id": wid, "display": name, "handle": handle})

        return app.state.templates.TemplateResponse(
            request,
            "guild_detail.html",
            {
                "g": g,
                "channel_count": len(g.channels),
                "role_count": len(g.roles),
                "csrf": auth.csrf_token(uid),
                "ai_channels": [
                    {"id": c, "name": _chan(c)} for c in gc.get("ai_channels", [])
                ],
                "wl_view": wl_view,
                "prefix_whitelist": [w["id"] for w in wl_view],
                "warn_rows": warn_rows,
                "conf_count": len(confs),
                "conf_latest": [
                    {
                        "text": (c or {}).get("text", "")[:90],
                        "when": str((c or {}).get("timestamp", ""))[:16],
                    }
                    for c in confs[:5]
                ],
                "xp_top": _named(app.state.bot, xp_rows),
                "msg_top": _named(app.state.bot, msg_rows),
                "vc_top": [
                    {**r, "pretty": fmt_hours(r["value"])}
                    for r in _named(app.state.bot, vc_rows)
                ],
                "bump_top": _named(app.state.bot, bump_rows),
                "react_top": _named(app.state.bot, react_rows),
                "giveaways": giveaways,
                "is_approved": approved,
            },
        )

    # ── Moderation ───────────────────────────────────────────
    @router.get("/moderation")
    async def moderation(request: Request, uid: int = Depends(auth.require_admin)):
        def _load_mod_data():
            return load_json(WARNS_FILE) or {}, load_json(CONFESSIONS_FILE) or {}

        warns, confs = await asyncio.to_thread(_load_mod_data)
        names = (
            {g.id: g.name for g in app.state.bot.guilds}
            if getattr(app.state, "bot", None) and hasattr(app.state.bot, "guilds")
            else {}
        )
        warn_rows = []
        if isinstance(warns, dict):
            for gid, users in warns.items():
                if not isinstance(users, dict):
                    continue
                gname = names.get(int(gid) if str(gid).isdigit() else 0, str(gid) or "Unknown Server")
                for wid, raw_entries in users.items():
                    for i, e in enumerate(_extract_warn_entries(raw_entries)):
                        warn_rows.append(
                            {
                                "guild_id": gid,
                                "guild_name": gname,
                                "user_id": wid,
                                "idx": i,
                                "reason": (e or {}).get("reason", "?"),
                                "when": str((e or {}).get("timestamp") or (e or {}).get("at") or "?"),
                            }
                        )
        conf_rows = []
        if isinstance(confs, dict):
            for k, v in confs.items():
                if not isinstance(v, dict):
                    continue
                gid = str(v.get("guild_id", ""))
                conf_uid = str(v.get("user_id", ""))
                display, handle = (
                    resolve_name(app.state.bot, gid, conf_uid)
                    if getattr(app.state, "bot", None)
                    else (conf_uid, f"@{conf_uid}")
                )
                conf_rows.append(
                    {
                        "key": k,
                        "id": v.get("id", ""),
                        "guild_id": gid,
                        "guild_name": names.get(int(gid) if gid.isdigit() else 0, gid or "Unknown Server"),
                        "user_id": conf_uid,
                        "author_display": display,
                        "author_handle": handle,
                        "text": v.get("text", ""),
                        "when": str(v.get("timestamp", "")),
                        "replies": len(v.get("replies", [])),
                    }
                )
        conf_rows.sort(key=lambda x: x.get("when", ""), reverse=True)
        return app.state.templates.TemplateResponse(
            request,
            "moderation.html",
            {
                "warn_rows": warn_rows,
                "conf_rows": conf_rows,
                "names": names,
                "csrf": auth.csrf_token(uid),
            },
        )

    @router.post("/moderation/warns/delete")
    async def del_warn(
        uid: int = Depends(auth.require_admin),
        guild_id: str = Form(""),
        user_id: str = Form(""),
        idx: int = Form(-1),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")

        def _delete_warn():
            with _lock_for(WARNS_FILE):
                warns = load_json_strict(WARNS_FILE) or {}
                if not isinstance(warns, dict):
                    return None
                guild_map = warns.get(guild_id)
                if not isinstance(guild_map, dict):
                    return None
                raw = guild_map.get(user_id)
                if isinstance(raw, dict):
                    entries = raw.get("warns")
                    if not isinstance(entries, list) or not (0 <= idx < len(entries)):
                        return None
                    removed = entries.pop(idx)
                    if len(entries) < 3:
                        raw.pop("last_timeout_iso", None)
                    guild_map[user_id] = raw
                elif isinstance(raw, list):
                    if not (0 <= idx < len(raw)):
                        return None
                    removed = raw.pop(idx)
                    guild_map[user_id] = raw
                else:
                    return None
                save_json_strict(WARNS_FILE, warns)
                return removed

        removed = await asyncio.to_thread(_delete_warn)
        if removed is not None:
            await asyncio.to_thread(
                log_audit, "dashboard.warn_delete", guild_id, uid, f"{user_id}: {removed}"
            )
        return RedirectResponse("/moderation", status_code=303)

    @router.post("/moderation/confessions/delete")
    async def del_conf(
        uid: int = Depends(auth.require_admin),
        key: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")

        def _delete_conf():
            with _lock_for(CONFESSIONS_FILE):
                confs = load_json_strict(CONFESSIONS_FILE) or {}
                if isinstance(confs, dict) and key in confs:
                    confs.pop(key)
                    save_json_strict(CONFESSIONS_FILE, confs)
                    return True
                return False

        if await asyncio.to_thread(_delete_conf):
            await asyncio.to_thread(
                log_audit, "dashboard.confession_delete", 0, uid, key
            )
        return RedirectResponse("/moderation", status_code=303)

    # ── Data ─────────────────────────────────────────────────
    @router.get("/data")
    async def data_page(request: Request, uid: int = Depends(auth.require_admin)):
        b = app.state.bot
        from utils import is_creator

        creator = is_creator(uid)
        all_xp, all_msgs, all_vc, all_bumps, all_reacts, all_gw, all_rem = await asyncio.gather(
            asyncio.to_thread(xp_board),
            asyncio.to_thread(messages_board),
            asyncio.to_thread(vc_board),
            asyncio.to_thread(bumps_board),
            asyncio.to_thread(reactions_board),
            async_giveaways_view(),
            async_reminders_view(),
        )

        if not creator:
            all_xp = [r for r in all_xp if _is_guild_scoped(r.get("guild_id"))]
            all_msgs = [r for r in all_msgs if _is_guild_scoped(r.get("guild_id"))]
            all_vc = [r for r in all_vc if _is_guild_scoped(r.get("guild_id"))]
            all_bumps = [r for r in all_bumps if _is_guild_scoped(r.get("guild_id"))]
            all_reacts = [r for r in all_reacts if _is_guild_scoped(r.get("guild_id"))]
            if isinstance(all_gw, list):
                all_gw = [g for g in all_gw if _is_guild_scoped(g.get("guild_id"))]
            if isinstance(all_rem, list):
                all_rem = [r for r in all_rem if _is_guild_scoped(r.get("guild_id"))]

        return app.state.templates.TemplateResponse(
            request,
            "data.html",
            {
                "rows": _named(b, all_xp),
                "msg_rows": _named(b, all_msgs),
                "vc_rows": [
                    {**r, "pretty": fmt_hours(r["value"])}
                    for r in _named(b, all_vc)
                ],
                "bump_rows": _named(b, all_bumps),
                "react_rows": _named(b, all_reacts),
                "giveaways": all_gw,
                "reminders": all_rem,
                "csrf": auth.csrf_token(uid),
                "is_creator": creator,
            },
        )

    @router.post("/data/xp")
    async def data_xp(
        uid: int = Depends(auth.require_admin),
        user_id: str = Form(""),
        guild_id: str = Form(""),
        xp: int = Form(0),
        level: str | None = Form(None),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import is_creator

        uid_str = str(user_id).strip()
        if not uid_str.isdigit() or int(uid_str) <= 0:
            raise HTTPException(status_code=400, detail="user_id must be numeric")

        gid_str = str(guild_id).strip()
        if not _is_guild_scoped(gid_str):
            if not is_creator(uid):
                raise HTTPException(status_code=403, detail="creator only for global keys")
            target_gid = "0" if gid_str in ("", "None") else gid_str
        else:
            if not gid_str.isdigit() or int(gid_str) <= 0:
                raise HTTPException(status_code=400, detail="guild_id must be numeric")
            target_gid = gid_str

        level_val: int | None = None
        if level is not None and str(level).strip() != "":
            try:
                level_val = max(0, int(str(level).strip()))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="level must be an integer") from exc

        safe_xp = max(0, int(xp))
        if await async_set_xp(uid_str, target_gid, safe_xp, level_val):
            detail = f"{uid_str}: xp={safe_xp}" + (
                f" lvl={level_val}" if level_val is not None else ""
            )
            await asyncio.to_thread(log_audit, "dashboard.xp_set", target_gid, uid, detail)
        return RedirectResponse("/data", status_code=303)

    from . import config as cfg
    from .logs import attach_log_ring, recent_logs
    from .models_lab import (
        fetch_provider_models,
        invalidate_catalog_cache,
        provider_summaries,
        test_provider_model,
    )
    from .security import RateLimiter

    model_test_limiter = RateLimiter(max_events=90, per_seconds=60.0)

    attach_log_ring()
    EXT_RE = _re.compile(r"^cogs(?:\.[a-z0-9_]+)+$")

    @router.post("/admin/cogs")
    async def admin_cogs(
        uid: int = Depends(auth.require_admin),
        ext: str = Form(""),
        action: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        if not EXT_RE.match(ext) or action not in {"load", "unload", "reload"}:
            raise HTTPException(status_code=400, detail="bad input")
        fn = {
            "load": app.state.bot.load_extension,
            "unload": app.state.bot.unload_extension,
            "reload": app.state.bot.reload_extension,
        }[action]
        try:
            await fn(ext)
            result = f"OK {action} {ext}"
        except Exception as e:
            result = f"FAIL {e}"
        await asyncio.to_thread(log_audit, "dashboard.cog_" + action, 0, uid, f"{ext}: {result}")
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/cogs/reload-all")
    async def admin_cogs_reload_all(
        uid: int = Depends(auth.require_admin), csrf: str = Form("")
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        b = app.state.bot
        if not b:
            raise HTTPException(status_code=503, detail="bot not available")
        results = []
        errors = []
        for ext in list(b.extensions.keys()):
            try:
                await b.reload_extension(ext)
                results.append(ext)
            except Exception as e:
                errors.append(f"{ext}: {e}")
        if errors:
            result = f"PARTIAL reloaded {len(results)}/{len(results)+len(errors)} cogs. Errors: {'; '.join(errors[:2])}"
        else:
            result = f"OK reloaded all {len(results)} cogs"
        await asyncio.to_thread(log_audit, "dashboard.cogs_reload_all", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/cogs/toggle-persist")
    async def admin_cogs_toggle_persist(
        uid: int = Depends(auth.require_admin),
        ext: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import get_disabled_cogs, set_cog_disabled

        b = app.state.bot
        ext = ext.strip()
        if not EXT_RE.match(ext):
            raise HTTPException(status_code=400, detail="bad extension name")

        currently_disabled = await asyncio.to_thread(lambda: ext in get_disabled_cogs())
        if currently_disabled:
            await asyncio.to_thread(set_cog_disabled, ext, False)
            if b and ext not in b.extensions:
                try:
                    await b.load_extension(ext)
                except Exception as e:
                    log.warning(f"persistent enable saved but live load failed: {e}")
            result = f"OK enabled {ext} (loaded live)"
        else:
            await asyncio.to_thread(set_cog_disabled, ext, True)
            if b and ext in b.extensions:
                try:
                    await b.unload_extension(ext)
                except Exception as e:
                    log.warning(f"persistent disable saved but live unload failed: {e}")
            result = f"OK disabled {ext} (unloaded live)"

        await asyncio.to_thread(
            log_audit, "dashboard.cog_toggle_persist", 0, uid, f"{ext}: {result}"
        )
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/commands/toggle")
    async def admin_command_toggle(
        uid: int = Depends(auth.require_admin),
        name: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import get_global_disabled_commands, set_global_command_disabled

        b = app.state.bot
        if not b:
            raise HTTPException(status_code=503, detail="bot not available")
        cmd_name = name.strip().lower()
        cmd = b.get_command(cmd_name)
        if not cmd:
            raise HTTPException(status_code=404, detail="command not found")
        if cmd.name in ("help", "admin", "enable", "disable"):
            raise HTTPException(status_code=400, detail="cannot disable core management command")

        qname = cmd.qualified_name
        global_disabled = await asyncio.to_thread(get_global_disabled_commands)
        is_disabled = (not cmd.enabled) or (qname in global_disabled)
        if is_disabled:
            cmd.enabled = True
            await asyncio.to_thread(set_global_command_disabled, qname, False)
            result = f"OK enabled command .{qname}"
        else:
            cmd.enabled = False
            await asyncio.to_thread(set_global_command_disabled, qname, True)
            result = f"OK disabled command .{qname}"

        await asyncio.to_thread(
            log_audit, "dashboard.command_toggle", 0, uid, f"{qname}: {result}"
        )
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/aliases/add")
    async def admin_alias_add(
        uid: int = Depends(auth.require_admin),
        new_alias: str = Form(""),
        target: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import ALIASES_FILE, invalidate_aliases, load_json_strict, save_json_strict

        b = app.state.bot
        if not b:
            raise HTTPException(status_code=503, detail="bot not available")

        new_alias = new_alias.strip().lower().lstrip(".")
        target = target.strip().lower().lstrip(".")
        if not new_alias or not target:
            return RedirectResponse("/admin?msg=FAIL%20alias%20and%20target%20required", status_code=303)

        # 1. Target command must exist
        if not b.get_command(target):
            return RedirectResponse(f"/admin?msg={quote(f'FAIL target .{target} is not a valid command')}", status_code=303)

        # 2. New alias must not shadow an existing command or built-in alias
        if b.get_command(new_alias):
            return RedirectResponse(f"/admin?msg={quote(f'FAIL .{new_alias} is already a real command or built-in alias')}", status_code=303)

        # 3. Atomic locked check + write
        def _add_alias():
            with _lock_for(ALIASES_FILE):
                custom = load_json_strict(ALIASES_FILE)
                if not isinstance(custom, dict):
                    custom = {}
                if new_alias in custom:
                    return f"FAIL .{new_alias} is already a custom alias for .{custom[new_alias]}"
                custom[new_alias] = target
                save_json_strict(ALIASES_FILE, custom)
                invalidate_aliases()
                return None

        err = await asyncio.to_thread(_add_alias)
        if err:
            return RedirectResponse(f"/admin?msg={quote(err)}", status_code=303)

        result = f"OK alias .{new_alias} -> .{target} created"
        await asyncio.to_thread(log_audit, "dashboard.alias_add", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/aliases/del")
    async def admin_alias_del(
        uid: int = Depends(auth.require_admin),
        alias: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import ALIASES_FILE, invalidate_aliases, load_json_strict, save_json_strict

        alias = alias.strip().lower().lstrip(".")

        def _del_alias():
            with _lock_for(ALIASES_FILE):
                custom = load_json_strict(ALIASES_FILE)
                if not isinstance(custom, dict) or alias not in custom:
                    return None
                target = custom.pop(alias)
                save_json_strict(ALIASES_FILE, custom)
                invalidate_aliases()
                return target

        target = await asyncio.to_thread(_del_alias)
        if target is not None:
            result = f"OK alias .{alias} (was -> .{target}) removed"
        else:
            result = f"FAIL .{alias} is not a custom alias"

        await asyncio.to_thread(log_audit, "dashboard.alias_del", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/maintenance")
    async def admin_maintenance_toggle(
        uid: int = Depends(auth.require_admin),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import get_maintenance_mode, set_maintenance_mode

        def _toggle_maint():
            new_state = not get_maintenance_mode()
            set_maintenance_mode(new_state)
            return new_state

        new_state = await asyncio.to_thread(_toggle_maint)
        result = f"OK maintenance mode {'enabled' if new_state else 'disabled'}"
        await asyncio.to_thread(log_audit, "dashboard.maintenance_toggle", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    def _parse_discord_id(raw: str) -> str:
        cleaned = (raw or "").strip()
        if cleaned.startswith("<@") and cleaned.endswith(">"):
            cleaned = cleaned[2:-1].lstrip("!")
        return cleaned.strip()

    @router.post("/admin/dm-cmd-whitelist/add")
    async def admin_dm_cmd_whitelist_add(
        uid: int = Depends(auth.require_admin),
        value: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import set_dm_cmd_approved

        target = _parse_discord_id(value)
        if not target.isdigit() or not (15 <= len(target) <= 22):
            return RedirectResponse("/admin?msg=FAIL+enter+a+valid+Discord+user+ID", status_code=303)
        await asyncio.to_thread(set_dm_cmd_approved, target, True)
        await asyncio.to_thread(log_audit, "dashboard.dm_cmd_whitelist_add", 0, uid, target)
        return RedirectResponse(f"/admin?msg={quote(f'OK approved {target} for DM commands')}", status_code=303)

    @router.post("/admin/dm-cmd-whitelist/del")
    async def admin_dm_cmd_whitelist_del(
        uid: int = Depends(auth.require_admin),
        value: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        from utils import set_dm_cmd_approved

        target = _parse_discord_id(value)
        if not target.isdigit():
            return RedirectResponse("/admin?msg=FAIL+invalid+user+ID", status_code=303)
        await asyncio.to_thread(set_dm_cmd_approved, target, False)
        await asyncio.to_thread(log_audit, "dashboard.dm_cmd_whitelist_del", 0, uid, target)
        return RedirectResponse(f"/admin?msg={quote(f'OK removed {target} from DM commands')}", status_code=303)

    @router.post("/admin/sync-slash")
    async def admin_sync_slash(
        uid: int = Depends(auth.require_admin),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        b = app.state.bot
        if b is None or not hasattr(b, "sync_slash_if_changed"):
            return RedirectResponse("/admin?msg=FAIL+bot+not+ready", status_code=303)
        _changed, count, err = await b.sync_slash_if_changed(force=True)
        result = f"FAIL {err}" if err else f"OK synced {count} slash commands globally"
        await asyncio.to_thread(log_audit, "dashboard.sync_slash", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/restart")
    async def admin_restart(
        uid: int = Depends(auth.require_admin), csrf: str = Form("")
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        cmd_str = cfg.get_restart_cmd()
        argv = shlex.split(cmd_str)
        await asyncio.to_thread(log_audit, "dashboard.restart", 0, uid, cmd_str)

        def _kick():
            if not argv:
                return
            try:
                subprocess.Popen(argv, start_new_session=True)
            except Exception as exc:
                log.exception(f"restart command failed ({cmd_str}): {exc}")

        asyncio.get_running_loop().call_later(1.0, _kick)
        return RedirectResponse("/admin?msg=restarting", status_code=303)

    @router.get("/admin/logs/recent")
    async def logs_recent(n: int = 200, uid: int = Depends(auth.require_admin)):
        return JSONResponse({"lines": recent_logs(max(1, min(n, 500)))})

    # ── Bot identity (reuses bot's own .botpfp/.botbanner engines) ──
    from . import media as media_mod

    def _discover_all_cogs():
        cogs_root = Path(__file__).resolve().parent.parent / "cogs"
        dirs = [(cogs_root, "cogs")]
        skip_files = {"music_helpers.py", "music_views.py", "theme_helpers.py", "theme_views.py"}
        exts = []
        for d, prefix in dirs:
            if not d.exists():
                continue
            for p in sorted(d.iterdir()):
                if p.is_file() and p.suffix == ".py" and p.name != "__init__.py" and p.name not in skip_files:
                    exts.append(f"{prefix}.{p.stem}")
        return sorted(exts)

    async def _admin_page_context():
        from cogs.profile import rpc as rpc_manager
        from utils import (
            ALIASES_FILE,
            SLASH_TREE_HASH_FILE,
            get_command_stats,
            get_disabled_cogs,
            get_dm_cmd_whitelist,
            get_global_disabled_commands,
            get_maintenance_mode,
            load_json,
        )

        b = app.state.bot
        banner_url = None
        try:
            full = await b.fetch_user(b.user.id)
            if full.banner:
                banner_url = full.banner.url
        except Exception:
            raw_banner = getattr(b.user, "banner", None) if b and b.user else None
            banner_url = raw_banner.url if hasattr(raw_banner, "url") else raw_banner

        def _load_admin_sync():
            return (
                _discover_all_cogs(),
                set(get_disabled_cogs()),
                load_json(ALIASES_FILE) or {},
                set(get_global_disabled_commands()),
                get_command_stats(),
                bool(get_maintenance_mode()),
                rpc_manager.list_entries(),
                rpc_manager.get_interval(),
                get_dm_cmd_whitelist(),
                load_json(SLASH_TREE_HASH_FILE) or {},
            )

        (
            all_cogs_paths,
            persisted_disabled_cogs,
            custom_aliases,
            global_disabled,
            stats,
            maintenance_mode,
            rpc_entries,
            rpc_interval,
            dm_cmd_ids,
            slash_hash_raw,
        ) = await asyncio.to_thread(_load_admin_sync)

        dm_cmd_whitelist = []
        for target_id in dm_cmd_ids:
            disp, handle = resolve_name(b, 0, target_id)
            dm_cmd_whitelist.append({"id": target_id, "display": disp, "handle": handle})

        slash_sync_info = {
            "count": int(slash_hash_raw.get("count", 0)) if isinstance(slash_hash_raw, dict) else 0,
            "hash": str(slash_hash_raw.get("hash", ""))[:8] if isinstance(slash_hash_raw, dict) else "",
        }

        loaded_exts = set(b.extensions.keys()) if b else set()
        all_walk_commands = list(b.walk_commands()) if b else []

        cog_rows = []
        for ext in all_cogs_paths:
            is_loaded = ext in loaded_exts
            is_persist_disabled = ext in persisted_disabled_cogs
            cmd_count = 0
            if b:
                for cmd in all_walk_commands:
                    mod = getattr(getattr(cmd.cog, "__class__", None), "__module__", "") if cmd.cog else ""
                    if mod == ext:
                        cmd_count += 1
            status = "disabled" if is_persist_disabled else ("loaded" if is_loaded else "unloaded")
            cog_rows.append({
                "ext": ext,
                "loaded": is_loaded,
                "disabled": is_persist_disabled,
                "status": status,
                "cmd_count": cmd_count,
            })

        cmd_rows = []
        if b:
            from utils import get_help_meta

            for cmd in sorted(all_walk_commands, key=lambda c: c.qualified_name):
                qname = cmd.qualified_name
                meta = get_help_meta(cmd)
                desc = (meta.get("desc") if meta else None) or cmd.description or getattr(cmd, "help", "") or "—"
                custom = [a for a, target in sorted(custom_aliases.items()) if target == qname or target == cmd.name]
                ext_name = getattr(getattr(cmd.cog, "__class__", None), "__module__", "—") if cmd.cog else "—"
                is_sub = bool(cmd.parent)
                cmd_rows.append({
                    "name": cmd.name,
                    "qualified_name": qname,
                    "cog_name": cmd.cog_name or "General",
                    "ext": ext_name,
                    "description": desc,
                    "is_sub": is_sub,
                    "parent": cmd.parent.qualified_name if is_sub else None,
                    "builtin_aliases": list(cmd.aliases or []),
                    "custom_aliases": custom,
                    "enabled": bool(cmd.enabled and (qname not in global_disabled)),
                })

        top_commands = [
            {"name": k, "count": v}
            for k, v in sorted(stats.items(), key=lambda x: -x[1])[:10]
        ]

        return {
            "exts": sorted(b.extensions.keys()) if b else [],
            "all_cogs": cog_rows,
            "commands": cmd_rows,
            "custom_aliases": custom_aliases,
            "top_commands": top_commands,
            "maintenance_mode": maintenance_mode,
            "csrf": None,  # set by caller
            "bot_name": b.user.name if b and b.user else "neixo",
            "avatar_url": b.user.display_avatar.url if b and b.user else None,
            "banner_url": banner_url,
            "rpc_entries": rpc_entries,
            "rpc_interval": rpc_interval,
            "dm_cmd_whitelist": dm_cmd_whitelist,
            "slash_sync_info": slash_sync_info,
        }

    def _patched_template(request: Request, uid: int, extra: dict):
        extra["csrf"] = auth.csrf_token(uid)
        return app.state.templates.TemplateResponse(request, "admin.html", extra)

    @router.get("/admin")
    async def admin_page(request: Request, uid: int = Depends(auth.require_admin)):
        try:
            ctx_data = await _admin_page_context()
        except Exception:
            log.exception("admin context failed")
            b = app.state.bot
            ctx_data = {
                "exts": sorted(b.extensions.keys()) if b else [],
                "all_cogs": [],
                "commands": [],
                "custom_aliases": {},
                "top_commands": [],
                "maintenance_mode": False,
                "bot_name": "?", "avatar_url": None, "banner_url": None,
                "rpc_entries": [], "rpc_interval": 5,
                "dm_cmd_whitelist": [],
                "slash_sync_info": {"count": 0, "hash": ""},
            }
        return _patched_template(request, uid, ctx_data)

    @router.post("/admin/pfp")
    async def admin_pfp(
        request: Request,
        uid: int = Depends(auth.require_admin),
        url: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        reset = url.strip().lower() == "reset" or not url.strip()
        try:
            if reset:
                await app.state.bot.user.edit(avatar=None)
                result = "OK avatar cleared"
            else:
                data = await media_mod.fetch_image(url.strip())
                if not data:
                    result = "FAIL couldn't download a valid image"
                else:
                    await app.state.bot.user.edit(avatar=data)
                    result = "OK avatar updated"
        except Exception as e:
            result = f"FAIL {e}"
        await asyncio.to_thread(log_audit, "dashboard.bot_pfp", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/banner")
    async def admin_banner(
        request: Request,
        uid: int = Depends(auth.require_admin),
        url: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        reset = url.strip().lower() == "reset" or not url.strip()
        try:
            if reset:
                await app.state.bot.user.edit(banner=None)
                result = "OK banner cleared"
            else:
                data = await media_mod.fetch_image(url.strip())
                if not data:
                    result = "FAIL couldn't download a valid image"
                else:
                    await app.state.bot.user.edit(banner=data)
                    result = "OK banner updated"
        except Exception as e:
            result = f"FAIL {e}"
        await asyncio.to_thread(log_audit, "dashboard.bot_banner", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/botname")
    async def admin_botname(
        request: Request,
        uid: int = Depends(auth.require_admin),
        name: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        name = name.strip()
        try:
            if not (2 <= len(name) <= 32):
                result = "FAIL name must be 2-32 chars"
            else:
                await app.state.bot.user.edit(username=name)
                result = "OK username updated"
        except Exception as e:
            result = f"FAIL {e}"
        await asyncio.to_thread(log_audit, "dashboard.bot_name", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    # ── RPC cycler (drives the bot's own .rpc engine) ─────────
    from cogs.profile import rpc as rpc_manager

    @router.post("/admin/rpc/add")
    async def admin_rpc_add(
        request: Request,
        uid: int = Depends(auth.require_admin),
        text: str = Form(""),
        emoji: str = Form(""),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        text = text.strip()
        emoji = emoji.strip() or None
        if not text:
            return RedirectResponse("/admin?msg=FAIL%20text%20required", status_code=303)
        n = rpc_manager.add_entry({"type": "custom", "name": text[:128], "emoji": emoji})
        result = f"OK entry added (#{n})" if n is not None else "FAIL cap of 5 entries reached"
        await asyncio.to_thread(
            log_audit, "dashboard.rpc_add", 0, uid, f"{result} :: {text[:60]}"
        )
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/rpc/del")
    async def admin_rpc_del(
        request: Request,
        uid: int = Depends(auth.require_admin),
        index: int = Form(0),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        removed = rpc_manager.remove_entry(index)
        result = f"OK removed {removed.get('name', '?')}" if removed else "FAIL invalid index"
        await asyncio.to_thread(log_audit, "dashboard.rpc_del", 0, uid, f"#{index}: {result}")
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    @router.post("/admin/rpc/interval")
    async def admin_rpc_interval(
        request: Request,
        uid: int = Depends(auth.require_admin),
        seconds: int = Form(5),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        applied = rpc_manager.set_interval(seconds)
        result = f"OK interval = {applied}s"
        await asyncio.to_thread(log_audit, "dashboard.rpc_interval", 0, uid, result)
        return RedirectResponse(f"/admin?msg={quote(result)}", status_code=303)

    # ── Models Test Lab & Bot AI Studio ───────────────────────
    def _hot_reload_ai_cog() -> None:
        b = app.state.bot
        if not b or not hasattr(b, "get_cog"):
            return
        cog = b.get_cog("AI")
        if cog is not None and hasattr(cog, "reload_runtime_config"):
            try:
                cog.reload_runtime_config(force_disk=False)
            except Exception as exc:
                log.warning("hot reload of AI cog failed: %s", exc)

    async def _parse_model_json(request: Request, uid: int, *, require_creator: bool = False) -> dict:
        from utils import is_creator

        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid json") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="invalid payload")

        csrf = str(body.get("csrf") or request.headers.get("x-csrf-token") or "")
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        if require_creator and not is_creator(uid):
            raise HTTPException(status_code=403, detail="creator only")
        return body

    @router.get("/models")
    async def models_page(request: Request, uid: int = Depends(auth.require_admin)):
        import ai_runtime
        from utils import is_creator

        providers = provider_summaries()
        ai_snap = await asyncio.to_thread(ai_runtime.build_safe_config_snapshot)
        return app.state.templates.TemplateResponse(
            request,
            "models.html",
            {
                "providers": providers,
                "ai_config": ai_snap,
                "is_creator": is_creator(uid),
                "csrf": auth.csrf_token(uid),
            },
        )

    @router.get("/api/models")
    async def api_models(
        provider: str = "nvidia",
        refresh: bool = False,
        uid: int = Depends(auth.require_admin),
    ):
        import ai_runtime

        pid = provider.strip().lower()
        if pid not in ai_runtime.get_all_providers():
            raise HTTPException(status_code=400, detail="unknown provider")
        data = await fetch_provider_models(pid, force_refresh=refresh)
        return JSONResponse(data)

    @router.post("/api/models/test")
    async def api_models_test(request: Request, uid: int = Depends(auth.require_admin)):
        import ai_runtime

        body = await _parse_model_json(request, uid, require_creator=False)
        if not model_test_limiter.allow(f"modeltest:{uid}"):
            raise HTTPException(status_code=429, detail="rate limit reached, wait a moment")

        provider = str(body.get("provider") or "").strip().lower()
        if provider not in ai_runtime.get_all_providers():
            raise HTTPException(status_code=400, detail="unknown provider")

        model_id = str(body.get("model") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        if not model_id:
            raise HTTPException(status_code=400, detail="model is required")
        if not prompt:
            raise HTTPException(status_code=400, detail="prompt is required")

        try:
            max_tokens = int(body.get("max_tokens") or 256)
        except (TypeError, ValueError):
            max_tokens = 256
        try:
            temperature = float(body.get("temperature") if body.get("temperature") is not None else 0.7)
        except (TypeError, ValueError):
            temperature = 0.7
        try:
            key_index = int(body.get("key_index") or 0)
        except (TypeError, ValueError):
            key_index = 0

        try:
            result = await test_provider_model(
                provider,
                model_id,
                prompt,
                system_prompt=str(body.get("system_prompt") or ""),
                max_tokens=max_tokens,
                temperature=temperature,
                test_tools=bool(body.get("test_tools", False)),
                key_index=key_index,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return JSONResponse(result)

    @router.get("/api/models/config")
    async def api_models_config_get(uid: int = Depends(auth.require_admin)):
        import ai_runtime
        from utils import is_creator

        cfg_data = await asyncio.to_thread(ai_runtime.load_ai_config)
        return JSONResponse(
            {
                "ok": True,
                "is_creator": is_creator(uid),
                "providers": ai_runtime.get_safe_provider_summaries(cfg_data),
                "config": ai_runtime.build_safe_config_snapshot(cfg_data),
            }
        )

    @router.post("/api/models/providers")
    async def api_models_providers_post(request: Request, uid: int = Depends(auth.require_admin)):
        import ai_runtime

        body = await _parse_model_json(request, uid, require_creator=True)
        action = str(body.get("action") or "").strip().lower()
        pid = str(body.get("provider") or body.get("provider_id") or "").strip().lower()

        try:
            if action == "add_key":
                new_cfg = await asyncio.to_thread(
                    ai_runtime.add_provider_key, pid, str(body.get("api_key") or "")
                )
                invalidate_catalog_cache(pid)
                detail = f"add_key:{pid}"
            elif action == "remove_key":
                new_cfg = await asyncio.to_thread(
                    ai_runtime.remove_provider_key, pid, str(body.get("slot_id") or "")
                )
                invalidate_catalog_cache(pid)
                detail = f"remove_key:{pid}:{body.get('slot_id')}"
            elif action == "toggle_env_key":
                new_cfg = await asyncio.to_thread(
                    ai_runtime.toggle_env_key,
                    pid,
                    str(body.get("env_name") or ""),
                    bool(body.get("enabled", True)),
                )
                invalidate_catalog_cache(pid)
                detail = f"toggle_env:{pid}:{body.get('env_name')}={bool(body.get('enabled', True))}"
            elif action == "upsert_custom":
                new_cfg = await ai_runtime.upsert_custom_provider(
                    pid,
                    str(body.get("name") or pid),
                    str(body.get("base_url") or ""),
                    api_key=str(body.get("api_key") or ""),
                    note=str(body.get("note") or ""),
                )
                invalidate_catalog_cache(pid)
                detail = f"upsert_custom:{pid}"
            elif action == "delete_custom":
                new_cfg = await asyncio.to_thread(ai_runtime.delete_custom_provider, pid)
                invalidate_catalog_cache(pid)
                detail = f"delete_custom:{pid}"
            else:
                raise HTTPException(status_code=400, detail="unknown provider action")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        _hot_reload_ai_cog()
        await asyncio.to_thread(log_audit, "dashboard.ai_providers", 0, uid, detail)
        return JSONResponse(
            {
                "ok": True,
                "providers": ai_runtime.get_safe_provider_summaries(new_cfg),
                "config": ai_runtime.build_safe_config_snapshot(new_cfg),
            }
        )

    @router.post("/api/models/roster")
    async def api_models_roster_post(request: Request, uid: int = Depends(auth.require_admin)):
        import ai_runtime

        body = await _parse_model_json(request, uid, require_creator=True)
        action = str(body.get("action") or "").strip().lower()
        model_id = str(body.get("model") or body.get("model_id") or "").strip()

        try:
            if action == "upsert":
                new_cfg = await asyncio.to_thread(
                    ai_runtime.upsert_roster_model,
                    model_id,
                    provider=str(body.get("provider") or "nvidia"),
                    name=str(body.get("name") or ""),
                    vision=bool(body.get("vision", False)),
                    tools=bool(body.get("tools", True)),
                    desc=str(body.get("desc") or ""),
                )
                assign = str(body.get("assign") or "").strip().lower()
                if assign:
                    def _apply_assign(cfg_doc: dict) -> None:
                        if assign == "server_primary":
                            cfg_doc["primary_model"] = model_id
                        elif assign == "dm_primary":
                            cfg_doc["dm_primary_model"] = model_id
                        elif assign == "server_fallback" and model_id not in cfg_doc["server_fallbacks"]:
                            cfg_doc["server_fallbacks"].append(model_id)
                        elif assign == "dm_fallback" and model_id not in cfg_doc["dm_fallbacks"]:
                            cfg_doc["dm_fallbacks"].append(model_id)
                        elif assign == "vision" and model_id not in cfg_doc["vision_models"]:
                            cfg_doc["vision_models"].append(model_id)
                    new_cfg = await asyncio.to_thread(ai_runtime.update_ai_config, _apply_assign)
                detail = f"upsert:{model_id}"
            elif action == "remove":
                new_cfg = await asyncio.to_thread(ai_runtime.remove_roster_model, model_id)
                detail = f"remove:{model_id}"
            else:
                raise HTTPException(status_code=400, detail="unknown roster action")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        invalidate_catalog_cache()
        _hot_reload_ai_cog()
        await asyncio.to_thread(log_audit, "dashboard.ai_roster", 0, uid, detail)
        return JSONResponse({"ok": True, "config": ai_runtime.build_safe_config_snapshot(new_cfg)})

    @router.post("/api/models/config")
    async def api_models_config_post(request: Request, uid: int = Depends(auth.require_admin)):
        import ai_runtime

        body = await _parse_model_json(request, uid, require_creator=True)
        action = str(body.get("action") or "save").strip().lower()

        def _apply(cfg_doc: dict) -> None:
            if action == "reset_server":
                cfg_doc["server"] = dict(ai_runtime.DEFAULT_SERVER_SETTINGS)
                cfg_doc["primary_model"] = ai_runtime.DEFAULT_MODEL
                cfg_doc["server_fallbacks"] = list(ai_runtime.DEFAULT_SERVER_FALLBACKS)
                return
            if action == "reset_dm":
                cfg_doc["dm"] = dict(ai_runtime.DEFAULT_DM_SETTINGS)
                cfg_doc["dm_primary_model"] = ai_runtime.DEFAULT_DM_MODEL
                cfg_doc["dm_fallbacks"] = list(ai_runtime.DEFAULT_DM_FALLBACKS)
                return

            eff_models = ai_runtime.get_effective_models(cfg_doc)
            if "primary_model" in body and body["primary_model"]:
                pm = str(body["primary_model"]).strip()
                if pm not in eff_models:
                    raise ValueError(f"primary_model '{pm}' is not in bot roster")
                cfg_doc["primary_model"] = pm
            if "dm_primary_model" in body and body["dm_primary_model"]:
                dm_pm = str(body["dm_primary_model"]).strip()
                if dm_pm not in eff_models:
                    raise ValueError(f"dm_primary_model '{dm_pm}' is not in bot roster")
                cfg_doc["dm_primary_model"] = dm_pm

            for key in ("server_fallbacks", "dm_fallbacks", "vision_models"):
                if isinstance(body.get(key), list):
                    cfg_doc[key] = [str(m).strip() for m in body[key] if str(m).strip()]

            if isinstance(body.get("server"), dict):
                cfg_doc["server"] = {**cfg_doc["server"], **body["server"]}
            if isinstance(body.get("dm"), dict):
                cfg_doc["dm"] = {**cfg_doc["dm"], **body["dm"]}
            if isinstance(body.get("tools_enabled"), dict):
                for tname, tval in body["tools_enabled"].items():
                    if tname in ai_runtime.ALL_TOOL_NAMES:
                        cfg_doc["tools_enabled"][tname] = bool(tval)
            if "history_token_budget" in body and body["history_token_budget"] is not None:
                cfg_doc["history_token_budget"] = body["history_token_budget"]

        try:
            new_cfg = await asyncio.to_thread(ai_runtime.update_ai_config, _apply)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        invalidate_catalog_cache()
        _hot_reload_ai_cog()
        await asyncio.to_thread(log_audit, "dashboard.ai_config", 0, uid, f"action={action}")
        return JSONResponse({"ok": True, "config": ai_runtime.build_safe_config_snapshot(new_cfg)})

    # ── Audit ────────────────────────────────────────────────
    @router.get("/audit")
    async def audit_page(request: Request, uid: int = Depends(auth.require_admin)):
        entries = await asyncio.to_thread(lambda: (load_json(AUDIT_FILE) or [])[-200:])
        entries.reverse()
        return app.state.templates.TemplateResponse(
            request, "audit.html", {"entries": entries}
        )

    # ── Per-guild list editors (whitelist / ai_channels) ─────
    class _ListEditError(Exception):
        pass

    def _apply_list_edit(config: dict, guild_id: int, key: str, value: str, remove: bool) -> None:
        gcfg = config.setdefault(str(guild_id), {})
        items = [str(v) for v in (gcfg.get(key) or [])]
        items = list(dict.fromkeys(items))  # normalize like the command does
        if remove:
            if value not in items:
                raise _ListEditError("not in list")
            items.remove(value)
        else:
            if value in items:
                raise _ListEditError("already in list")
            items.append(value)
        gcfg[key] = items

    def _edit_guild_list(guild_id: int, key: str, value: str, remove: bool) -> str | None:
        """Mirror admin.py's .whitelist toggle storage. Returns error or None."""
        with _lock_for(CONFIG_FILE):
            config = load_json_strict(CONFIG_FILE)
            if not isinstance(config, dict):
                config = {}
            try:
                _apply_list_edit(config, guild_id, key, value, remove)
            except _ListEditError as exc:
                return str(exc)
            save_json_strict(CONFIG_FILE, config)
            invalidate_config()
            return None

    @router.post("/guilds/{guild_id:int}/{key}/add")
    @router.post("/guilds/{guild_id:int}/{key}/del")
    async def guild_list_edit(
        request: Request,
        guild_id: int,
        key: str,
        action: str = None,
        uid: int = Depends(auth.require_admin),
        value: str = Form(""),
        csrf: str = Form(""),
    ):
        import utils as _utils

        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        if key not in {"whitelist", "ai_channels"}:
            raise HTTPException(status_code=400, detail="bad key")
        if not app.state.bot.get_guild(guild_id):
            raise HTTPException(status_code=404, detail="unknown guild")
        value = value.strip()
        remove = request.url.path.endswith("/del")
        if not value.isdigit():
            return RedirectResponse(
                f"/guilds/{guild_id}?msg=FAIL%20need%20a%20numeric%20ID", status_code=303
            )
        if CONFIG_FILE == _utils.CONFIG_FILE:
            err = None
            try:
                await _utils.update_config(
                    lambda cfg_doc: _apply_list_edit(cfg_doc, guild_id, key, value, remove)
                )
            except _ListEditError as exc:
                err = str(exc)
        else:
            err = await asyncio.to_thread(_edit_guild_list, guild_id, key, value, remove)
        result = "OK" if err is None else f"FAIL {err}"
        await asyncio.to_thread(
            log_audit,
            f"dashboard.{key}_{'del' if remove else 'add'}",
            guild_id,
            uid,
            f"{result} :: {value}",
        )
        return RedirectResponse(f"/guilds/{guild_id}?msg={quote(result)}", status_code=303)

    @router.post("/guilds/{guild_id:int}/approval")
    async def guild_approval_toggle(
        request: Request,
        guild_id: int,
        action: str = Form(""),
        uid: int = Depends(auth.require_admin),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        if not app.state.bot.get_guild(guild_id):
            raise HTTPException(status_code=404, detail="unknown guild")
        from utils import is_guild_approved, set_guild_approved

        def _toggle_approval():
            current = is_guild_approved(guild_id)
            if action == "approve":
                new_state = True
            elif action == "unapprove":
                new_state = False
            else:
                new_state = not current
            set_guild_approved(guild_id, new_state)
            return new_state

        new_state = await asyncio.to_thread(_toggle_approval)
        await asyncio.to_thread(
            log_audit, "dashboard.guild_approval", guild_id, uid, f"approved={new_state}"
        )
        msg = "Server approved" if new_state else "Server commands disabled"
        return RedirectResponse(f"/guilds/{guild_id}?msg={quote(msg)}", status_code=303)

    @router.post("/guilds/{guild_id:int}/leave")
    async def guild_leave(
        request: Request,
        guild_id: int,
        uid: int = Depends(auth.require_admin),
        csrf: str = Form(""),
    ):
        if not auth.check_csrf(uid, csrf):
            raise HTTPException(status_code=403, detail="bad csrf")
        g = app.state.bot.get_guild(guild_id)
        if not g:
            raise HTTPException(status_code=404, detail="unknown guild")
        name = g.name
        try:
            await g.leave()
        except Exception as e:
            log.exception(f"failed to leave guild {guild_id}: {e}")
            return RedirectResponse(f"/guilds/{guild_id}?msg={quote(f'FAIL {e}')}", status_code=303)
        await asyncio.to_thread(
            log_audit, "dashboard.guild_leave", guild_id, uid, f"left guild {name} ({guild_id})"
        )
        return RedirectResponse(f"/guilds?msg={quote(f'Left {name}')}", status_code=303)

    app.include_router(router)
    return app
