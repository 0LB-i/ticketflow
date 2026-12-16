"""Telas do painel lateral de uma conversa do WhatsApp (os dados, o cliente, o nome de exibição,
fixar, silenciar, bloquear e a administração do grupo) e do + da lista (nova conversa e novo grupo).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
    Response,
)

from chamados.core.i18n import translate
from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.clients.models import Client
from chamados.modules.tickets import queries as ticket_queries
from chamados.modules.tickets.schemas import TicketListItem
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp import panel as whatsapp_panel
from chamados.modules.whatsapp import service
from chamados.modules.whatsapp import tags as whatsapp_tags
from chamados.modules.whatsapp.bridge import Bridge, BridgeError, media_dir
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat, WhatsAppMessage
from chamados.web.formatting import format_date, format_number
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf
from chamados.web.tickets import ACTIVE_KINDS
from chamados.web.whatsapp import (
    LIST_CHANGED,
    URL,
    BridgeDep,
    Field,
    Labels,
    _chat,
    _error,
    _uuid,
    chat_label,
    contact_label,
)
from chamados.web.whatsapp_text import links

router = APIRouter()


@router.post(URL + "/conversa/{chat_id}/fixar")
async def toggle_pin(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    fixar: Field = "1",
) -> Response:
    """Fixa (ou, com `fixar=0`, desafixa) a conversa no topo da lista de quem clicou."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    if fixar == "0":
        await service.unpin(db, page.auth.actor.user_id, chat)
    else:
        await service.pin(db, page.auth.actor.user_id, chat)
    if page.request.headers.get("HX-Request"):
        return Response(status_code=204, headers=LIST_CHANGED)
    return RedirectResponse(f"{URL}/conversa/{chat.public_id}", status_code=303)


@router.post(URL + "/conversa/{chat_id}/silenciar")
async def toggle_mute(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    duracao: Field = "",
) -> Response:
    """Silencia a conversa para quem clicou pela `duracao` em segundos (8 horas, 1 semana ou "0",
    sempre; a janela do menu da conversa na lista); sem `duracao`, tira o silêncio."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    if duracao:
        await service.mute(db, page.auth.actor.user_id, chat, service.mute_seconds(duracao))
    else:
        await service.unmute(db, page.auth.actor.user_id, chat)
    if page.request.headers.get("HX-Request"):
        return Response(status_code=204, headers=LIST_CHANGED)
    return RedirectResponse(f"{URL}/conversa/{chat.public_id}", status_code=303)


# Painel lateral (o nome da conversa no topo abre): os dados do contato ou do grupo, o nome de
# exibição e, no grupo, renomear, adicionar participantes e trocar a foto. As ações devolvem o
# painel de novo, com o aviso, e atualizam a lista e o nome no topo. Com erro, ou depois de
# adicionar, o campo da ação (`editing`) volta aberto.


async def _panel(
    page: LoggedPage,
    db: DB,
    bridge: Bridge,
    chat: WhatsAppChat,
    *,
    ok: str | None = None,
    error: str | None = None,
    added: list[whatsapp_panel.Added] | None = None,
    editing: str | None = None,
    changed: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    info = await whatsapp_panel.chat_info(db, bridge, chat)
    if info.error:
        info.error = translate(info.error, page.locale)
    clients = await service.chat_clients(db, chat)
    manager = await service.is_manager(db, page.auth.user.id, chat.channel_id)
    # O atalho "Adicionar este telefone a um cliente": a conversa individual com o telefone do
    # Brasil que não bate com nenhum cliente, para quem edita clientes.
    phone = service.phone_for_client(chat) if not clients and page.can("client.manage") else None
    active = list(await service.active_clients(db)) if manager or phone else []
    options = list(active) if manager else []
    # O escolhido que foi inativado continua na lista (senão, salvar o trocaria sem querer).
    options += [c for c in clients if chat.client_id == c.id and c not in options]
    response = page.render(
        "whatsapp/_painel.html",
        status_code=status_code,
        chat=chat,
        info=info,
        clients=clients,
        manager=manager,
        client_options=options,
        phone=phone,
        phone_clients=active if phone else [],
        tickets=await _client_tickets(page, db, clients),
        tickets_shown=TICKETS_SHOWN,
        etiquetas=await whatsapp_tags.tags(db, chat.channel_id),
        chat_etiquetas=(await whatsapp_tags.chat_tags(db, [chat.id])).get(chat.id, []),
        photos=await whatsapp_messages.media_messages(db, chat, ("image",), 4),
        # O número de "fotos e arquivos": o que a galeria tem nas abas Mídia e Documentos.
        media_total=await whatsapp_messages.media_count(
            db, chat, (*whatsapp_messages.MEDIA_KINDS, "document")
        ),
        ok=ok,
        error=error,
        added=added or [],
        editing=editing,
        changed=changed,
        contact_label=contact_label,
        chat_label=chat_label,
        # A data simples, sem o "Hoje" da conversa: "04/12/2026".
        day=lambda value: format_date(page.locale, value.astimezone(LOCAL_TZ).date()),
        number=lambda value: format_number(page.locale, value),
    )
    if changed:
        response.headers.update(LIST_CHANGED)
    return response


TICKETS_SHOWN = 5


async def _client_tickets(page: LoggedPage, db: DB, clients: list[Client]) -> list[TicketListItem]:
    """Os chamados em andamento (aberto, aguardando, entregue) dos clientes da conversa que a
    pessoa vê, na ordem da fila Todos: um a mais que os do painel, para ele saber se há mais."""
    if not clients:
        return []
    found = await ticket_queries.list_page(
        db,
        page.auth,
        view="all",
        team=None,
        assignee=None,
        kinds=ACTIVE_KINDS,
        q=None,
        limit=TICKETS_SHOWN + 1,
        cursor=None,
        clients=[c.public_id for c in clients],
    )
    return found.items


@router.get(URL + "/conversa/{chat_id}/dados")
async def panel(chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep) -> HTMLResponse:
    return await _panel(page, db, bridge, await _chat(page, db, chat_id))


@router.get(URL + "/conversa/{chat_id}/mencoes")
async def mentionable(chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep) -> HTMLResponse:
    """Quem dá para marcar com @ no grupo: o whatsapp.js pede ao digitar o primeiro @ da
    conversa. O texto leva @ e os dígitos do jid (o WhatsApp mostra o nome)."""
    chat = await _chat(page, db, chat_id)
    people = [
        (
            p.jid,
            p.name or contact_label(p.phone or p.jid),
            contact_label(p.phone) if p.phone and p.name else "",
        )
        for p in await whatsapp_panel.mentionable(db, bridge, chat)
    ]
    return page.render("whatsapp/_mencoes.html", people=people)


GALLERY_TABS = ("midia", "documentos", "links")


@router.get(URL + "/conversa/{chat_id}/midia")
async def gallery(chat_id: str, page: LoggedPageDep, db: DB, aba: str = "") -> HTMLResponse:
    """Mídia, documentos e links da conversa (o painel troca para a galeria): as fotos e os
    vídeos, os documentos e os endereços das mensagens, os mais recentes primeiro."""
    chat = await _chat(page, db, chat_id)
    tab = aba if aba in GALLERY_TABS else "midia"
    messages: list[WhatsAppMessage] = []
    found: list[tuple[str, str, WhatsAppMessage]] = []
    if tab == "midia":
        messages = list(
            await whatsapp_messages.media_messages(db, chat, whatsapp_messages.MEDIA_KINDS)
        )
    elif tab == "documentos":
        messages = list(await whatsapp_messages.media_messages(db, chat, ("document",)))
    else:
        for m in await whatsapp_messages.messages_with_links(db, chat):
            found += [(url, href, m) for url, href in links(m.body or "")]
    labels = Labels(page)
    return page.render(
        "whatsapp/_galeria.html",
        chat=chat,
        tab=tab,
        messages=messages,
        links=found[: whatsapp_messages.GALLERY],
        inline=whatsapp_messages.inline_mime,
        day=lambda value: labels.day(value.astimezone(LOCAL_TZ).date()),
    )


@router.post(URL + "/conversa/{chat_id}/nao-lida")
async def unread(
    chat_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = "", volta: Field = ""
) -> Response:
    """Marca como não lida para quem clicou (o painel) e sai da conversa, como o WhatsApp: aberta,
    ela seria lida de novo. A tela volta para onde estava, ou para a lista do número."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    await service.mark_unread(db, chat, page.auth.actor.user_id)
    return _leave(page, await _back(db, chat, volta))


@router.post(URL + "/conversa/{chat_id}/telefone-cliente")
async def phone_to_client(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    cliente: Field = "",
) -> HTMLResponse:
    """Põe o telefone da conversa no cadastro do cliente escolhido (o atalho do painel)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        client = await service.add_phone_to_client(
            db, page.auth, page.request, chat, _uuid(cliente) or uuid.UUID(int=0)
        )
    except HTTPException as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="telefone"
        )
    ok = page.t("whatsapp.painel.telefoneSalvo", cliente=client.trade_name or client.name)
    return await _panel(page, db, bridge, chat, ok=ok)


@router.get(URL + "/novo-grupo/contatos")
async def new_group_contacts(page: LoggedPageDep, db: DB, numero: str = "") -> HTMLResponse:
    """Os contatos do número na janela Novo grupo, quando ela abre."""
    channel = await whatsapp_panel.visible_channel(db, page.auth.actor, _uuid(numero))
    return page.render(
        "whatsapp/_novo.html",
        part="contatos",
        contacts=await service.contacts(db, channel.id),
        phone_of=service.phone_of,
        chat_label=chat_label,
    )


@router.post(URL + "/nova-conversa")
async def new_chat(
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numero: Field = "",
    telefone: Field = "",
    nome: Field = "",
) -> Response:
    """Abre a conversa com um número (a nova entra na lista com a primeira mensagem)."""
    check_csrf(page, csrf_token)
    try:
        channel = await whatsapp_panel.visible_channel(db, page.auth.actor, _uuid(numero))
        chat = await whatsapp_panel.start_chat(db, bridge, channel, telefone, nome)
    except (HTTPException, BridgeError) as exc:
        return page.render("whatsapp/_novo.html", part="erro", error=_error(page, exc))
    return _leave(page, f"{URL}/conversa/{chat.public_id}")


@router.post(URL + "/novo-grupo")
async def new_group(
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numero: Field = "",
    nome: Field = "",
    numeros: Field = "",
    foto: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """Cria o grupo (com a foto, se veio) e abre a conversa dele. Se alguém não entrou, ou a foto
    não foi, a janela mostra (com Enviar convite, para quem a privacidade barrou) no lugar do
    formulário."""
    check_csrf(page, csrf_token)
    photo = (
        whatsapp_messages.Upload(foto.filename, foto.content_type, foto.file)
        if foto is not None and foto.filename
        else None
    )
    try:
        channel = await whatsapp_panel.visible_channel(db, page.auth.actor, _uuid(numero))
        media = media_dir(request.app.state.settings)
        new = await whatsapp_panel.create_group(db, bridge, media, channel, nome, numeros, photo)
    except (HTTPException, BridgeError) as exc:
        return page.render("whatsapp/_novo.html", part="erro", error=_error(page, exc))
    chat = new.chat
    url = f"{URL}/conversa/{chat.public_id}"
    if not new.photo_error and all(a.status == "200" for a in new.added):
        return _leave(page, url)
    response = page.render(
        "whatsapp/_novo.html",
        part="criado",
        chat=chat,
        added=new.added,
        photo_error=new.photo_error and translate(new.photo_error, page.locale),
        url=url,
        chat_label=chat_label,
    )
    response.headers.update(
        {"HX-Retarget": "#novo-grupo-conteudo", "HX-Reswap": "innerHTML", **LIST_CHANGED}
    )
    return response


@router.post(URL + "/conversa/{chat_id}/nome-exibicao")
async def display_name(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    nome: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.set_display_name(db, chat, nome)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="nome"
        )
    ok = page.t("whatsapp.painel.nomeSalvo")
    return await _panel(page, db, bridge, chat, ok=ok, changed=True)


@router.post(URL + "/conversa/{chat_id}/cliente")
async def chat_client(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    cliente: Field = "",
) -> HTMLResponse:
    """O cliente da conversa (só os responsáveis pelo número): o que a assistente de IA pode
    citar nela. Vazio volta ao do telefone."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    client = (_uuid(cliente) or uuid.UUID(int=0)) if cliente else None
    try:
        await service.set_chat_client(db, page.auth, page.request, chat, client)
    except HTTPException as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="cliente"
        )
    return await _panel(page, db, bridge, chat, ok=page.t("whatsapp.painel.clienteSalvo"))


@router.post(URL + "/conversa/{chat_id}/grupo/nome")
async def group_name(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    nome: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.rename_group(db, bridge, chat, nome)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="grupo"
        )
    ok = page.t("whatsapp.painel.grupoRenomeado")
    return await _panel(page, db, bridge, chat, ok=ok, changed=True)


@router.post(URL + "/conversa/{chat_id}/grupo/participantes")
async def group_add(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numeros: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        added = await whatsapp_panel.add_to_group(db, bridge, chat, numeros)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page,
            db,
            bridge,
            chat,
            error=_error(page, exc),
            status_code=422,
            editing="participantes",
        )
    return await _panel(page, db, bridge, chat, added=added, editing="participantes")


@router.post(URL + "/conversa/{chat_id}/grupo/convidar")
async def group_invite_send(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numero: Field = "",
    codigo: Field = "",
    vence: Field = "",
) -> HTMLResponse:
    """Manda o convite a quem a privacidade não deixou adicionar (o botão no resultado do
    Adicionar): só a linha dessa pessoa muda, e o resultado das outras continua na tela."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.send_group_invite(db, bridge, chat, numero, codigo, vence)
    except (HTTPException, BridgeError) as exc:
        return page.render("whatsapp/_convite_enviado.html", error=_error(page, exc))
    return page.render("whatsapp/_convite_enviado.html", error=None)


@router.get(URL + "/conversa/{chat_id}/grupo/convite")
async def group_invite_link(
    chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep
) -> HTMLResponse:
    """O link de convite do grupo (o painel pede quando a pessoa abre "Link de convite")."""
    chat = await _chat(page, db, chat_id)
    return await _invite(page, db, bridge, chat)


@router.post(URL + "/conversa/{chat_id}/grupo/convite/redefinir")
async def group_invite_reset(
    chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep, csrf_token: Field = ""
) -> HTMLResponse:
    """Um link de convite novo: o antigo para de funcionar."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    return await _invite(page, db, bridge, chat, reset=True)


async def _invite(
    page: LoggedPage, db: DB, bridge: Bridge, chat: WhatsAppChat, *, reset: bool = False
) -> HTMLResponse:
    link, error = None, None
    try:
        link = await whatsapp_panel.invite_link(db, bridge, chat, reset=reset)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
    return page.render(
        "whatsapp/_convite_link.html", chat=chat, link=link, reset=reset, error=error
    )


@router.post(URL + "/conversa/{chat_id}/grupo/descricao")
async def group_description(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    descricao: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.set_group_description(db, bridge, chat, descricao)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="descricao"
        )
    ok = page.t("whatsapp.painel.descricaoSalva")
    return await _panel(page, db, bridge, chat, ok=ok)


@router.post(URL + "/conversa/{chat_id}/grupo/participante")
async def group_participant(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    participante: Field = "",
    acao: Field = "",
) -> HTMLResponse:
    """Tira do grupo, promove a admin ou tira de admin (o menu de cada participante)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.change_participant(
            db, bridge, page.auth, page.request, chat, participante, acao
        )
    except (HTTPException, BridgeError) as exc:
        return await _panel(page, db, bridge, chat, error=_error(page, exc), status_code=422)
    ok = page.t(f"whatsapp.painel.participanteFeito.{acao}")
    return await _panel(page, db, bridge, chat, ok=ok)


@router.post(URL + "/conversa/{chat_id}/grupo/sair")
async def group_leave(
    chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep, csrf_token: Field = ""
) -> HTMLResponse:
    """O número sai do grupo (só os responsáveis): a conversa fica, com o aviso no painel."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.leave_group(db, bridge, page.auth, page.request, chat)
    except (HTTPException, BridgeError) as exc:
        return await _panel(page, db, bridge, chat, error=_error(page, exc), status_code=422)
    return await _panel(page, db, bridge, chat, ok=page.t("whatsapp.painel.saiuDoGrupo"))


@router.post(URL + "/conversa/{chat_id}/grupo/foto")
async def group_picture(
    chat_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    foto: Annotated[UploadFile | None, File()] = None,
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        upload = (
            whatsapp_messages.Upload(foto.filename, foto.content_type, foto.file)
            if foto is not None and foto.filename
            else None
        )
        media = media_dir(request.app.state.settings)
        await whatsapp_panel.set_group_picture(db, bridge, media, chat, upload)
    except (HTTPException, BridgeError) as exc:
        return await _panel(page, db, bridge, chat, error=_error(page, exc), status_code=422)
    ok = page.t("whatsapp.painel.fotoTrocada")
    return await _panel(page, db, bridge, chat, ok=ok)


@router.post(URL + "/conversa/{chat_id}/bloquear")
async def block(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
) -> Response:
    """Bloqueia a conversa (só os responsáveis pelo número; o menu da conversa na lista): ela some
    da lista e a tela volta para onde estava (`volta`), ou para a lista do número, se era a
    conversa aberta. O aviso aparece na volta."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    await service.block_chat(db, page.auth, page.request, chat)
    response = _leave(page, await _back(db, chat, volta))
    page.flash(response, ("success", page.t("whatsapp.bloqueada")))
    return response


async def _back(db: DB, chat: WhatsAppChat, volta: str) -> str:
    """Para onde a tela volta ao sair da conversa (bloquear, marcar como não lida): `volta`, onde
    ela estava, se não é a própria conversa; senão, a lista do número."""
    channel = await db.get(WhatsAppChannel, chat.channel_id)
    url = f"{URL}?numero={channel.public_id}" if channel else URL
    # Só endereços da própria tela (nada de redirecionar para outro site).
    if volta.startswith(URL) and "//" not in volta and str(chat.public_id) not in volta:
        url = volta
    return url


def _leave(page: LoggedPage, url: str) -> Response:
    if page.request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)
