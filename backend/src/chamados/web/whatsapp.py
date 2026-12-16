"""Chat do WhatsApp (/whatsapp): as conversas dos números dos grupos da pessoa, no jeito do WhatsApp
Web, com as abas Todas e Não lidas e o filtro por etiqueta (clicar de novo na aba aberta inverte a
ordem), as etiquetas de cada número (só no TicketFlow), as conversas fixadas de cada pessoa (no
topo, na ordem que ela arrasta), a busca (a do topo da tela, aqui só no WhatsApp: conversas pelo
nome ou número e mensagens pelo texto), as fotos dos contatos e dos grupos, o envio de texto, de
arquivos (respondendo a uma mensagem), de contatos e da localização, encaminhar para outras
conversas do número, apagar para todos, editar, fixar as mensagens e os ticks. A conversa aberta
e a lista se atualizam pelos avisos do banco (SSE, `GET /whatsapp/eventos`,
`modules/whatsapp/push`), com uma reserva a cada 60 s: a conversa pela `versao` e a lista pela
impressão (`lista`), 204 sem mudança. As regras ficam em `modules/whatsapp/` (service, messages
e, nas telas ao lado, panel e tags).
"""

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, NamedTuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from markupsafe import Markup

from chamados.core.i18n import translate
from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.identity.sessions import cookie_names
from chamados.modules.internal_chat import service as internal_chat
from chamados.modules.internal_chat.models import InternalMessage
from chamados.modules.quick_replies import service as quick_replies
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp import push, service
from chamados.modules.whatsapp import tags as whatsapp_tags
from chamados.modules.whatsapp.bridge import Bridge, BridgeError, get_bridge, media_dir
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat, WhatsAppMessage
from chamados.web.formatting import format_date, format_international_phone
from chamados.web.page import LoggedPage, LoggedPageDep, PageDep, check_csrf
from chamados.web.whatsapp_text import highlight

router = APIRouter()

Field = Annotated[str, Form()]
URL = "/whatsapp"


def bridge_dep(request: Request) -> Bridge:
    return get_bridge(request.app.state.settings)


BridgeDep = Annotated[Bridge, Depends(bridge_dep)]


def contact_label(jid: str) -> str:
    """O número do contato (+55 (11) 99999-0000), quando a conversa ainda não tem nome."""
    user = jid.split("@", 1)[0]
    if jid.endswith("@s.whatsapp.net") and user.isdigit():
        return format_international_phone(user)
    return user


def chosen_mentions(raw: str) -> list[tuple[str, str]]:
    """O campo `mencoes` do envio (nas duas abas): quem a pessoa escolheu na lista do @, como
    [{"nome", "id"}] (o nome como entrou no texto; o id é o jid no WhatsApp e a pessoa no chat
    interno). Malformado, ninguém."""
    try:
        data = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [
        (d["nome"], d["id"])
        for d in data[:100]
        if isinstance(d, dict)
        and isinstance(d.get("nome"), str)
        and d["nome"].strip()
        and isinstance(d.get("id"), str)
    ]


def chat_label(chat: WhatsAppChat) -> str:
    """O nome da conversa na tela: o de exibição (só do TicketFlow), o do WhatsApp ou o número."""
    return chat.display_name or chat.name or contact_label(chat.jid)


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


class NewLine(NamedTuple):
    """A linha das não lidas, ao abrir a conversa (nas duas abas): antes da mensagem `id`, a
    primeira que a pessoa não leu, com quantas são (`total`). O whatsapp.js a mantém nas trocas do
    #mensagens enquanto a conversa fica aberta."""

    id: int
    total: int


@dataclass
class Bubble:
    message: WhatsAppMessage
    day: str | None  # o separador do dia, na primeira mensagem de cada dia
    time: str
    # O nome em cima do balão: quem do TicketFlow respondeu, ou quem mandou no grupo.
    who: str | None
    # A mensagem respondida (quando está guardada) e de quem ela é.
    reply: WhatsAppMessage | None = None
    reply_who: str | None = None
    # A primeira de uma sequência da mesma pessoa (ou do dia): leva a pontinha e o nome, e o
    # espaço maior em cima; as seguintes ficam juntas, como no WhatsApp.
    first: bool = True
    # À direita: as que a pessoa da tela mandou e as do número sem autor (pelo celular, a resposta
    # automática). As de outra pessoa do TicketFlow vão à esquerda, como num grupo, num tom mais
    # fraco do balão enviado (bg-balao-colega).
    mine: bool = True
    # As reações, como no WhatsApp: os emojis (até 3, os mais usados primeiro), quantas são e, ao
    # passar o mouse, quem reagiu com qual.
    reactions: list[str] = field(default_factory=list)
    reaction_count: int = 0
    reaction_title: str = ""


class Labels:
    """Hora e dia no fuso da máquina e no idioma da tela."""

    def __init__(self, page: LoggedPage) -> None:
        self.page = page
        self.today = datetime.now(UTC).astimezone(LOCAL_TZ).date()

    def time(self, value: datetime) -> str:
        t = value.astimezone(LOCAL_TZ)
        if self.page.locale == "en":
            return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
        return t.strftime("%H:%M")

    def day(self, value: date) -> str:
        if value == self.today:
            return self.page.t("whatsapp.hoje")
        if value == self.today - timedelta(days=1):
            return self.page.t("whatsapp.ontem")
        return format_date(self.page.locale, value)

    def when(self, value: datetime | None) -> str:
        """Na lista: a hora, se foi hoje; senão o dia."""
        if value is None:
            return ""
        local = value.astimezone(LOCAL_TZ).date()
        return self.time(value) if local == self.today else self.day(local)


def _who(page: LoggedPage, chat: WhatsAppChat, m: WhatsAppMessage) -> str | None:
    """Quem mandou: quem do TicketFlow respondeu (ou o celular), ou quem mandou no grupo."""
    if m.automatic:
        return page.t("whatsapp.respostaAutomatica")
    if m.from_me:
        return m.author.display_name if m.author else page.t("whatsapp.peloCelular")
    if chat.is_group:
        return m.sender_name or (contact_label(m.sender_jid) if m.sender_jid else None)
    return None


@dataclass
class _Sender:
    from_me: bool
    who: str | None
    jid: str | None  # só no grupo, de quem escreveu

    def same(self, other: "_Sender") -> bool:
        """A mesma pessoa. No grupo, o mesmo participante pode vir pelo LID numa mensagem e pelo
        número na outra (antes e depois de a ponte conhecer o par): aí vale o nome."""
        if (self.from_me, self.who) != (other.from_me, other.who):
            return False
        if self.jid == other.jid or not (self.jid and other.jid):
            return True
        return self.jid.endswith("@lid") != other.jid.endswith("@lid")


def _person(
    page: LoggedPage,
    chat: WhatsAppChat,
    senders: dict[str, str],
    authors: dict[int, str],
    who: str,
) -> str:
    """Quem reagiu ou fixou: a pessoa da tela ("Você"), quem da equipe fez isso pelo TicketFlow,
    o número pelo celular, o contato ou, no grupo, quem mandou (o nome que ele tem nas mensagens
    da tela, ou o número)."""
    own = whatsapp_messages.OWN + ":"
    if who.startswith(own) and who[len(own) :].isdigit():
        user_id = int(who[len(own) :])
        if user_id == page.auth.actor.user_id:
            return page.t("whatsapp.voce")
        return authors.get(user_id) or page.t("whatsapp.peloCelular")
    if whatsapp_messages.is_own(who):
        return page.t("whatsapp.peloCelular")
    if chat.is_group:
        return senders.get(who) or contact_label(who)
    return chat_label(chat)


def _reactions(
    page: LoggedPage,
    chat: WhatsAppChat,
    m: WhatsAppMessage,
    senders: dict[str, str],
    authors: dict[int, str],
    bubble: Bubble,
) -> None:
    """As reações do balão, com quem reagiu (_person)."""
    reactions = m.reactions or {}
    count: dict[str, int] = {}
    for emoji in reactions.values():
        count[emoji] = count.get(emoji, 0) + 1
    bubble.reactions = sorted(count, key=lambda e: -count[e])[:3]
    bubble.reaction_count = len(reactions)
    bubble.reaction_title = "\n".join(
        f"{_person(page, chat, senders, authors, r)}: {e}" for r, e in reactions.items()
    )


@dataclass
class PinnedView:
    """Uma mensagem da faixa das fixadas, no topo da conversa (aqui e no chat interno): de quem
    ela é e quem a fixou."""

    message: WhatsAppMessage | InternalMessage
    who: str
    by: str


def _pinned_views(
    page: LoggedPage,
    chat: WhatsAppChat,
    pins: list[WhatsAppMessage],
    messages: list[WhatsAppMessage],
    authors: dict[int, str],
) -> list[PinnedView]:
    senders = {
        m.sender_jid: m.sender_name for m in [*messages, *pins] if m.sender_jid and m.sender_name
    }
    return [
        PinnedView(
            m,
            _who(page, chat, m) or chat_label(chat),
            _person(page, chat, senders, authors, m.pinned_by or whatsapp_messages.OWN),
        )
        for m in pins
    ]


def _bubbles(
    page: LoggedPage,
    chat: WhatsAppChat,
    messages: list[WhatsAppMessage],
    replies: dict[str, WhatsAppMessage],
    authors: dict[int, str],
    new_id: int | None = None,
) -> list[Bubble]:
    """Os balões da conversa. `new_id`: a primeira não lida (a linha das não lidas fica antes
    dela, e ela começa uma sequência)."""
    labels = Labels(page)
    senders = {m.sender_jid: m.sender_name for m in messages if m.sender_jid and m.sender_name}
    bubbles = []
    previous: date | None = None
    sender: _Sender | None = None
    for m in messages:
        local = m.sent_at.astimezone(LOCAL_TZ).date()
        day = labels.day(local) if local != previous else None
        who = _who(page, chat, m)
        # Quem mandou: o lado, quem respondeu (ou o celular, a resposta automática) e, no grupo,
        # o número de quem escreveu (dois com o mesmo nome não se juntam).
        this = _Sender(m.from_me, who, m.sender_jid if chat.is_group and not m.from_me else None)
        first = day is not None or sender is None or not sender.same(this) or m.id == new_id
        mine = m.from_me and m.author_id in (None, page.auth.actor.user_id)
        bubble = Bubble(m, day, labels.time(m.sent_at), who, first=first, mine=mine)
        sender = this
        if m.reply_to_wa_id and (r := replies.get(m.reply_to_wa_id)) is not None:
            bubble.reply = r
            bubble.reply_who = _who(page, chat, r) or chat_label(chat)
        if m.reactions and not m.deleted_at:
            _reactions(page, chat, m, senders, authors, bubble)
        bubbles.append(bubble)
        previous = local
    return bubbles


FILTERS = ("todas", "nao_lidas", "grupos")  # grupos: a etiqueta fixa, de todo número
ORDERS = ("recentes", "antigas")


def _filter(value: str | None) -> str:
    """A aba da lista: Todas, Não lidas, a etiqueta fixa Grupos ou uma das do número (o id dela;
    `_render` confere que é do número)."""
    if value in FILTERS:
        return value
    tag = _uuid(value)
    return str(tag) if tag else "todas"


def _order(value: str | None) -> str:
    return value if value in ORDERS else "recentes"


def row_keys(rows: list[tuple[int, str]], context: str) -> dict[int, str]:
    """A chave de cada linha da lista (o `data-v` do <li>), na ordem: a impressão da conversa
    (service.list_state: mensagem nova, os ticks, as não lidas, a fixada, os nomes, a foto) e o
    que muda todas as linhas (`context`: o dia, que vira a hora em "Ontem"; se a pessoa é
    responsável, o menu; os filtros nos links; o token dos formulários)."""
    return {
        chat_id: hashlib.sha1(f"{md5}|{context}".encode(), usedforsecurity=False).hexdigest()[:10]
        for chat_id, md5 in rows
    }


def list_version(
    state: service.ListState,
    keys: dict[int, str],
    found: list[tuple[WhatsAppMessage, WhatsAppChat]],
    today: date,
) -> str:
    """O que a lista mostra: as linhas (`keys`, na ordem), o dia, as mensagens achadas pela busca e
    os números nas abas (as conversas não lidas do WhatsApp e do chat interno). A atualização da
    lista só volta quando muda (204 sem mudança): menos dados pela rede e a tela não se redesenha
    à toa."""
    parts = [
        today,
        list(keys.values()),
        state.manager,
        state.internal_unread,
        state.whatsapp_unread,
        *(m.id for m, _ in found),
    ]
    return hashlib.sha1(repr(parts).encode(), usedforsecurity=False).hexdigest()[:16]


# Os alvos que só precisam da conversa (o #conversa, com a busca do topo, as abas e o painel por
# fora): abrir uma conversa pela lista e o que troca as mensagens (a atualização da conversa aberta,
# enviar, apagar, editar). A lista fica na tela, sem ser montada de novo no servidor nem no
# navegador.
CONVERSATION_TARGETS = {"conversa", "mensagens"}
# A conversa pedida antes do clique (whatsapp.js, ao parar o mouse sobre ela na lista).
PRELOADED = "HX-Preloaded"
# A mais antiga na tela, depois de a pessoa carregar as anteriores (subindo até o topo): o
# whatsapp.js a manda em cada pedido que troca o #mensagens (a atualização, enviar, apagar,
# editar), e as anteriores continuam na tela.
SINCE = "HX-Desde"


def _since(page: LoggedPage) -> int | None:
    value = page.request.headers.get(SINCE, "")
    return int(value) if value.isdigit() and len(value) < 19 else None


def _count(quantas: int) -> int:
    """Quantas anteriores carregar: de 1 a `PAGE`."""
    return max(1, min(quantas, service.PAGE))


async def _render(
    page: LoggedPage,
    db: DB,
    *,
    channel_id: uuid.UUID | None = None,
    chat: WhatsAppChat | None = None,
    filtro: str = "todas",
    ordem: str = "recentes",
    q: str = "",
    only_list: bool = False,
    known_list: str | None = None,
    known_rows: str | None = None,
    known_tags: str | None = None,
    messages: list[WhatsAppMessage] | None = None,
    since: int | None = None,
    draft: str = "",
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    only_chat = not only_list and page.request.headers.get("HX-Target") in CONVERSATION_TARGETS
    if since is None:
        since = _since(page)
    channels: list[WhatsAppChannel] = []
    channel: WhatsAppChannel | None = None
    if chat is not None and only_chat:
        # Só a conversa: o número veio com ela (get_chat), na sessão; em geral, sem consulta.
        channel = await db.get(WhatsAppChannel, chat.channel_id)
    else:
        # A página inteira: os números (o seletor) e o da tela.
        channels = list(await service.visible_channels(db, page.auth.actor))
        if chat is not None:
            channel = next((c for c in channels if c.id == chat.channel_id), None)
        elif channels:
            channel = next((c for c in channels if c.public_id == channel_id), channels[0])
    # A etiqueta do filtro (a aba). A de outro número, ou apagada, vale como Todas.
    tag = None
    if channel and filtro not in FILTERS:
        tag = await whatsapp_tags.find_tag(db, channel.id, uuid.UUID(filtro))
    if filtro not in FILTERS and tag is None:
        filtro = "todas"
    # Lida antes de montar a lista: a conversa aberta já sai da aba Não lidas. Sem a lista na
    # resposta, ela se atualiza na hora (o número de não lidas dela e o da aba WhatsApp). A
    # pré-carga (o mouse parado sobre a conversa na lista, PRELOADED) não marca: quem a usa, ao
    # clicar, marca por POST …/lida.
    # Ao abrir a conversa (não na troca só do #mensagens), a linha das não lidas fica onde a
    # pessoa parou de ler; a conversa carrega até ela, se preciso (`new`: a primeira e quantas).
    list_changed = False
    new: NewLine | None = None
    if chat is not None and not only_list:
        me = page.auth.actor.user_id
        if page.request.headers.get(PRELOADED) != "true":
            count = await service.mark_read(db, chat, me)
            list_changed = only_chat and count > 0
        else:
            count = await service.unread_of(db, chat, me)
        opening = messages is None and page.request.headers.get("HX-Target") != "mensagens"
        first = await service.first_new(db, chat, me, count) if opening else None
        if messages is None:
            messages = await service.list_messages(db, chat, since=since)
        if first is not None:
            new = NewLine(first, count)
            if since is None and all(m.id != first for m in messages):
                since = await service.older_start(db, chat, first, service.NEW_CONTEXT)
                messages = await service.list_messages(db, chat, since=since)
    messages = messages or []
    # Os endereços da tela: os links da lista e das abas levam o filtro, a ordem e a busca; as
    # ações voltam para `here` (onde a tela está).
    busca = f"&q={quote(q)}" if q else ""
    suffix = f"?filtro={filtro}&ordem={ordem}{busca}"
    if chat is not None:
        here = f"{URL}/conversa/{chat.public_id}{suffix}"
    else:
        here = URL + suffix + (f"&numero={channel.public_id}" if channel else "")
    labels = Labels(page)
    screen = {
        "channel": channel,
        "chat": chat,
        "filtro": filtro,
        "ordem": ordem,
        "q": q,
        "busca": busca,
        "suffix": suffix,
        "here": here,
        "when": labels.when,
        "contact_label": contact_label,
        "chat_label": chat_label,
        "etiqueta": tag,
    }

    def with_tags(tags: list[service.TagView]) -> dict[str, object]:
        """As etiquetas do número e a versão delas, onde o filtro das abas aparece (a página, o
        _trecho.html e a lista inteira). Vêm na consulta da lista (`list_state`) ou, ao abrir uma
        conversa, com o responsável (`screen_tags`)."""
        return {**screen, "etiquetas": tags, "etiquetas_v": service.tags_version(tags)}

    if chat is not None and only_chat:
        # O "Gerenciar etiquetas" do filtro (whatsapp/_filtros.html), só dos responsáveis.
        manager, tags = await service.screen_tags(db, page.auth.actor.user_id, chat.channel_id)
        response = page.render(
            "whatsapp/_trecho.html",
            status_code=status_code,
            **with_tags(tags),
            manager=manager,
            **await _conversation(page, db, chat, messages, draft, error, since=since, new=new),
        )
        if list_changed:
            response.headers.update(LIST_CHANGED)
        return response
    # Primeiro a impressão da lista (uma consulta): sem mudança, 204 sem montá-la.
    unread, oldest_first, search = filtro == "nao_lidas", ordem == "antigas", q or None
    state = await service.list_state(
        db,
        page.auth.actor,
        channel,
        internal_chat.unread_count(page.auth.actor.user_id),
        unread=unread,
        oldest_first=oldest_first,
        search=search,
        tag=tag.id if tag else None,
        groups=filtro == "grupos",
    )
    found = await service.search_messages(db, channel, q) if channel and q else []
    csrf = page.request.cookies.get(cookie_names(page.request.app.state.settings).csrf, "")
    keys = row_keys(state.rows, f"{labels.today}|{state.manager}|{suffix}|{csrf}")
    lista = list_version(state, keys, found, labels.today)
    # As etiquetas do número mudaram (criar, renomear, trocar a cor, apagar): a lista volta
    # inteira, com o filtro das abas de agora (a etiqueta escolhida pode ter sido apagada).
    tags_changed = known_tags is not None and known_tags != service.tags_version(state.tags)
    if known_list is not None and known_list == lista and not tags_changed:
        return Response(status_code=204)  # a atualização da lista: nada mudou
    # A atualização da lista, com as linhas que a tela tem (`known_rows`): só as que mudaram
    # (whatsapp/_linhas.html; o whatsapp.js as encaixa e põe todas na ordem). Na busca e sem
    # conversas, a lista inteira.
    partial = only_list and known_rows and keys and not q and not tags_changed
    known = set(known_rows.split(".")) if partial and known_rows else None
    changed = None if known is None else [i for i, key in keys.items() if key not in known]
    rows = (
        await service.list_chats(
            db,
            channel,
            user_id=page.auth.actor.user_id,
            unread=unread,
            oldest_first=oldest_first,
            search=search,
            only=changed,
            tag=tag.id if tag else None,
            groups=filtro == "grupos",
        )
        if channel and changed != []
        else []
    )
    if known is not None:
        response = page.render(
            "whatsapp/_linhas.html",
            status_code=status_code,
            **screen,
            rows=rows,
            keys=keys,
            lista=lista,
            manager=state.manager,
            interno_nao_lidas=state.internal_unread,
            whatsapp_nao_lidas=state.whatsapp_unread,
        )
        response.headers["HX-Lista"] = "linhas"
        return response
    return page.render(
        "whatsapp/index.html",
        status_code=status_code,
        **with_tags(state.tags),
        **(
            await _conversation(
                page, db, chat, messages, draft, error, empty=only_list, since=since, new=new
            )
            if chat
            else {}
        ),
        channels=channels,
        rows=rows,
        found=found,
        keys=keys,
        lista=lista,
        # As opções do menu de cada conversa (hoje, bloquear) dependem disto.
        manager=state.manager,
        interno_nao_lidas=state.internal_unread,
        whatsapp_nao_lidas=state.whatsapp_unread,
    )


async def _conversation(
    page: LoggedPage,
    db: DB,
    chat: WhatsAppChat,
    messages: list[WhatsAppMessage],
    draft: str,
    error: str | None,
    *,
    empty: bool = False,
    since: int | None = None,
    new: NewLine | None = None,
) -> dict[str, object]:
    """O que a conversa aberta (whatsapp/_conversa.html) mostra. `empty`: na atualização da lista,
    que só usa o #conversas, sem as consultas. Trocando só o #mensagens (a atualização da conversa
    aberta, enviar, apagar, editar: `hx-select`), sem o que fica fora dele. `since`: a pessoa
    carregou as anteriores (a tela mostra desde a mais antiga dela). `new`: a linha das não
    lidas, ao abrir a conversa."""
    outside = not empty and page.request.headers.get("HX-Target") != "mensagens"
    replies = await service.replied(db, chat, messages)
    pins = [] if empty else await service.pinned_messages(db, chat)
    authors = await whatsapp_messages.reaction_authors(db, [*messages, *pins])
    return {
        "bubbles": _bubbles(page, chat, messages, replies, authors, new.id if new else None),
        "novas": new,
        # A faixa das fixadas, no topo da conversa (de todos: da equipe, do celular e do contato).
        "pins": _pinned_views(page, chat, pins, messages, authors),
        "pinned": whatsapp_messages.pinned,
        # Fixar e desafixar: a que já está no WhatsApp, como reagir.
        "can_pin": whatsapp_messages.can_pin,
        # O botão Conversar dos contatos: a conversa com ele, se já existe.
        "contact_chats": {} if empty else await service.contact_chats(db, chat, messages),
        # Chegando ao topo, carrega as anteriores; depois, a tela pede desde a mais antiga dela.
        "older": not empty and await service.has_older(db, chat, messages),
        "since": messages[0].id if since is not None and messages else None,
        "more": service.PAGE,
        # Encaminhar só aparece com outra conversa no número (a lista vem ao abrir a janela).
        "can_forward": not empty and await service.can_forward(db, chat),
        "forwardable": service.forwardable,
        # Apagar para todos: só as que a pessoa mandou, no prazo do WhatsApp.
        "can_delete": lambda m: whatsapp_messages.can_delete(m, page.auth.actor.user_id),
        # Editar: só o texto que a pessoa mandou, nos 15 minutos do WhatsApp.
        "can_edit": lambda m: whatsapp_messages.can_edit(m, page.auth.actor.user_id),
        # Reenviar: a que não foi enviada, só de quem a mandou.
        "can_resend": lambda m: whatsapp_messages.can_resend(m, page.auth.actor.user_id),
        # Reagir: a que já está no WhatsApp; o menu marca a reação do número.
        "can_react": whatsapp_messages.can_react,
        "own_reaction": whatsapp_messages.own_reaction,
        # Salvar na biblioteca de GIFs do número: o GIF com o arquivo baixado.
        "can_save_gif": whatsapp_messages.can_save_gif,
        # As mensagens rápidas da pessoa (a janela do menu Anexar e as opções do //).
        "quick_replies": (
            await quick_replies.list_for(db, page.auth.actor.user_id) if outside else []
        ),
        "version": service.version(messages, pins),
        "inline": whatsapp_messages.inline_mime,
        "draft": draft,
        "error": error,
    }


@router.get(URL)
async def whatsapp_page(
    page: LoggedPageDep,
    db: DB,
    numero: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    # Sem número do WhatsApp nos grupos da pessoa, a tela abre no chat interno.
    if not await service.visible_channels(db, page.auth.actor):
        return RedirectResponse(URL + "/interno", status_code=303)
    return await _render(
        page,
        db,
        channel_id=_uuid(numero),
        filtro=_filter(filtro),
        ordem=_order(ordem),
        q=q.strip(),
    )


@router.get(URL + "/conversa/{chat_id}")
async def chat_page(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    versao: str | None = None,
    anteriores: int | None = None,
    quantas: int = service.PAGE,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    chat = await _chat(page, db, chat_id)
    # A atualização da conversa aberta (o aviso do SSE ou a reserva de 60 s): a versão numa
    # consulta, sem carregar as mensagens.
    if versao is not None and versao == await service.current_version(db, chat, _since(page)):
        return Response(status_code=204)  # nada mudou: o HTMX não troca nada
    # Subindo até o topo (ou logo depois de abrir): mais `quantas` mensagens, até `PAGE`, antes de
    # `anteriores` (a mais antiga da tela).
    since = (
        await service.older_start(db, chat, anteriores, _count(quantas))
        if anteriores is not None
        else None
    )
    return await _render(
        page, db, chat=chat, since=since, filtro=_filter(filtro), ordem=_order(ordem), q=q.strip()
    )


@router.get(URL + "/aviso")
async def unread_badge(page: PageDep, db: DB) -> Response:
    """A bolinha do WhatsApp no menu: as conversas com mensagem não lida, do WhatsApp e do chat
    interno, perguntada a cada minuto e, na tela do chat, junto com a lista (o evento
    whatsapp-lista, que ler uma conversa e os avisos do banco disparam). O app.js soma
    o número ao da agenda no título da aba. Sem sessão, como o aviso da agenda: o 286 faz o HTMX
    parar de perguntar."""
    if page.auth is None or page.auth.user.must_change_password or page.is_client:
        return Response(status_code=286, headers={"HX-Reswap": "none"})
    count = await service.unread_total(
        db, page.auth.actor, internal_chat.unread_count(page.auth.actor.user_id)
    )
    return page.render("whatsapp/_aviso.html", count=count)


@router.get(URL + "/eventos")
async def events(request: Request, page: LoggedPageDep, db: DB) -> Response:
    """Os avisos para a tela aberta (SSE, modules/whatsapp/push.py): as conversas que mudaram nos
    números da pessoa e o chat interno dela. O whatsapp.js atualiza a lista e a conversa aberta."""
    channels = {c.id for c in await service.visible_channels(db, page.auth.actor)}
    # O stream fica aberto: a conexão do banco volta ao pool antes.
    await db.close()
    return StreamingResponse(
        push.stream(request.app.state.whatsapp_push, channels, page.auth.actor.user_id),
        media_type="text/event-stream",
        # Sem o buffer do nginx: cada aviso sai na hora.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get(URL + "/lista")
async def chat_list(
    page: LoggedPageDep,
    db: DB,
    numero: str | None = None,
    aberta: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
    lista: str | None = None,
    linhas: str | None = None,
    etiquetas: str | None = None,
) -> Response:
    """A atualização da lista de conversas: 204 quando nada mudou desde `lista`; com `linhas` (as
    chaves das linhas que a tela tem, separadas por ponto), só as que mudaram e a ordem. A conversa
    aberta vem marcada: `aberta` vem do #conversa (trocar de conversa não troca a lista, e o
    endereço dela não muda). `etiquetas`: a versão das etiquetas que o filtro das abas mostra."""
    chat = None
    if aberta:
        try:
            chat = await service.get_chat(db, page.auth.actor, _uuid(aberta) or uuid.UUID(int=0))
        except HTTPException as exc:
            # A aberta acabou de ser bloqueada: a lista vem sem ela (a conversa volta à lista).
            if exc.status_code != 404:
                raise
    return await _render(
        page,
        db,
        channel_id=_uuid(numero),
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        q=q.strip(),
        only_list=True,
        known_list=lista,
        known_rows=linhas,
        known_tags=etiquetas,
    )


# A lista se atualiza na hora (o #conversas escuta este evento, além dos avisos do SSE).
LIST_CHANGED = {"HX-Trigger": "whatsapp-lista"}


@router.post(URL + "/conversa/{chat_id}/lida")
async def read(chat_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    """Marca como lida a conversa aberta com a pré-carga (o GET dela não marca); havendo não
    lidas, a lista se atualiza."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    had_unread = await service.mark_read(db, chat, page.auth.actor.user_id)
    return Response(status_code=204, headers=LIST_CHANGED if had_unread else None)


@router.post(URL + "/fixadas/ordem")
async def reorder_pins(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    conversas: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """A nova ordem das fixadas, depois de arrastar (static/js/whatsapp.js)."""
    check_csrf(page, csrf_token)
    ids = [i for i in (_uuid(c) for c in conversas or []) if i is not None]
    await service.reorder_pins(db, page.auth.actor.user_id, ids)
    return Response(status_code=204, headers=LIST_CHANGED)


def _error(page: LoggedPage, exc: HTTPException | BridgeError) -> str:
    """A mensagem do erro no idioma da tela: a regra recusou, ou a ponte (ou o WhatsApp)."""
    if isinstance(exc, HTTPException):
        return page.api_message(exc)
    return translate(str(exc), page.locale)


async def _chat(page: LoggedPage, db: DB, chat_id: str) -> WhatsAppChat:
    """A conversa, com o acesso. A que sumiu com a tela aberta (bloqueada pelo responsável, ou
    juntada à do número pelo LID) leva a tela de volta à lista, em vez de deixá-la parada."""
    try:
        return await service.get_chat(db, page.auth.actor, _uuid(chat_id) or uuid.UUID(int=0))
    except HTTPException as exc:
        if exc.status_code == 404 and page.request.headers.get("HX-Request"):
            exc.headers = {**(exc.headers or {}), "HX-Redirect": URL}
        raise


@router.get(URL + "/conversa/{chat_id}/contatos")
async def contact_choices(chat_id: str, page: LoggedPageDep, db: DB) -> HTMLResponse:
    """Os contatos da janela Contato (o menu Anexar), quando ela abre: não vêm com a conversa."""
    chat = await _chat(page, db, chat_id)
    return page.render(
        "whatsapp/_contatos.html",
        contacts=await service.contacts(db, chat.channel_id),
        phone_of=service.phone_of,
        chat_label=chat_label,
    )


@dataclass
class SearchHit:
    """Uma mensagem achada pela busca na conversa (a lupa do topo dela): o id (o balão, m-<id>),
    quem mandou, quando e o trecho com o texto buscado em destaque."""

    id: int
    who: str
    when: str
    snippet: Markup


def search_snippet(page: LoggedPage, kind: str, body: str | None, q: str) -> Markup:
    """O trecho da mensagem achada; a de arquivo começa pelo tipo (Foto, Documento…)."""
    text = highlight(body or "", q)
    if kind == "text":
        return text
    return Markup("{} · {}").format(page.t("whatsapp.tipos." + kind), text)


@router.get(URL + "/conversa/{chat_id}/busca")
async def search_chat(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    q: str = "",
    filtro: str | None = None,
    ordem: str | None = None,
) -> HTMLResponse:
    """A busca na conversa aberta: as mensagens dela com o texto; clicar leva à mensagem."""
    chat = await _chat(page, db, chat_id)
    q = q.strip()
    labels = Labels(page)
    me = page.auth.actor.user_id
    hits = [
        SearchHit(
            m.id,
            page.t("whatsapp.voce")
            if m.from_me and m.author_id == me
            else _who(page, chat, m) or chat_label(chat),
            labels.when(m.sent_at),
            search_snippet(page, m.kind, m.body, q),
        )
        for m in (await service.search_chat(db, chat, q) if q else [])
    ]
    return page.render(
        "whatsapp/_busca_conversa.html",
        q=q,
        hits=hits,
        goto=f"{URL}/conversa/{chat.public_id}?filtro={_filter(filtro)}&ordem={_order(ordem)}",
    )


@router.get(URL + "/conversa/{chat_id}/destinos")
async def forward_choices(chat_id: str, page: LoggedPageDep, db: DB) -> HTMLResponse:
    """As conversas da janela Encaminhar, quando ela abre: não vêm com a conversa."""
    chat = await _chat(page, db, chat_id)
    return page.render(
        "whatsapp/_destinos.html",
        targets=await service.forward_targets(db, chat),
        chat_label=chat_label,
        contact_label=contact_label,
    )


async def _send_other(
    page: LoggedPage,
    db: DB,
    chat_id: str,
    csrf_token: str,
    filtro: str,
    ordem: str,
    send: Callable[[WhatsAppChat], Awaitable[object]],
) -> Response:
    """O envio da localização ou de um contato: a conversa de novo, ou o erro nela (422)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await send(chat)
    except HTTPException as exc:
        return await _render(
            page,
            db,
            chat=chat,
            filtro=_filter(filtro),
            ordem=_order(ordem),
            error=page.api_message(exc),
            status_code=422,
        )
    return await _render(page, db, chat=chat, filtro=_filter(filtro), ordem=_order(ordem))


@router.post(URL + "/conversa/{chat_id}/localizacao")
async def send_location(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    latitude: Field = "",
    longitude: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """A localização atual (as coordenadas que o navegador deu, static/js/whatsapp.js)."""
    return await _send_other(
        page,
        db,
        chat_id,
        csrf_token,
        filtro,
        ordem,
        lambda chat: whatsapp_messages.send_location(
            db, bridge, page.auth, chat, latitude, longitude
        ),
    )


@router.post(URL + "/conversa/{chat_id}/contato")
async def send_contact(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    contato: Field = "",
    nome: Field = "",
    telefone: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Um contato: um dos do número (`contato`, a conversa) ou o digitado (`nome`, `telefone`)."""
    return await _send_other(
        page,
        db,
        chat_id,
        csrf_token,
        filtro,
        ordem,
        lambda chat: whatsapp_messages.send_contact(
            db,
            bridge,
            page.auth,
            chat,
            contact_id=_uuid(contato),
            name=nome,
            phone=telefone,
        ),
    )


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/apagar")
async def delete(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Apaga para todos (some também do WhatsApp do cliente) uma mensagem que a pessoa mandou;
    devolve a conversa, com o aviso no lugar dela (ou o erro)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    error = None
    try:
        await whatsapp_messages.delete_message(db, bridge, page.auth, chat, message_id)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
    return await _render(
        page,
        db,
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        error=error,
        status_code=422 if error else 200,
    )


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/reenviar")
async def resend(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Manda de novo a mensagem que não foi enviada (o botão no balão dela, só de quem a mandou);
    devolve a conversa, com ela no fim (ou o erro)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    error = None
    try:
        await whatsapp_messages.resend_message(db, bridge, page.auth, chat, message_id)
    except HTTPException as exc:
        error = _error(page, exc)
    return await _render(
        page,
        db,
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        error=error,
        status_code=422 if error else 200,
    )


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/reagir")
async def react(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    emoji: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Reage à mensagem com o emoji, em nome do número (o mesmo de novo tira a reação); devolve a
    conversa (ou o erro)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    error = None
    try:
        await whatsapp_messages.react_message(db, bridge, page.auth, chat, message_id, emoji)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
    return await _render(
        page,
        db,
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        error=error,
        status_code=422 if error else 200,
    )


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/fixar")
async def pin(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    duracao: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Fixa a mensagem no topo da conversa, para todos, pela `duracao` escolhida em segundos (24
    horas, 7 dias ou 30 dias; "0" desafixa); devolve a conversa (ou o erro)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    error = None
    try:
        seconds = service.pin_seconds(duracao)
        await whatsapp_messages.pin_message(db, bridge, page.auth, chat, message_id, seconds)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
    return await _render(
        page,
        db,
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        error=error,
        status_code=422 if error else 200,
    )


# GIFs: a biblioteca do número ---------------------------------------------------------------------


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/salvar-gif")
async def save_gif(
    chat_id: str, message_id: int, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> Response:
    """Salva o GIF da mensagem na biblioteca do número (o menu da mensagem): 204, e a tela mostra
    o aviso; no erro, o texto dele."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    media = media_dir(page.request.app.state.settings)
    try:
        await whatsapp_messages.save_gif(db, media, page.auth, chat, message_id)
    except HTTPException as exc:
        return Response(page.api_message(exc), status_code=exc.status_code)
    return Response(status_code=204)


async def _gif_list(page: LoggedPage, db: DB, chat: WhatsAppChat) -> HTMLResponse:
    return page.render(
        "whatsapp/_gifs.html",
        chat=chat,
        gifs=await whatsapp_messages.channel_gifs(db, chat.channel_id),
    )


@router.get(URL + "/conversa/{chat_id}/gifs")
async def gif_choices(chat_id: str, page: LoggedPageDep, db: DB) -> HTMLResponse:
    """Os GIFs do painel, quando ele abre: não vêm com a conversa."""
    return await _gif_list(page, db, await _chat(page, db, chat_id))


@router.get(URL + "/conversa/{chat_id}/gifs/{gif_id}")
async def gif_file(chat_id: str, gif_id: int, page: LoggedPageDep, db: DB) -> FileResponse:
    """O arquivo de um GIF da biblioteca, com o acesso da conversa."""
    chat = await _chat(page, db, chat_id)
    media = media_dir(page.request.app.state.settings)
    path = await whatsapp_messages.gif_file(db, media, chat, gif_id)
    # A cópia de um GIF nunca muda (o nome é o hash do conteúdo).
    headers = {"Cache-Control": "private, max-age=31536000, immutable"}
    return FileResponse(path, media_type=whatsapp_messages.GIF_MIME, headers=headers)


@router.post(URL + "/conversa/{chat_id}/gifs/{gif_id}/remover")
async def remove_gif(
    chat_id: str, gif_id: int, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> HTMLResponse:
    """Tira o GIF da biblioteca do número; devolve a lista do painel."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    media = media_dir(page.request.app.state.settings)
    await whatsapp_messages.remove_gif(db, media, chat, gif_id)
    return await _gif_list(page, db, chat)


@router.post(URL + "/conversa/{chat_id}/gif")
async def send_gif(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    gif: Field = "",
    responde: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Envia o GIF escolhido no painel (respondendo, com `responde`); devolve a conversa."""
    media = media_dir(page.request.app.state.settings)
    # Só 0-9 (o isdigit() aceita "²", que o int() recusa) e cabe no bigint.
    reply_to = int(responde) if _is_id(responde) else None
    return await _send_other(
        page,
        db,
        chat_id,
        csrf_token,
        filtro,
        ordem,
        lambda chat: whatsapp_messages.send_gif(
            db, media, page.auth, chat, int(gif) if _is_id(gif) else 0, reply_to
        ),
    )


def _is_id(value: str) -> bool:
    return value.isascii() and value.isdigit() and len(value) < 19


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/encaminhar")
async def forward(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
    para: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Encaminha para as conversas escolhidas na janela (do mesmo número) e volta para a conversa
    (`volta`), com o aviso."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    ids = [i for i in (_uuid(c) for c in para or []) if i is not None]
    # Só endereços da própria tela (nada de redirecionar para outro site).
    url = volta if volta.startswith(URL) and "//" not in volta else f"{URL}/conversa/{chat_id}"
    response = RedirectResponse(url, status_code=303)
    try:
        n = await whatsapp_messages.forward(db, page.auth, chat, message_id, ids)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("whatsapp.encaminhada", n=n)))
    return response


@router.get(URL + "/conversa/{chat_id}/foto")
async def avatar(
    chat_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    original: bool = False,
) -> FileResponse:
    """A foto do contato ou do grupo: a miniatura do WhatsApp (a lista, o painel) ou, com
    `original` (abrir a foto para ver, com zoom), em tamanho original, que a ponte baixa na
    primeira vez. A URL leva `?v=` com o hash da miniatura (`avatar_hash`): muda com a foto, então
    o navegador a guarda sem perguntar de novo, como a do perfil. Sem a original (a ponte fora do
    ar), a miniatura, sem guardar: da próxima vez tenta de novo."""
    chat = await _chat(page, db, chat_id)
    media = media_dir(request.app.state.settings)
    path = whatsapp_messages.inside_media(media, chat.avatar_path)
    cache = "private, max-age=31536000, immutable"
    if original:
        full = await whatsapp_messages.avatar_original(db, bridge, media, chat, path)
        if full is None:
            cache = "no-store"
        path = full or path
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": cache})


@router.get(URL + "/conversa/{chat_id}/arquivo/{message_id}")
async def media(
    chat_id: str,
    message_id: int,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    baixar: bool = False,
) -> FileResponse:
    """O arquivo de uma mensagem, com o acesso da conversa. Foto, vídeo, áudio e PDF dos tipos
    que o navegador mostra abrem na tela; o resto (e todo o resto do cliente) só baixa. Com `baixar`
    (o Baixar da mensagem), até a foto baixa."""
    chat = await _chat(page, db, chat_id)
    media = media_dir(request.app.state.settings)
    message, path = await whatsapp_messages.chat_media(db, media, chat, message_id)
    show = whatsapp_messages.inline_mime(message.mime_type)
    return FileResponse(
        path,
        media_type=show or "application/octet-stream",
        filename=whatsapp_messages.download_name(message.file_name, path, message.mime_type),
        content_disposition_type="inline" if show and not baixar else "attachment",
        # O arquivo de uma mensagem nunca muda: rolar ou reabrir a conversa não baixa de novo.
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.post(URL + "/conversa/{chat_id}/enviar")
async def send(
    chat_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    texto: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
    responde: Field = "",
    edita: Field = "",
    mencoes: Field = "",
    arquivos: Annotated[list[UploadFile] | None, File()] = None,
    gravacao: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """Envia o texto, os arquivos ou o áudio gravado (`gravacao`, como mensagem de voz); com
    `edita` (a mensagem escolhida no menu), edita o texto dela em vez de enviar outra.
    `mencoes`: quem a pessoa marcou pela lista do @ (o @nome vira @ e os dígitos do jid)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    chosen = [f for f in arquivos or [] if f.filename]
    reply_to = int(responde) if responde.isdigit() else None
    text, mentions = service.mark_mentions(
        texto,
        [
            service.Mention(name, jid.partition("@")[0], jid)
            for name, jid in chosen_mentions(mencoes)
            if service.MENTION_JID.fullmatch(jid)
        ],
    )
    try:
        if edita.isdigit():
            await whatsapp_messages.edit_message(db, bridge, page.auth, chat, int(edita), texto)
        elif gravacao is not None and gravacao.filename:
            recorded = whatsapp_messages.Upload(
                gravacao.filename, gravacao.content_type, gravacao.file
            )
            media = media_dir(request.app.state.settings)
            await whatsapp_messages.send_voice(db, media, page.auth, chat, recorded, reply_to)
        elif chosen:
            uploads = [
                whatsapp_messages.Upload(f.filename or "", f.content_type, f.file) for f in chosen
            ]
            media = media_dir(request.app.state.settings)
            await whatsapp_messages.send_files(
                db, media, page.auth, chat, uploads, text, reply_to, mentions
            )
        else:
            await whatsapp_messages.send_text(
                db, bridge, page.auth, chat, text, reply_to, mentions=mentions
            )
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
        return await _render(
            page,
            db,
            chat=chat,
            filtro=_filter(filtro),
            ordem=_order(ordem),
            draft=texto,
            error=error,
            status_code=422,
        )
    return await _render(page, db, chat=chat, filtro=_filter(filtro), ordem=_order(ordem))
