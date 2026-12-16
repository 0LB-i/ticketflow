"""Cliente da ponte do WhatsApp (whatsapp-bridge/bridge.js), pelo socket Unix `bridge.sock`.

A ponte é um processo à parte (ticketflow-whatsapp.service), com a Baileys. Sem porta e sem senha:
o socket fica na pasta da ponte, que só o usuário do serviço abre.
"""

import uuid
from pathlib import Path
from typing import Any

import httpx2

from chamados.config import Settings

DOWN = "A ponte do WhatsApp não está rodando."
DISCONNECTED = "O número está desconectado do WhatsApp."
REFUSED = "A ponte do WhatsApp recusou o pedido."
FORBIDDEN = "O WhatsApp não deixou: o número precisa ser administrador do grupo."


class BridgeError(Exception):
    """A ponte não respondeu ou recusou o pedido (a mensagem vai para a tela)."""


class Bridge:
    def __init__(self, socket: Path) -> None:
        self.socket = socket

    async def _request(self, method: str, path: str, *, seconds: float = 15, **kwargs: Any) -> Any:
        transport = httpx2.AsyncHTTPTransport(uds=str(self.socket))
        try:
            async with httpx2.AsyncClient(
                transport=transport, base_url="http://ponte", timeout=seconds
            ) as client:
                response = await client.request(method, path, **kwargs)
        except httpx2.TransportError as e:
            raise BridgeError(DOWN) from e
        if response.status_code == 503:
            raise BridgeError(DISCONNECTED)
        if response.status_code == 403:
            raise BridgeError(FORBIDDEN)
        if response.status_code != 200:
            raise BridgeError(REFUSED)
        return response.json()

    async def channels(self) -> dict[uuid.UUID, dict[str, Any]]:
        """O estado de cada número na ponte (e o QR code em SVG, durante o pareamento)."""
        return {uuid.UUID(c["id"]): c for c in await self._request("GET", "/channels")}

    async def start(self, channel: uuid.UUID) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("POST", f"/channels/{channel}/start")
        return result

    async def logout(self, channel: uuid.UUID) -> None:
        await self._request("POST", f"/channels/{channel}/logout")

    async def send_text(
        self,
        channel: uuid.UUID,
        jid: str,
        text: str,
        wa_id: str,
        *,
        quoted: dict[str, Any] | None = None,
        forwarded: bool = False,
        mentions: list[str] | None = None,
    ) -> None:
        """`quoted`: a mensagem respondida (id, from_me, participant, text); `forwarded`: vai
        marcada como encaminhada; `mentions`: os jids que o texto marca com @."""
        await self._request(
            "POST",
            f"/channels/{channel}/send",
            json={
                "jid": jid,
                "text": text,
                "id": wa_id,
                "quoted": quoted,
                "forwarded": forwarded,
                "mentions": mentions,
            },
        )

    async def send_location(
        self,
        channel: uuid.UUID,
        jid: str,
        wa_id: str,
        *,
        latitude: float,
        longitude: float,
        name: str | None = None,
        quoted: dict[str, Any] | None = None,
        forwarded: bool = False,
    ) -> None:
        location = {"latitude": latitude, "longitude": longitude, "name": name}
        await self._request(
            "POST",
            f"/channels/{channel}/send",
            json={
                "jid": jid,
                "location": location,
                "id": wa_id,
                "quoted": quoted,
                "forwarded": forwarded,
            },
        )

    async def send_contact(
        self,
        channel: uuid.UUID,
        jid: str,
        wa_id: str,
        *,
        name: str,
        phone: str,
        quoted: dict[str, Any] | None = None,
        forwarded: bool = False,
    ) -> None:
        """Um contato (a ponte monta o vCard com o nome e o telefone)."""
        await self._request(
            "POST",
            f"/channels/{channel}/send",
            json={
                "jid": jid,
                "contact": {"name": name, "phone": phone},
                "id": wa_id,
                "quoted": quoted,
                "forwarded": forwarded,
            },
        )

    async def revoke(self, channel: uuid.UUID, jid: str, wa_id: str) -> None:
        """Apaga para todos uma mensagem nossa."""
        await self._request("POST", f"/channels/{channel}/revoke", json={"jid": jid, "id": wa_id})

    async def edit(self, channel: uuid.UUID, jid: str, wa_id: str, text: str) -> None:
        """Edita o texto de uma mensagem nossa."""
        await self._request(
            "POST", f"/channels/{channel}/edit", json={"jid": jid, "id": wa_id, "text": text}
        )

    async def react(
        self, channel: uuid.UUID, jid: str, target: dict[str, Any], emoji: str, wa_id: str
    ) -> None:
        """Reage à mensagem `target` ({ id, from_me, participant }) com o emoji (vazio: tira a
        reação). `wa_id`: o id da reação, que a ponte não devolve como mensagem nova."""
        await self._request(
            "POST",
            f"/channels/{channel}/react",
            json={"jid": jid, "target": target, "emoji": emoji, "id": wa_id},
        )

    async def pin(
        self, channel: uuid.UUID, jid: str, target: dict[str, Any], seconds: int, wa_id: str
    ) -> None:
        """Fixa a mensagem `target` ({ id, from_me, participant }) para todos da conversa por
        `seconds` (24 horas, 7 dias ou 30 dias; 0 desafixa). `wa_id`: o id do aviso, que a ponte
        não devolve como mensagem nova."""
        await self._request(
            "POST",
            f"/channels/{channel}/pin",
            json={"jid": jid, "target": target, "seconds": seconds, "id": wa_id},
        )

    async def avatars(self, channel: uuid.UUID, jids: list[str]) -> None:
        """Pede as fotos desses contatos e grupos: a ponte busca uma de cada vez e manda o evento
        `avatar` de cada uma."""
        await self._request("POST", f"/channels/{channel}/avatars", json={"jids": jids})

    async def info(self, channel: uuid.UUID, jid: str) -> dict[str, Any]:
        """Os dados do painel lateral: do contato, o recado (`about`); do grupo, o assunto, a
        descrição e os participantes (`jid`, `phone`, `admin`, `me`)."""
        result: dict[str, Any] = await self._request(
            "POST", f"/channels/{channel}/info", json={"jid": jid}
        )
        return result

    async def group_subject(self, channel: uuid.UUID, jid: str, subject: str) -> None:
        await self._request(
            "POST", f"/channels/{channel}/group-subject", json={"jid": jid, "subject": subject}
        )

    async def group_add(
        self, channel: uuid.UUID, jid: str, phones: list[str]
    ) -> list[dict[str, Any]]:
        """Adiciona os números ao grupo; cada um volta com o `status` do WhatsApp (200 entrou)."""
        result: list[dict[str, Any]] = await self._request(
            "POST", f"/channels/{channel}/group-add", json={"jid": jid, "phones": phones}
        )
        return result

    async def group_participants(
        self, channel: uuid.UUID, jid: str, participants: list[str], action: str
    ) -> list[dict[str, Any]]:
        """Remove, promove a admin ou tira de admin (`action`: remove, promote, demote); cada um
        volta com o `status` do WhatsApp (200 deu certo)."""
        result: list[dict[str, Any]] = await self._request(
            "POST",
            f"/channels/{channel}/group-participants",
            json={"jid": jid, "participants": participants, "action": action},
        )
        return result

    async def group_description(self, channel: uuid.UUID, jid: str, description: str) -> None:
        """Muda a descrição do grupo (vazia: apaga)."""
        await self._request(
            "POST",
            f"/channels/{channel}/group-description",
            json={"jid": jid, "description": description},
        )

    async def group_invite(self, channel: uuid.UUID, jid: str, *, reset: bool = False) -> str:
        """O código do link de convite do grupo (`reset`: um novo, e o antigo para de valer)."""
        result: dict[str, Any] = await self._request(
            "POST", f"/channels/{channel}/group-invite", json={"jid": jid, "reset": reset}
        )
        code = result.get("code")
        if not code:
            raise BridgeError(REFUSED)
        return str(code)

    async def group_invite_send(
        self, channel: uuid.UUID, jid: str, phone: str, code: str, expiration: int
    ) -> None:
        """Manda à pessoa o convite que o adicionar devolveu (a privacidade dela barrou)."""
        await self._request(
            "POST",
            f"/channels/{channel}/group-invite-send",
            json={"jid": jid, "phone": phone, "code": code, "expiration": expiration},
        )

    async def group_leave(self, channel: uuid.UUID, jid: str) -> None:
        await self._request("POST", f"/channels/{channel}/group-leave", json={"jid": jid})

    async def avatar_full(self, channel: uuid.UUID, jid: str) -> str | None:
        """Baixa a foto do contato ou do grupo em tamanho original (a do evento `avatar` é a
        miniatura): o caminho dela, relativo à pasta media; None sem foto (ou escondida)."""
        result: dict[str, Any] = await self._request(
            "POST", f"/channels/{channel}/avatar-full", json={"jid": jid}, seconds=40
        )
        return result.get("path") or None

    async def lookup(self, channel: uuid.UUID, phone: str) -> str | None:
        """O jid do número no WhatsApp (no Brasil, o celular antigo fica sem o 9); None: o número
        não tem WhatsApp."""
        result: dict[str, Any] = await self._request(
            "POST", f"/channels/{channel}/lookup", json={"phone": phone}
        )
        return result.get("jid") or None

    async def group_create(
        self, channel: uuid.UUID, subject: str, phones: list[str]
    ) -> dict[str, Any]:
        """Cria o grupo com os números: o `jid` do grupo (None: nenhum tem WhatsApp) e cada
        número com o `status` (200 entrou, 404 sem WhatsApp, 403 a privacidade barrou, com o
        `invite`)."""
        result: dict[str, Any] = await self._request(
            "POST",
            f"/channels/{channel}/group-create",
            json={"subject": subject, "phones": phones},
            seconds=60,
        )
        return result

    async def group_picture(self, channel: uuid.UUID, jid: str, path: str) -> None:
        """Troca a foto do grupo por um arquivo da pasta `media` (o caminho é relativo a ela)."""
        await self._request(
            "POST",
            f"/channels/{channel}/group-picture",
            json={"jid": jid, "path": path},
            seconds=60,
        )

    async def send_media(
        self,
        channel: uuid.UUID,
        jid: str,
        *,
        path: str,
        kind: str,
        mime: str | None,
        file_name: str | None,
        caption: str | None,
        wa_id: str,
        quoted: dict[str, Any] | None = None,
        forwarded: bool = False,
        mentions: list[str] | None = None,
    ) -> None:
        """Envia um arquivo da pasta `media` (o caminho é relativo a ela), a legenda marcando com
        @ os jids de `mentions`. Um arquivo grande leva minutos para subir ao WhatsApp: por isso
        só a fila do worker chama."""
        await self._request(
            "POST",
            f"/channels/{channel}/send-media",
            json={
                "jid": jid,
                "path": path,
                "kind": kind,
                "mime": mime,
                "file_name": file_name,
                "caption": caption,
                "id": wa_id,
                "quoted": quoted,
                "forwarded": forwarded,
                "mentions": mentions,
            },
            seconds=30 * 60,
        )

    async def events(self, wait: int) -> list[dict[str, Any]]:
        """Os eventos ainda não confirmados; sem nenhum, espera até `wait` segundos."""
        events: list[dict[str, Any]] = await self._request(
            "GET", "/events", params={"after": 0, "wait": wait}, seconds=wait + 10
        )
        return events

    async def ack(self, upto: int) -> None:
        await self._request("POST", "/events/ack", json={"upto": upto})


def get_bridge(settings: Settings) -> Bridge:
    return Bridge(settings.whatsapp_dir / "bridge.sock")


def media_dir(settings: Settings) -> Path:
    """A pasta dos arquivos do chat, dividida com a ponte (whatsapp-bridge/media.js)."""
    return settings.whatsapp_dir / "media"
