"""Job endpoints: create, upload files, trigger processing, download output."""
import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.schemas.jobs import DownloadUrlResponse, JobCreate, JobRead
from app.core import storage
from app.core.config import settings
from app.core.deps import AnyAuthUser
from app.core.security import create_download_token, decode_token
from app.core.storage import StorageQuotaExceededError
from app.db.base import new_uuid
from app.db.models import (
    Company,
    JobExcelInput,
    JobLog,
    JobStatus,
    LogLevel,
    OperatorCompanyLink,
    ProcessingJob,
    TipoAntecipacao,
    User,
    UserRole,
)
from app.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["jobs"])

_ALLOWED_EXTENSIONS: dict[str, set[str]] = {
    "sped": {".txt"},
    "excel": {".xlsx", ".xls"},
}

# Bearer opcional — usado só em /output-file, que aceita token de download OU
# um Bearer normal (auto_error=False evita que o FastAPI exija o header antes
# de a rota poder checar o token de query primeiro).
_optional_bearer = HTTPBearer(auto_error=False)


async def _get_company_for_user(company_id: str, user, db: AsyncSession) -> Company:
    """Return company if it belongs to the user's accounting firm — e, se o
    usuário for OPERADOR, só se ele também estiver explicitamente vinculado
    a essa empresa (ver OperatorCompanyLink). ADMIN/GESTOR continuam vendo
    qualquer empresa do escritório, sem mudança de comportamento."""
    query = select(Company).where(Company.id == company_id)
    if user.role == UserRole.OPERADOR:
        query = query.join(
            OperatorCompanyLink, OperatorCompanyLink.company_id == Company.id
        ).where(OperatorCompanyLink.user_id == user.id)
    else:
        query = query.where(Company.accounting_firm_id == user.accounting_firm_id)

    result = await db.execute(query)
    company = result.scalar_one_or_none()
    if not company:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Empresa não encontrada")
    return company


async def _get_job_for_user(job_id: str, user, db: AsyncSession) -> ProcessingJob:
    query = select(ProcessingJob).join(Company).where(ProcessingJob.id == job_id)
    if user.role == UserRole.OPERADOR:
        query = query.join(
            OperatorCompanyLink, OperatorCompanyLink.company_id == Company.id
        ).where(OperatorCompanyLink.user_id == user.id)
    else:
        query = query.where(Company.accounting_firm_id == user.accounting_firm_id)

    result = await db.execute(query)
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job não encontrado")
    return job


# ─── Create Job ───────────────────────────────────────────────────────────────

@router.post(
    "/companies/{company_id}/jobs", response_model=JobRead, status_code=status.HTTP_201_CREATED
)
async def create_job(
    company_id: str,
    payload: JobCreate,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProcessingJob:
    await _get_company_for_user(company_id, current_user, db)

    job = ProcessingJob(
        company_id=company_id,
        created_by=current_user.id,
        period_start=payload.period_start,
        period_end=payload.period_end,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


@router.get("/companies/{company_id}/jobs", response_model=list[JobRead])
async def list_jobs(
    company_id: str,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    skip: int = 0,
    limit: int = 50,
) -> list[ProcessingJob]:
    await _get_company_for_user(company_id, current_user, db)
    result = await db.execute(
        select(ProcessingJob)
        .where(ProcessingJob.company_id == company_id)
        .offset(skip)
        .limit(limit)
        .order_by(ProcessingJob.created_at.desc())
    )
    return list(result.scalars().all())


# ─── Job Status / Detail ──────────────────────────────────────────────────────

@router.get("/jobs/{job_id}", response_model=JobRead)
async def get_job(
    job_id: str,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProcessingJob:
    return await _get_job_for_user(job_id, current_user, db)


# ─── File Uploads ─────────────────────────────────────────────────────────────

def _validate_extension(file: UploadFile, file_type: str) -> str:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in _ALLOWED_EXTENSIONS[file_type]:
        allowed = ", ".join(sorted(_ALLOWED_EXTENSIONS[file_type]))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Extensão inválida para arquivo {file_type}. Permitido: {allowed}",
        )
    return ext


async def _save_to_storage(key: str, file: UploadFile, file_type: str, job_id: str) -> int:
    """Grava o arquivo em disco/S3 em streaming (ver app/core/storage.py).
    Devolve o total de bytes gravados."""
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    try:
        return await storage.save_upload(key, file, max_bytes)
    except StorageQuotaExceededError:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Arquivo excede limite de {settings.MAX_UPLOAD_SIZE_MB}MB",
        )
    except Exception as exc:
        # Sem isso, uma falha aqui (ex. credenciais/bucket S3 mal configurados
        # em produção) sobe como exceção não tratada. O Starlette só injeta os
        # headers de CORS em respostas que passam pelo ExceptionMiddleware —
        # uma exceção não tratada escapa disso e vira um 500 sem CORS, que o
        # navegador reporta como bloqueio de CORS (mascarando o erro real).
        # Converter para HTTPException aqui resolve os dois problemas: expõe
        # o motivo real e mantém os headers de CORS na resposta de erro.
        logger.exception("Falha ao salvar arquivo %s do job %s", file_type, job_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Falha ao salvar arquivo {file_type}: {exc}",
        )


@router.post("/jobs/{job_id}/upload/sped", status_code=status.HTTP_204_NO_CONTENT)
async def upload_sped(
    job_id: str,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
) -> None:
    job = await _get_job_for_user(job_id, current_user, db)
    if job.status != JobStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Job não está em estado PENDING"
        )
    ext = _validate_extension(file, "sped")
    # Chave determinística (não usa o nome original) — evita arquivo órfão em
    # disco se o usuário reenviar com um nome diferente antes de processar.
    key = f"jobs/{job.id}/sped_input{ext}"
    total_bytes = await _save_to_storage(key, file, "sped", job.id)

    job.sped_input_s3_key = key
    db.add(JobLog(
        job_id=job.id, level=LogLevel.INFO,
        message=f"Arquivo sped recebido: {file.filename} ({total_bytes // 1024} KB)",
    ))
    await db.commit()


@router.post("/jobs/{job_id}/upload/excel", status_code=status.HTTP_204_NO_CONTENT)
async def upload_excel(
    job_id: str,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
    on_duplicate: str | None = None,
) -> None:
    """
    Um job aceita várias planilhas — uma por tipo de antecipação SEFA-PA
    (NORMAL/1146, ESPECIAL/1173, CESTA_BASICA/1152). Cada chamada envia UMA
    planilha; o tipo é detectado do próprio conteúdo (título da linha 0).

    Se já existe no job uma planilha do mesmo tipo, a chamada falha com 409
    a menos que `on_duplicate` diga o que fazer:
      - "replace": descarta a planilha anterior desse tipo e grava a nova.
      - "keep_both": mantém as duas (antecipações somadas no processamento).
    """
    if on_duplicate not in (None, "replace", "keep_both"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="on_duplicate inválido. Use 'replace' ou 'keep_both'.",
        )

    job = await _get_job_for_user(job_id, current_user, db)
    if job.status != JobStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Job não está em estado PENDING"
        )
    ext = _validate_extension(file, "excel")

    # Chave única por upload (não determinística como a do SPED) — o job
    # pode ter várias planilhas simultâneas.
    key = f"jobs/{job.id}/excel_input_{new_uuid()}{ext}"
    total_bytes = await _save_to_storage(key, file, "excel", job.id)

    # Valida e detecta o tipo já no upload (não só quando o job for
    # processado depois) — falha cedo com uma mensagem clara.
    from app.excel.sefa_parser import parse_sefa_excel

    try:
        local_path = await storage.ensure_local(key)
        anticipations = parse_sefa_excel(local_path)
    except Exception as exc:
        await storage.delete(key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Falha ao ler a planilha SEFA-PA: {exc}",
        )
    tipo = TipoAntecipacao(anticipations[0].tipo)

    existing_result = await db.execute(
        select(JobExcelInput).where(JobExcelInput.job_id == job.id, JobExcelInput.tipo == tipo)
    )
    conflict = existing_result.scalar_one_or_none()

    if conflict and on_duplicate is None:
        await storage.delete(key)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "duplicate_tipo",
                "tipo": tipo.value,
                "existing_filename": conflict.original_filename or "planilha existente",
            },
        )

    if conflict and on_duplicate == "replace":
        await storage.delete(conflict.s3_key)
        await db.delete(conflict)

    db.add(JobExcelInput(
        job_id=job.id, s3_key=key, original_filename=file.filename, tipo=tipo,
    ))
    db.add(JobLog(
        job_id=job.id, level=LogLevel.INFO,
        message=(
            f"Planilha excel recebida: {file.filename} "
            f"({total_bytes // 1024} KB, tipo {tipo.value})"
        ),
    ))
    await db.commit()


# ─── Trigger Processing ───────────────────────────────────────────────────────

@router.post("/jobs/{job_id}/process", status_code=status.HTTP_202_ACCEPTED)
async def trigger_processing(
    job_id: str,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    job = await _get_job_for_user(job_id, current_user, db)

    if job.status != JobStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Job não está em estado PENDING"
        )

    if not job.sped_input_s3_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Arquivo SPED não enviado"
        )

    excel_count = (
        await db.execute(
            select(func.count()).select_from(JobExcelInput).where(JobExcelInput.job_id == job_id)
        )
    ).scalar_one()
    if excel_count == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Planilha Excel não enviada"
        )

    # Transição atômica PENDING->PROCESSING: evita que 2 cliques rápidos (ou
    # 2 chamadas concorrentes) enfileirem 2 tasks para o mesmo job.
    result = await db.execute(
        update(ProcessingJob)
        .where(ProcessingJob.id == job_id, ProcessingJob.status == JobStatus.PENDING)
        .values(status=JobStatus.PROCESSING)
    )
    await db.commit()
    if result.rowcount == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Job não está em estado PENDING"
        )

    from app.workers.tasks import process_sped_job
    try:
        process_sped_job.delay(job_id)
    except Exception as exc:
        # Mesmo raciocínio do upload: sem converter pra HTTPException, uma
        # falha aqui (ex. broker Redis/Celery inacessível em produção) sobe
        # como exceção não tratada — 500 sem headers de CORS, que o navegador
        # reporta como bloqueio de CORS. Também desfaz a transição de status
        # pra não deixar o job travado em PROCESSING sem nenhum worker
        # notificado.
        await db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id, ProcessingJob.status == JobStatus.PROCESSING)
            .values(status=JobStatus.PENDING)
        )
        await db.commit()
        logger.exception("Falha ao enfileirar processamento do job %s", job_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Falha ao iniciar processamento: {exc}",
        )

    return {"message": "Processamento iniciado", "job_id": job_id}


# ─── Download Output ──────────────────────────────────────────────────────────

@router.get("/jobs/{job_id}/download", response_model=DownloadUrlResponse)
async def download_output(
    job_id: str,
    request: Request,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DownloadUrlResponse:
    job = await _get_job_for_user(job_id, current_user, db)

    if job.status != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Job ainda não concluído"
        )

    if not job.sped_output_s3_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Arquivo de saída não encontrado"
        )

    expires_in = settings.S3_PRESIGNED_URL_EXPIRE_SECONDS

    # Backend S3: URL pré-assinada direta do bucket, sem proxiar pela API.
    # Backend local: cai no fluxo de sempre (token curto + rota /output-file).
    presigned = await storage.get_presigned_url(job.sped_output_s3_key, expires_in)
    if presigned:
        return DownloadUrlResponse(url=presigned, expires_in_seconds=expires_in)

    token = create_download_token(job_id, expires_in)
    base_url = str(request.url_for("get_job_output_file", job_id=job_id))
    return DownloadUrlResponse(url=f"{base_url}?token={token}", expires_in_seconds=expires_in)


@router.get("/jobs/{job_id}/output-file", name="get_job_output_file")
async def get_job_output_file(
    job_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    token: str | None = None,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_optional_bearer)] = None,
) -> FileResponse:
    """
    Serve o arquivo de saída do job. Aceita autenticação de duas formas:
    - `?token=...`: token de download de curta duração (gerado por
      /jobs/{id}/download) — usado pelo frontend via window.open, que não
      envia o header Authorization.
    - Bearer normal: para clientes de API.
    """
    job: ProcessingJob | None = None

    if token:
        try:
            payload = decode_token(token)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token de download inválido ou expirado",
            )
        if payload.get("type") != "download" or payload.get("sub") != job_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Token de download inválido"
            )
        result = await db.execute(select(ProcessingJob).where(ProcessingJob.id == job_id))
        job = result.scalar_one_or_none()
    elif credentials:
        try:
            payload = decode_token(credentials.credentials)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido ou expirado"
            )
        if payload.get("type") != "access":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido")
        result = await db.execute(select(User).where(User.id == payload.get("sub")))
        current_user = result.scalar_one_or_none()
        if not current_user or not current_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Usuário não encontrado ou inativo",
            )
        job = await _get_job_for_user(job_id, current_user, db)
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticação necessária"
        )

    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job não encontrado")

    if not job.sped_output_s3_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Arquivo de saída não encontrado"
        )

    file_path = storage.local_path_for(job.sped_output_s3_key)
    if not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Arquivo de saída não encontrado em disco",
        )

    return FileResponse(
        file_path,
        media_type="text/plain",
        filename=f"sped_enriquecido_{job_id[:8]}.txt",
    )


# ─── Job Logs ─────────────────────────────────────────────────────────────────

@router.get("/jobs/{job_id}/logs")
async def get_job_logs(
    job_id: str,
    current_user: AnyAuthUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[dict]:
    await _get_job_for_user(job_id, current_user, db)
    result = await db.execute(
        select(JobLog)
        .where(JobLog.job_id == job_id)
        .order_by(JobLog.created_at)
    )
    logs = result.scalars().all()
    return [
        {"level": log.level.value, "message": log.message, "created_at": log.created_at.isoformat()}
        for log in logs
    ]
