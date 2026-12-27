from xml.dom.minidom import Document
from sqlalchemy.exc import IntegrityError
from app.modules.base import CRUDBase
from app.modules.knowledge.schemas import KnowladgeCreate , KnowladgeUpdate  , KnowladgeResponse , KnowladgeGrantsCreate , KnowladgeGrantsUpdate , KnowladgeGrantsResponse , DocumentCreate , DocumentUpdate , DocumentResponse, RejectedFile, UploadResult
from app.modules.knowledge.models import DocumentStatus, KnowledgeBase
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select , and_ , or_ , exists
from sqlalchemy.orm import selectinload
from fastapi import HTTPException ,  UploadFile, logger ,  status
from app.modules.knowledge.models import Classification , KnowledgeBase , KnowledgeBaseGrants , Documents
from app.modules.groups.models import GroupMember , Group
from app.modules.users.models import User
import uuid
from app.core.config import settings
from app.modules.knowledge.uploads import RejectReason, sanitize_filename, iter_upload, FileTooLargeError, build_storage_key
from app.modules.knowledge.uploads import detect_mime, StagedFile
from app.modules.knowledge.tasks import cancel_ingest, enqueue_ingest
from app.modules.knowledge.ingest import get_rag_engine , RagEngine

from server.app.core.storage import FileStorage

knowladge_service =  CRUDBase[KnowledgeBase , KnowladgeCreate , KnowladgeUpdate](KnowledgeBase)
knowladge_grants_service = CRUDBase[KnowledgeBaseGrants , KnowladgeGrantsCreate , KnowladgeGrantsUpdate](KnowledgeBaseGrants)
documents_service = CRUDBase[Documents , DocumentCreate , DocumentUpdate](Documents)

async def get_knowladge_of_user(db: AsyncSession , classification :  Classification | None , user_id : uuid.UUID):
    is_member = (
        exists()
        .where(GroupMember.group_id == KnowledgeBase.owner_group_id)
        .where(GroupMember.user_id == user_id)
        .where(KnowledgeBase.classification.in_([Classification.Department, Classification.Restricted]))
    )

    is_permission = (
        exists()
        .where(KnowledgeBaseGrants.kb_id == KnowledgeBase.id)
        .where(KnowledgeBaseGrants.subject_type == "user")
        .where(KnowledgeBaseGrants.subject_id == user_id)
        .where(KnowledgeBase.classification.in_([Classification.Restricted, Classification.Secret]))
        .where(KnowledgeBase.owner_group_id == Group.id)
    )

    is_admin = (exists()
                .where(User.id == user_id)
                .where(User.role == "admin")
            )

    stmt = select(
        KnowledgeBase
    ).where(
        or_(KnowledgeBase.classification == Classification.PUBLIC , KnowledgeBase.classification == Classification.Internal , is_member , is_permission , is_admin)
    )

    if classification is not None:
        stmt = stmt.where(KnowledgeBase.classification == classification)

    result = await db.execute(stmt)
    return result.scalars().all()

async def check_user_access_to_knowladge(db , knowladge_id : uuid.UUID ,  user_id : uuid.UUID):

    is_group = (exists()
                .where(GroupMember.group_id == KnowledgeBase.owner_group_id)
                .where(GroupMember.user_id == user_id)
                .where(KnowledgeBase.id == knowladge_id)
            )

    is_permission = (
        exists()
        .where(KnowledgeBaseGrants.kb_id == knowladge_id)
        .where(KnowledgeBaseGrants.subject_type == "user")
        .where(KnowledgeBaseGrants.subject_id == user_id)
        .where(KnowledgeBase.classification.in_([Classification.Restricted, Classification.Secret]))
    )

    is_admin = (exists()
                .where(User.id == user_id)
                .where(User.role == "admin")
    )
    stmt = select(
        KnowledgeBase
    ).where(
        or_(is_group , is_permission , is_admin)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()
async def check_user_ownership_of_knowladge(db , knowladge : KnowledgeBase ,  user : User):
    if user.role == 'admin':
        return True
    if KnowledgeBase.classification in [Classification.Public , Classification.Internal]:
        return False
    elif KnowledgeBase.classification in [Classification.Department , Classification.Restricted] :
        admin_group = await db.execute(select(GroupMember).where(GroupMember.group_id == knowladge.owner_group_id , GroupMember.user_id == user.id , GroupMember.role == 'admin'))
        if admin_group.scalar_one_or_none():
            return True
    elif KnowledgeBase.classification == Classification.Secret:
        stmt = select(
            KnowledgeBaseGrants
        ).where(
            KnowledgeBaseGrants.kb_id == knowladge.id,
            KnowledgeBaseGrants.subject_type == "user",
            KnowledgeBaseGrants.subject_id == user.id,
        )
        result = await db.execute(stmt)
        if result.scalar_one_or_none():
            return True
    return False
async def check_condition_knowladge_update(db: AsyncSession , payload: KnowladgeUpdate , knowladge: KnowledgeBase , user_id : uuid.UUID) -> bool:
    if payload.classification in [Classification.Department , Classification.Restricted] and (payload.owner_group_id is None  and knowladge.owner_group_id is None):
        return False
    return True

async def check_subject_is_active(db: AsyncSession , subject_type : str , subject_id : uuid.UUID) -> bool:
    if subject_type == "user":
        stmt = select(User).where(User.id == subject_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none() is not None
    elif subject_type == "group":
        stmt = select(Group).where(Group.id == subject_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none() is not None
    else:
        raise ValueError("Invalid subject type. Must be 'user' or 'group'.")

async def get_all_grants_of_knowladge(db: AsyncSession , knowladge_id : uuid.UUID):
    stmt = select(
        KnowledgeBaseGrants
    ).where(
        KnowledgeBaseGrants.kb_id == knowladge_id
    )
    result = await db.execute(stmt)
    return result.scalars().all()

async def get_grants_from_user_kb(db : AsyncSession , knowladge_id : uuid.UUID , user_id : uuid.UUID):
    stmt = select(
        KnowledgeBaseGrants
    ).where(
        KnowledgeBaseGrants.kb_id == knowladge_id,
        KnowledgeBaseGrants.subject_id == user_id
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()

async def get_documents_of_knowladge(db: AsyncSession , knowladge_id : uuid.UUID , status_filter: DocumentStatus | None = None) -> list[Documents]:
    stmt = select(
        Documents
    ).where(
        Documents.kb_id == knowladge_id
    )
    if status_filter is not None:
        stmt = stmt.where(Documents.status == status_filter)
    result = await db.execute(stmt)
    return result.scalars().all()


async def _check_staged(
    db: AsyncSession,
    kb_id: uuid.UUID,
    file_name: str,
    staged: StagedFile,
    seen_checksums: dict[str, str],
) -> str | RejectedFile:
    """Trả MIME nếu file hợp lệ, hoặc ``RejectedFile`` nêu lý do từ chối."""
    if staged.size == 0:
        return RejectedFile(file_name=file_name, reason=RejectReason.EMPTY, detail="File rỗng")

    mime = detect_mime(file_name, staged.head)
    if mime is None:
        return RejectedFile(
            file_name=file_name,
            reason=RejectReason.UNSUPPORTED_TYPE,
            detail="Chỉ hỗ trợ PDF, DOCX, TXT, MD và nội dung phải khớp đuôi file",
        )

    if staged.sha256 in seen_checksums:
        return RejectedFile(
            file_name=file_name,
            reason=RejectReason.DUPLICATE,
            detail=f"Trùng nội dung với file {seen_checksums[staged.sha256]!r} trong cùng lần upload",
        )

    existing_id = await _find_document_id_by_checksum(db, kb_id, staged.sha256)
    if existing_id is not None:
        return RejectedFile(
            file_name=file_name,
            reason=RejectReason.DUPLICATE,
            detail="Tài liệu này đã có trong knowledge base",
            existing_document_id=existing_id,
        )
    return mime

async def upload_documents(
    db: AsyncSession,
    user: User,
    kb: KnowledgeBase,
    files: list[UploadFile],
    storage: FileStorage,
) -> UploadResult:
    """Nhận nhiều file cho một KB. Quyền ``can_manage`` đã được router kiểm tra."""
    # ---- Kiểm tra cấp request: sai thì từ chối cả request ----
    if kb.is_archived:
        raise HTTPException(status.HTTP_409_CONFLICT, "Knowledge base saved, can't add new documents")
    if not files:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Not have any file to upload")
    if len(files) > settings.KNOWLEDGE_MAX_FILES_PER_UPLOAD:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Limit {settings.KNOWLEDGE_MAX_FILES_PER_UPLOAD} file each upload",
        )

    # Lấy sẵn id ra biến thường: sau db.commit() các object ORM (kb, user) bị expire,
    # đọc kb.id lúc đó sẽ kích hoạt lazy load và lỗi MissingGreenlet trong async.
    kb_id: uuid.UUID = kb.id
    user_id: uuid.UUID = user.id

    accepted: list[Document] = []
    rejected: list[RejectedFile] = []
    committed_keys: list[str] = []          # file đã chuyển vào chỗ chính thức, để dọn nếu DB lỗi
    seen_checksums: dict[str, str] = {}     # checksum -> tên file, chống trùng trong cùng lần upload

    try:
        for upload in files:
            file_name = sanitize_filename(upload.filename)

            # ---- Pha 1: ghi tạm, vừa ghi vừa tính hash và size ----
            try:
                staged = await storage.stage(iter_upload(upload), max_size=settings.KNOWLEDGE_MAX_FILE_SIZE)
            except FileTooLargeError:
                rejected.append(RejectedFile(
                    file_name=file_name,
                    reason=RejectReason.TOO_LARGE,
                    detail=f"File vượt quá {settings.KNOWLEDGE_MAX_FILE_SIZE // (1024 * 1024)} MB",
                ))
                continue
            finally:
                await upload.close()

            # ---- Kiểm tra nội dung (lỗi bất ngờ thì vẫn dọn file tạm) ----
            try:
                outcome = await _check_staged(db, kb_id, file_name, staged, seen_checksums)
            except BaseException:
                await storage.discard(staged)
                raise
            if isinstance(outcome, RejectedFile):
                await storage.discard(staged)
                rejected.append(outcome)
                continue
            mime = outcome

            # ---- Pha 2: giữ file và tạo bản ghi ----
            document_id = uuid.uuid4()
            key = await storage.commit(staged, build_storage_key(kb_id, document_id, mime))
            committed_keys.append(key)
            seen_checksums[staged.sha256] = file_name

            document = Documents(
                id=document_id,
                kb_id=kb_id,
                file_name=file_name,
                mime_type=mime,
                size=staged.size,
                storage_path=key,
                checksum_sha256=staged.sha256,
                status=DocumentStatus.PENDING,
                uploaded_by=user_id,
            )
            db.add(document)
            await enqueue_ingest(db , document_id)
            accepted.append(document)

        # ---- Không file nào hợp lệ: trả lỗi kèm lý do từng file ----
        if not accepted:
            all_duplicate = all(r.reason == RejectReason.DUPLICATE for r in rejected)
            raise HTTPException(
                status.HTTP_409_CONFLICT if all_duplicate else status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Không có file nào được nhận",
                    "rejected": [r.model_dump(mode="json") for r in rejected],
                },
            )

        await db.commit()
    except IntegrityError:
        # Hiếm: hai request upload cùng một file gần như đồng thời, cả hai đều qua bước
        # kiểm tra trùng, request sau dính unique (kb_id, checksum_sha256).
        await db.rollback()
        await _cleanup_files(storage, committed_keys)
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Có file vừa được upload đồng thời bởi request khác, vui lòng thử lại",
        )
    except BaseException:
        # Lỗi bất kỳ (DB, ổ đĩa, client ngắt kết nối...): không để lại file mồ côi.
        await db.rollback()
        await _cleanup_files(storage, committed_keys)
        raise

    # ---- Sau commit ----
    # refresh để lấy created_at/updated_at do DB sinh. Với async SQLAlchemy, đọc thuộc tính
    # của object đã bị expire sau commit sẽ lỗi MissingGreenlet, nên phải refresh rõ ràng.
    for document in accepted:
        await db.refresh(document)

    # Enqueue SAU commit: job nền mở session riêng nên phải thấy được row đã commit.
    # Nếu server chết ngay sau commit, document vẫn ở trạng thái pending và
    # được đưa lại vào hàng đợi khi khởi động (recovery trong lifespan).     

    logger.info(
        "Upload vào KB %s: %d nhận, %d từ chối (user %s)", kb_id, len(accepted), len(rejected), user_id
    )
    return UploadResult(
        accepted=[DocumentResponse.model_validate(d) for d in accepted],
        rejected=rejected,
    )

async def reindex_document(session: AsyncSession, doc: Documents) -> None:
    """Nạp lại (vd sau khi đổi cách chunk / model embedding)."""
    await cancel_ingest(session, doc.id)
    doc.status = DocumentStatus.PENDING
    doc.error = None
    await enqueue_ingest(session, doc.id)
    await session.commit()

async def _cleanup_files(storage: FileStorage, keys: list[str]) -> None:
    for key in keys:
        try:
            await storage.delete(key)
        except Exception:  # dọn dẹp thất bại thì chỉ log, không che lỗi gốc
            logger.exception("Không xoá được file %s khi rollback upload", key)

async def _find_document_id_by_checksum(db: AsyncSession, kb_id: uuid.UUID, checksum: str) -> uuid.UUID | None:
    stmt = select(Document.id).where(Document.kb_id == kb_id, Document.checksum_sha256 == checksum)
    return await db.scalar(stmt)

async def get_document_of_knowladge(db: AsyncSession , knowladge_id : uuid.UUID , document_id : uuid.UUID):
    stmt = select(
        Documents
    ).where(
        Documents.kb_id == knowladge_id,
        Documents.id == document_id
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()

async def delete_document(db: AsyncSession , document : Documents , storage : FileStorage , rag_engine :  RagEngine):
    await cancel_ingest(db , document.id)
    await db.delete(document)
    await db.commit()
    await rag_engine.indexer.delete(uuid.UUID(document.id))
    _cleanup_files(storage ,  document.storage_path)