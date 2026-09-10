import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, new_uuid


class UserRole(str, enum.Enum):
    ADMIN = "ADMIN"
    GESTOR = "GESTOR"
    OPERADOR = "OPERADOR"


class SubscriptionPlan(str, enum.Enum):
    STARTER = "STARTER"
    PROFESSIONAL = "PROFESSIONAL"
    ENTERPRISE = "ENTERPRISE"


class SubscriptionStatus(str, enum.Enum):
    TRIALING = "TRIALING"
    ACTIVE = "ACTIVE"
    PAST_DUE = "PAST_DUE"
    CANCELED = "CANCELED"


class JobStatus(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class TipoAntecipacao(str, enum.Enum):
    NORMAL = "NORMAL"
    ESPECIAL = "ESPECIAL"
    CESTA_BASICA = "CESTA_BASICA"


class LogLevel(str, enum.Enum):
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class CreditStatus(str, enum.Enum):
    PENDING = "PENDING"
    CLAIMED = "CLAIMED"


class InvitationStatus(str, enum.Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    CANCELED = "CANCELED"


# ─── Subscription ────────────────────────────────────────────────────────────

class Subscription(Base, TimestampMixin):
    __tablename__ = "subscriptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    plan: Mapped[SubscriptionPlan] = mapped_column(Enum(SubscriptionPlan), nullable=False)
    status: Mapped[SubscriptionStatus] = mapped_column(
        Enum(SubscriptionStatus), nullable=False, default=SubscriptionStatus.TRIALING
    )
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(255))
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255))
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_companies: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    max_jobs_per_month: Mapped[int] = mapped_column(Integer, nullable=False, default=20)

    # back-ref
    accounting_firm: Mapped["AccountingFirm"] = relationship(back_populates="subscription")


# ─── Accounting Firm ──────────────────────────────────────────────────────────

class AccountingFirm(Base, TimestampMixin):
    __tablename__ = "accounting_firms"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    cpf_cnpj: Mapped[str] = mapped_column(String(14), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    subscription_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("subscriptions.id", ondelete="SET NULL")
    )

    subscription: Mapped["Subscription | None"] = relationship(back_populates="accounting_firm")
    users: Mapped[list["User"]] = relationship(back_populates="accounting_firm")
    companies: Mapped[list["Company"]] = relationship(back_populates="accounting_firm")
    invitations: Mapped[list["Invitation"]] = relationship(back_populates="accounting_firm")


# ─── User ─────────────────────────────────────────────────────────────────────

class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    accounting_firm_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("accounting_firms.id", ondelete="SET NULL")
    )

    accounting_firm: Mapped["AccountingFirm | None"] = relationship(back_populates="users")
    created_jobs: Mapped[list["ProcessingJob"]] = relationship(back_populates="created_by_user")


# ─── Invitation (convite de Gestor por e-mail) ────────────────────────────────

class Invitation(Base, TimestampMixin):
    """Convite pendente pra alguém virar GESTOR de um escritório específico.

    O User real só é criado quando o convite é aceito (POST /auth/accept-invite)
    — antes disso, não existe nenhuma linha em `users` pra essa pessoa. Mesmo
    padrão de estado-pendente-entre-dois-pontos-no-tempo já usado em
    PendingAntecipacaoCredit (created_user_id aqui é o equivalente de
    claimed_in_job_id lá: nulo até o convite resolver, preenchido no aceite).
    """
    __tablename__ = "invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    # Sem unique=True: a unicidade que importa é condicional ("só 1 PENDING
    # por vez" pro mesmo e-mail), não pode ser expressa como constraint de
    # coluna simples — é validada na rota (POST /admin/invitations).
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    accounting_firm_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("accounting_firms.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    status: Mapped[InvitationStatus] = mapped_column(
        Enum(InvitationStatus), nullable=False, default=InvitationStatus.PENDING
    )
    invited_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL")
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL")
    )

    accounting_firm: Mapped["AccountingFirm"] = relationship(back_populates="invitations")


# ─── Company (client of accounting firm) ─────────────────────────────────────

class Company(Base, TimestampMixin):
    __tablename__ = "companies"
    __table_args__ = (UniqueConstraint("accounting_firm_id", "cnpj", name="uq_firm_company_cnpj"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    accounting_firm_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("accounting_firms.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    inscricao_estadual: Mapped[str | None] = mapped_column(String(50))
    uf: Mapped[str] = mapped_column(String(2), nullable=False, default="PA")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Dados cadastrais do CNPJ (Receita Federal) — preenchidos manualmente ou
    # via consulta automática (GET /firms/me/cnpj/{cnpj}, ver routes/firms.py).
    nome_fantasia: Mapped[str | None] = mapped_column(String(255))
    situacao_cadastral: Mapped[str | None] = mapped_column(String(50))
    data_abertura: Mapped[date | None] = mapped_column(Date)
    natureza_juridica: Mapped[str | None] = mapped_column(String(255))
    porte: Mapped[str | None] = mapped_column(String(50))
    cnae_principal: Mapped[str | None] = mapped_column(String(20))
    cnae_descricao: Mapped[str | None] = mapped_column(String(255))
    telefone: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(255))
    cep: Mapped[str | None] = mapped_column(String(10))
    logradouro: Mapped[str | None] = mapped_column(String(255))
    numero: Mapped[str | None] = mapped_column(String(20))
    complemento: Mapped[str | None] = mapped_column(String(100))
    bairro: Mapped[str | None] = mapped_column(String(100))
    municipio: Mapped[str | None] = mapped_column(String(100))

    accounting_firm: Mapped["AccountingFirm"] = relationship(back_populates="companies")
    jobs: Mapped[list["ProcessingJob"]] = relationship(back_populates="company")
    pending_credits: Mapped[list["PendingAntecipacaoCredit"]] = relationship(
        back_populates="company"
    )


# ─── Operator ↔ Company Link (quais empresas um Operador pode processar) ──────

class OperatorCompanyLink(Base):
    """Vínculo explícito entre um usuário OPERADOR e uma Company que ele pode
    processar jobs — só o GESTOR do escritório define esses vínculos
    (PUT /firms/me/users/{operator_id}/companies, substitui o conjunto
    inteiro). Sem TimestampMixin completo (só created_at): é uma linha de
    associação pura, não uma entidade que muda de estado como as outras."""
    __tablename__ = "operator_company_links"
    __table_args__ = (UniqueConstraint("user_id", "company_id", name="uq_operator_company"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ─── Processing Job ───────────────────────────────────────────────────────────

class ProcessingJob(Base, TimestampMixin):
    __tablename__ = "processing_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    company_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=False
    )
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus), nullable=False, default=JobStatus.PENDING
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)

    # S3 keys
    sped_input_s3_key: Mapped[str | None] = mapped_column(String(500))
    sped_output_s3_key: Mapped[str | None] = mapped_column(String(500))

    # Processing stats
    nfs_found: Mapped[int | None] = mapped_column(Integer)
    anticipations_matched: Mapped[int | None] = mapped_column(Integer)
    anticipations_total: Mapped[int | None] = mapped_column(Integer)
    c197_records_inserted: Mapped[int | None] = mapped_column(Integer)
    e111_records_inserted: Mapped[int | None] = mapped_column(Integer)
    e116_records_inserted: Mapped[int | None] = mapped_column(Integer)
    error_message: Mapped[str | None] = mapped_column(Text)
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    company: Mapped["Company"] = relationship(back_populates="jobs")
    created_by_user: Mapped["User"] = relationship(back_populates="created_jobs")
    logs: Mapped[list["JobLog"]] = relationship(back_populates="job", cascade="all, delete-orphan")
    anticipation_records: Mapped[list["AnticipationRecord"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    excel_inputs: Mapped[list["JobExcelInput"]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="JobExcelInput.created_at"
    )


# ─── Job Excel Input ──────────────────────────────────────────────────────────

class JobExcelInput(Base):
    """Uma planilha de antecipação SEFA-PA anexada ao job — um job pode ter
    várias (uma por tipo: NORMAL/1146, ESPECIAL/1173, CESTA_BASICA/1152).

    `tipo` é detectado a partir do título da planilha no momento do upload
    (ver app/api/v1/routes/jobs.py) e usado só para bloquear duplicidade de
    tipo no mesmo job — o worker sempre reextrai o tipo de cada arquivo via
    parse_sefa_excel, não confia neste valor cacheado."""
    __tablename__ = "job_excel_inputs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("processing_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    s3_key: Mapped[str] = mapped_column(String(500), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255))
    tipo: Mapped[TipoAntecipacao | None] = mapped_column(Enum(TipoAntecipacao))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    job: Mapped["ProcessingJob"] = relationship(back_populates="excel_inputs")


# ─── Job Log ──────────────────────────────────────────────────────────────────

class JobLog(Base):
    __tablename__ = "job_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("processing_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    level: Mapped[LogLevel] = mapped_column(Enum(LogLevel), nullable=False, default=LogLevel.INFO)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    job: Mapped["ProcessingJob"] = relationship(back_populates="logs")


# ─── Anticipation Record ──────────────────────────────────────────────────────

class AnticipationRecord(Base):
    __tablename__ = "anticipation_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("processing_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chave_nfe: Mapped[str | None] = mapped_column(String(44))
    numero_nf: Mapped[str | None] = mapped_column(String(20))
    serie_nf: Mapped[str | None] = mapped_column(String(5))
    emitente_cnpj: Mapped[str | None] = mapped_column(String(14))
    tipo_antecipacao: Mapped[TipoAntecipacao] = mapped_column(Enum(TipoAntecipacao), nullable=False)
    valor_icms: Mapped[Decimal] = mapped_column(Numeric(15, 2), nullable=False)
    codigo_ajuste: Mapped[str | None] = mapped_column(String(20))
    dare_numero: Mapped[str | None] = mapped_column(String(50))
    dare_vencimento: Mapped[date | None] = mapped_column(Date)
    matched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    job: Mapped["ProcessingJob"] = relationship(back_populates="anticipation_records")


# ─── Pending Antecipação Credit (E111 timing — SEFA-PA §2) ────────────────────

class PendingAntecipacaoCredit(Base, TimestampMixin):
    """Crédito de ICMS antecipado especial (E111/PA020008) apurado num job mas
    ainda não lançado, à espera do período seguinte.

    Orientação SEFA-PA 1173 §2: o débito especial (C197/E116/DEB_ESP) é
    lançado no mês de entrada, mas o crédito correspondente (E111, campo 8 do
    E110) só pode ser apropriado na EFD do mês SEGUINTE. O motor processa um
    período por job sem nenhum estado entre execuções, então esse crédito
    precisa ser persistido aqui pelo job de origem e reivindicado pelo
    próximo job dessa empresa (não necessariamente o mês civil seguinte —
    dá pra ficar pendente por vários períodos se a empresa não for reprocessada
    nesse intervalo).
    """
    __tablename__ = "pending_antecipacao_credits"
    __table_args__ = (
        UniqueConstraint("company_id", "competencia_origem", name="uq_company_competencia_origem"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    company_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    competencia_origem: Mapped[date] = mapped_column(Date, nullable=False)
    valor: Mapped[Decimal] = mapped_column(Numeric(15, 2), nullable=False)
    status: Mapped[CreditStatus] = mapped_column(
        Enum(CreditStatus), nullable=False, default=CreditStatus.PENDING
    )
    source_job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("processing_jobs.id", ondelete="CASCADE"), nullable=False
    )
    claimed_in_job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("processing_jobs.id", ondelete="SET NULL")
    )

    company: Mapped["Company"] = relationship(back_populates="pending_credits")
