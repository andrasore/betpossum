"""Postgres read store for the stats read model.

Owns a single table, ``stats_settlements`` — one row per settled bet, keyed by
``bet_id`` so redelivery of the durable ``bets.settled`` event is idempotent
(ON CONFLICT DO NOTHING). Nothing here reads Core's or Odds' tables; the event
is the only input.
"""

from __future__ import annotations

import os
from types import TracebackType
from typing import ClassVar

from sqlalchemy import BigInteger, Numeric, Text, cast, func, text
from sqlalchemy import select as sa_select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped
from sqlmodel import Column, Field, SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from aggregate import SettlementRow

from .base import LeaderboardEntry, StatsStorage


class Settlement(SQLModel, table=True):
    __tablename__ = "stats_settlements"  # pyright: ignore[reportAssignmentType]

    bet_id: str = Field(sa_column=Column(Text, primary_key=True))
    user_id: str = Field(sa_column=Column(Text, nullable=False, index=True))
    user_name: str | None = Field(default=None, sa_column=Column(Text))
    settled_at: int = Field(sa_column=Column(BigInteger, nullable=False))
    stake_cents: int = Field(sa_column=Column(BigInteger, nullable=False))
    # Signed: +profit on a win, -stake on a loss.
    profit_cents: int = Field(sa_column=Column(BigInteger, nullable=False))


class _LeaderboardBase(DeclarativeBase):
    """Own metadata: ``UserTotals`` is a read-only projection, never DDL."""


_user_totals = (
    sa_select(
        col(Settlement.user_id),
        # Aggregates: no mapped column describes these, so their result types
        # come from SQLAlchemy's ``func`` typing (``max[str | None]``,
        # ``sum[int]``, ``count``) and land in the subquery's columns. The sums
        # are cast back to bigint because Postgres widens ``sum(bigint)`` to
        # ``numeric``, which asyncpg returns as ``Decimal`` — the entries below
        # must stay integer cents.
        func.max(Settlement.user_name).label("user_name"),
        func.sum(Settlement.stake_cents).cast(BigInteger).label("stake_cents"),
        func.sum(Settlement.profit_cents).cast(BigInteger).label("profit_cents"),
        func.count().label("settled_count"),
    )
    .group_by(col(Settlement.user_id))
    .subquery("user_totals")
)


class UserTotals(_LeaderboardBase):
    """One row per user, aggregated in SQL.

    Mapped to the ``_user_totals`` subquery rather than a table, so
    ``select(UserTotals)`` is an ordinary entity select: SQLModel's
    ``session.exec()`` accepts it and pyright resolves every attribute to its
    column type. Columns are annotation-only (re-declaring them under
    ``__table__`` is an error); the subquery has no primary key, hence the
    explicit ``primary_key`` arg.
    """

    __table__ = _user_totals
    __mapper_args__ = {"primary_key": [_user_totals.c.user_id]}

    user_id: Mapped[str]
    user_name: Mapped[str | None]
    stake_cents: Mapped[int]
    profit_cents: Mapped[int]
    settled_count: Mapped[int]


def _async_dsn(dsn: str) -> str:
    """Point SQLAlchemy at the asyncpg driver regardless of the URL scheme."""
    for scheme in ("postgresql+asyncpg://", "postgresql://", "postgres://"):
        if dsn.startswith(scheme):
            return "postgresql+asyncpg://" + dsn[len(scheme) :]
    return dsn


class PostgresStorage(StatsStorage):
    name: ClassVar[str] = "postgres"

    def __init__(self, dsn: str, schema: str | None = None):
        self._dsn = _async_dsn(dsn)
        # Tables live in this Postgres schema of the shared `betting` DB; None
        # (tests) leaves the default `public` search_path untouched.
        self._schema = schema
        self._engine: AsyncEngine | None = None
        self._session: async_sessionmaker[AsyncSession] | None = None

    @classmethod
    def from_env(cls) -> PostgresStorage:
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            raise RuntimeError("DATABASE_URL is required")
        return cls(dsn=dsn, schema=os.environ.get("DB_SCHEMA") or None)

    async def __aenter__(self) -> PostgresStorage:
        connect_args = (
            {"server_settings": {"search_path": self._schema}} if self._schema else {}
        )
        self._engine = create_async_engine(
            self._dsn, pool_size=4, max_overflow=0, connect_args=connect_args
        )
        self._session = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = self._session = None

    async def init_schema(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            if self._schema:
                # infra's init.sql already creates it; idempotent self-provision
                # keeps the search_path target present even on a bare DB.
                await conn.execute(
                    text(f'CREATE SCHEMA IF NOT EXISTS "{self._schema}"')
                )
            await conn.run_sync(SQLModel.metadata.create_all)

    def _sessions(self) -> async_sessionmaker[AsyncSession]:
        assert self._session is not None, "store used before startup"
        return self._session

    async def record_settlement(
        self,
        *,
        bet_id: str,
        user_id: str,
        user_name: str | None,
        settled_at: int,
        stake_cents: int,
        profit_cents: int,
    ) -> None:
        """Upsert a settlement; a duplicate bet_id is a no-op (exactly-once)."""
        stmt = (
            pg_insert(Settlement)
            .values(
                bet_id=bet_id,
                user_id=user_id,
                user_name=user_name,
                settled_at=settled_at,
                stake_cents=stake_cents,
                profit_cents=profit_cents,
            )
            .on_conflict_do_nothing(index_elements=["bet_id"])
        )
        async with self._sessions()() as session:
            await session.exec(stmt)  # pyright: ignore[reportCallIssue, reportUnknownMemberType]
            await session.commit()

    async def user_rows(self, user_id: str) -> list[SettlementRow]:
        stmt = (
            select(Settlement)
            .where(col(Settlement.user_id) == user_id)
            .order_by(col(Settlement.settled_at))
        )
        async with self._sessions()() as session:
            rows = (await session.exec(stmt)).all()
        return [
            SettlementRow(
                settled_at=r.settled_at,
                stake_cents=r.stake_cents,
                profit_cents=r.profit_cents,
            )
            for r in rows
        ]

    async def leaderboard(
        self, *, min_settled: int, limit: int
    ) -> list[LeaderboardEntry]:
        # Aggregate, filter and rank in SQL. Ordering is the ROI ratio, so the
        # LIMIT is applied to the right rows; ``nullif`` keeps a zero stake from
        # dividing by zero (falls back to 0, matching the Python rounding
        # below), and ``user_id`` breaks ratio ties deterministically.
        roi_ratio = func.coalesce(
            cast(col(UserTotals.profit_cents), Numeric)
            / func.nullif(col(UserTotals.stake_cents), 0),
            0,
        )
        stmt = (
            select(UserTotals)
            .where(col(UserTotals.settled_count) >= min_settled)
            .order_by(roi_ratio.desc(), col(UserTotals.user_id))
            .limit(limit)
        )
        async with self._sessions()() as session:
            rows = (await session.exec(stmt)).all()

        return [
            LeaderboardEntry(
                userId=r.user_id,
                userName=r.user_name,
                roiPct=round(r.profit_cents / r.stake_cents * 100, 2)
                if r.stake_cents > 0
                else 0.0,
                netProfitCents=r.profit_cents,
                settledCount=r.settled_count,
            )
            for r in rows
        ]
