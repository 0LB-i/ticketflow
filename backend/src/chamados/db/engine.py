"""Conexão com o PostgreSQL (SQLAlchemy 2 async + psycopg 3)."""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

# Conexões por processo (cada worker do uvicorn e o worker da fila).
POOL_SIZE = 15


def create_engine(database_url: str, *, idle_in_transaction: str = "5min") -> AsyncEngine:
    # Sem JIT: o filtro de visibilidade (vários OR EXISTS) infla o custo estimado e o PostgreSQL
    # passava ~0,7 s compilando uma consulta que roda em 30 ms (ADR 0012).
    # Prazos: uma consulta travada (plano ruim, espera de trava) não segura para sempre uma
    # conexão do pool e as travas dela. 60 s é folga sobre a mais lenta medida (o relatório de
    # 12 meses, ~4,4 s sob carga). 5 min de transação parada porque o PDF dos relatórios é
    # gerado numa thread com a transação aberta (o de 148 páginas leva ~8 s, e o ZIP de Clientes
    # geral faz um por cliente); o prazo conta cada pausa separadamente. As migrações têm engine
    # própria (migrations/env.py), sem prazo. `idle_in_transaction`: outro prazo (os testes o
    # encurtam para conferir que nada segura uma transação aberta).
    # Pool: até POOL_SIZE conexões, todas mantidas abertas depois de usadas. Com o padrão (5, mais
    # 10 temporárias), cada pico abria e fechava conexões, e abrir uma custa ~15 ms, o tempo de uma
    # requisição inteira: a cada mensagem do chat, todas as telas abertas pedem a lista e a
    # conversa ao mesmo tempo. A conta das conexões está no ARCHITECTURE.md §3.9.
    return create_async_engine(
        database_url,
        pool_size=POOL_SIZE,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={
            "options": "-c jit=off -c statement_timeout=60s"
            f" -c idle_in_transaction_session_timeout={idle_in_transaction}"
        },
    )
