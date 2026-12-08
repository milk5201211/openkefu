"""In-process WebSocket registry.

A single-process deployment keeps this deliberately small: dictionaries of live
sockets plus best-effort fan-out. For horizontal scaling you would swap this for
Redis pub/sub and leave the rest of the code untouched.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from fastapi import WebSocket


class Hub:
    def __init__(self) -> None:
        self._agents: dict[int, set[WebSocket]] = defaultdict(set)
        self._convs: dict[int, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    # -- registration ------------------------------------------------------ #
    def add_agent(self, agent_id: int, ws: WebSocket) -> None:
        self._agents[agent_id].add(ws)

    def remove_agent(self, agent_id: int, ws: WebSocket) -> None:
        socks = self._agents.get(agent_id)
        if socks:
            socks.discard(ws)
            if not socks:
                self._agents.pop(agent_id, None)

    def add_conv(self, conversation_id: int, ws: WebSocket) -> None:
        self._convs[conversation_id].add(ws)

    def remove_conv(self, conversation_id: int, ws: WebSocket) -> None:
        socks = self._convs.get(conversation_id)
        if socks:
            socks.discard(ws)
            if not socks:
                self._convs.pop(conversation_id, None)

    def agent_connected(self, agent_id: int) -> bool:
        return bool(self._agents.get(agent_id))

    def online_agent_ids(self) -> list[int]:
        return [aid for aid, socks in self._agents.items() if socks]

    # -- fan-out ------------------------------------------------------------ #
    async def _send(self, sockets: set[WebSocket] | list[WebSocket], payload: dict[str, Any]) -> None:
        if not sockets:
            return
        await asyncio.gather(
            *(self._safe_send(ws, payload) for ws in list(sockets)),
            return_exceptions=True,
        )

    @staticmethod
    async def _safe_send(ws: WebSocket, payload: dict[str, Any]) -> None:
        try:
            await ws.send_json(payload)
        except Exception:  # socket already gone; the reader loop will clean up
            pass

    async def to_agents(self, payload: dict[str, Any]) -> None:
        for sockets in list(self._agents.values()):
            await self._send(sockets, payload)

    async def to_agent(self, agent_id: int, payload: dict[str, Any]) -> None:
        await self._send(self._agents.get(agent_id, set()), payload)

    async def to_conv(self, conversation_id: int, payload: dict[str, Any]) -> None:
        await self._send(self._convs.get(conversation_id, set()), payload)


hub = Hub()
