import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    Sequence,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class HumanStatus(enum.StrEnum):
    ok = "ok"
    blocked = "blocked"


class SealStatus(enum.StrEnum):
    valid = "valid"
    blocked = "blocked"


class ReportStatus(enum.StrEnum):
    open = "open"  # pledge frozen, challenge window running
    disputed = "disputed"  # the human objected, waiting for arbitration
    upheld = "upheld"  # pledge forfeited, seal blocked
    rejected = "rejected"  # reporter lost the bond, pledge is free again


ACTIVE_REPORT = (ReportStatus.open, ReportStatus.disputed)

# Hands out status list positions. A plain sequence rather than an identity
# column, so the demo's TRUNCATE ... RESTART IDENTITY leaves it alone: a seal
# from before a reset must never point at the entry of a newer seal.
STATUS_INDEX = Sequence("seal_status_index", metadata=Base.metadata)


class Human(Base):
    __tablename__ = "human"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # SHA-256 of the account key. The key itself is only ever shown once.
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    pledge_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    status: Mapped[HumanStatus] = mapped_column(
        Enum(HumanStatus, name="human_status"), default=HumanStatus.ok
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    seals: Mapped[list["Seal"]] = relationship(back_populates="human")
    reports: Mapped[list["Report"]] = relationship(back_populates="human")


class Seal(Base):
    __tablename__ = "seal"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    human_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("human.id", ondelete="CASCADE"), index=True
    )
    agent: Mapped[str] = mapped_column(String(80))
    # Thumbprint of the agent's own key if the seal is bound to it (proof.py).
    agent_jkt: Mapped[str | None] = mapped_column(String(64))
    status_index: Mapped[int] = mapped_column(BigInteger, STATUS_INDEX, unique=True)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[SealStatus] = mapped_column(
        Enum(SealStatus, name="seal_status"), default=SealStatus.valid
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    human: Mapped[Human] = relationship(back_populates="seals")


class Reporter(Base):
    """Whoever files reports, usually a website. Has a play-money balance for bonds."""

    __tablename__ = "reporter"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(40))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Report(Base):
    __tablename__ = "report"
    __table_args__ = (
        # At most one running report per seal, enforced by the database so two
        # simultaneous reports can't both take a bond and freeze twice.
        Index(
            "one_active_report_per_seal",
            "seal_id",
            unique=True,
            postgresql_where=text("status IN ('open', 'disputed')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    seal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("seal.id", ondelete="CASCADE"))
    human_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("human.id", ondelete="CASCADE"), index=True
    )
    reporter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reporter.id", ondelete="CASCADE"), index=True
    )
    reason: Mapped[str] = mapped_column(String(280), default="")
    bond: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[ReportStatus] = mapped_column(
        Enum(ReportStatus, name="report_status"), default=ReportStatus.open, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(String(40))
    forfeited: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    payout: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)

    seal: Mapped[Seal] = relationship()
    human: Mapped[Human] = relationship(back_populates="reports")
    reporter: Mapped[Reporter] = relationship()


class AuditEntry(Base):
    """One line of the audit log. See audit.py for the hash chain."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    event: Mapped[str] = mapped_column(String(40))
    data: Mapped[dict] = mapped_column(JSONB)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class DemoExample(Base):
    """The example seal the public demo hands out. Rewritten by every reset."""

    __tablename__ = "demo_example"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(Text)


class DailyCount(Base):
    """Visitor and activity counts per UTC day, see stats.py. Nothing in here
    points to a visitor. The demo reset doesn't touch this table."""

    __tablename__ = "daily_count"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger, default=0)
