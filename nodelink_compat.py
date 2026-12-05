"""Runtime compatibility shim for NodeLink v3 with wavelink 3.5.x."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

log = logging.getLogger(__name__)
_PATCHED = False


def apply_nodelink_compat() -> None:
    """Patch wavelink payloads and WS keep_alive for NodeLink v3 compatibility."""
    global _PATCHED
    if _PATCHED:
        return

    try:
        import wavelink.payloads as wl_payloads
        import wavelink.websocket as wl_ws
        from wavelink.enums import NodeStatus
        from wavelink.tracks import Playable
    except Exception:
        return

    if not hasattr(wl_payloads, "StatsEventCPU") or not hasattr(wl_ws, "Websocket"):
        return
    if getattr(wl_payloads.StatsEventCPU, "__module__", "") == "unittest.mock":
        return

    def _stats_cpu_init(self: Any, data: dict[str, Any]) -> None:
        self.cores = int(data.get("cores", 0))
        self.system_load = float(data.get("systemLoad", 0.0))
        self.lavalink_load = float(data.get("lavalinkLoad", data.get("nodelinkLoad", 0.0)))

    async def _resilient_keep_alive(self: Any) -> None:
        assert self.socket is not None
        ws_log = getattr(wl_ws, "logger", log)
        track_log = getattr(wl_ws, "LOGGER_TRACK", log)

        while True:
            message: aiohttp.WSMessage = await self.socket.receive()

            if message.type in (
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.ERROR,
            ):
                asyncio.create_task(self.connect())
                break

            if message.data is None:
                ws_log.debug("Received an empty message from Lavalink/NodeLink websocket. Disregarding.")
                continue

            try:
                data: dict[str, Any] = message.json()
            except Exception:
                ws_log.warning("Failed to decode NodeLink websocket frame", exc_info=True)
                continue

            try:
                op = data.get("op")
                if op == "ready":
                    resumed: bool = bool(data.get("resumed", False))
                    session_id: str = data["sessionId"]

                    self.node._status = NodeStatus.CONNECTED
                    self.node._session_id = session_id

                    await self._update_node()

                    ready_payload = wl_payloads.NodeReadyEventPayload(
                        node=self.node,
                        resumed=resumed,
                        session_id=session_id,
                    )
                    self.dispatch("node_ready", ready_payload)

                elif op == "playerUpdate":
                    playerup = self.get_player(data["guildId"])
                    updatepayload = wl_payloads.PlayerUpdateEventPayload(
                        player=playerup,
                        state=data["state"],
                    )
                    self.dispatch("player_update", updatepayload)
                    if playerup:
                        asyncio.create_task(playerup._update_event(updatepayload))

                elif op == "stats":
                    statspayload = wl_payloads.StatsEventPayload(data=data)
                    self.node._total_player_count = statspayload.players
                    self.dispatch("stats_update", statspayload)

                elif op == "event":
                    guild_id = data.get("guildId")
                    player = self.get_player(guild_id) if guild_id else None
                    ev_type = data.get("type")

                    if ev_type == "TrackStartEvent":
                        track = Playable(data["track"])
                        startpayload = wl_payloads.TrackStartEventPayload(player=player, track=track)
                        self.dispatch("track_start", startpayload)
                        if player:
                            asyncio.create_task(player._track_start(startpayload))

                    elif ev_type == "TrackEndEvent":
                        track = Playable(data["track"])
                        reason: str = data["reason"]
                        if player and reason != "replaced":
                            player._current = None
                        endpayload = wl_payloads.TrackEndEventPayload(
                            player=player,
                            track=track,
                            reason=reason,
                        )
                        self.dispatch("track_end", endpayload)
                        if player:
                            asyncio.create_task(player._auto_play_event(endpayload))

                    elif ev_type == "TrackExceptionEvent":
                        track = Playable(data["track"])
                        exception = data["exception"]
                        excpayload = wl_payloads.TrackExceptionEventPayload(
                            player=player,
                            track=track,
                            exception=exception,
                        )
                        track_log.error(
                            "A Lavalink TrackException was received on %r for player %r: %s, caused by: %s, with severity: %s",
                            self.node,
                            player,
                            exception.get("message", ""),
                            exception.get("cause", ""),
                            exception.get("severity", ""),
                        )
                        self.dispatch("track_exception", excpayload)

                    elif ev_type == "TrackStuckEvent":
                        track = Playable(data["track"])
                        stuckpayload = wl_payloads.TrackStuckEventPayload(
                            player=player,
                            track=track,
                            threshold=data["thresholdMs"],
                        )
                        self.dispatch("track_stuck", stuckpayload)

                    elif ev_type == "WebSocketClosedEvent":
                        code: int = data["code"]
                        reason_txt: str = data["reason"]
                        by_remote: bool = data["byRemote"]
                        wcpayload = wl_payloads.WebsocketClosedEventPayload(
                            player=player,
                            code=code,
                            reason=reason_txt,
                            by_remote=by_remote,
                        )
                        self.dispatch("websocket_closed", wcpayload)
                        if player:
                            asyncio.create_task(player._disconnected_wait(code, by_remote))

                    else:
                        other_payload = wl_payloads.ExtraEventPayload(
                            node=self.node,
                            player=player,
                            data=data,
                        )
                        self.dispatch("extra_event", other_payload)
                else:
                    ws_log.debug("Received an unknown OP from Lavalink/NodeLink %r. Disregarding.", op)
            except Exception:
                ws_log.exception("Failed handling NodeLink websocket message op=%r", data.get("op"))

    wl_payloads.StatsEventCPU.__init__ = _stats_cpu_init  # type: ignore[method-assign]
    wl_ws.Websocket.keep_alive = _resilient_keep_alive  # type: ignore[method-assign]
    _PATCHED = True
