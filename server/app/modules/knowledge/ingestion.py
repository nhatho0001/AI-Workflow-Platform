from app.core.storage import FileStorage
import asyncio
import uuid
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from app.modules.knowledge.models import Documents , DocumentStatus , KnowledgeBase , VectorStore
from fastapi import logger



class InProcessIngestionQueue:
    def __init__(self, session_factory, storage: FileStorage, store: VectorStore, concurrency: int) -> None:
        self._session_factory = session_factory
        self._storage, self._store = storage, store
        self._sem = asyncio.Semaphore(concurrency)
        self._tasks: set[asyncio.Task] = set()  # giữ reference, không thì task có thể bị GC giữa chừng

    async def enqueue(self, document_id: uuid.UUID) -> None:
        task = asyncio.create_task(self._run(document_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, document_id: uuid.UUID) -> None:
        async with self._sem:
            try:
                await process_document(document_id, self._session_factory, self._storage, self._store)
            except Exception:
                logger.exception("Ingest document %s thất bại ngoài dự kiến", document_id)


async def process_document(document_id, session_factory, storage, store) -> None:
    # 1. Đánh dấu processing, lấy cấu hình ra biến thường rồi đóng session
    async with session_factory() as db:
        doc = await db.get(Documents, document_id, options=[
            selectinload(Documents.knowledge_base).selectinload(KnowledgeBase.embedding_model)
        ])
        if doc is None or doc.status != DocumentStatus.PENDING:
            return  # đã bị xoá, hoặc job khác đang xử lý
        kb = doc.knowledge_base
        kb_id, mime, path = kb.id, doc.mime_type, doc.storage_path
        emb_config = to_embedding_config(kb.embedding_model)           # ranh giới DB → AI
        chunk_config = ChunkConfig(size=kb.chunk_size, overlap=kb.chunk_overlap)
        collection = collection_name(kb.embedding_model_id)             # kb__<model_id_hex>
        doc.status = DocumentStatus.PROCESSING
        await db.commit()

    try:
        # 2. Đọc file gốc và chạy pipeline thuần AI
        data = await storage.read_bytes(path)
        chunks = await rag_pipeline.ingest(
            data, mime, kb_id=kb_id, document_id=document_id,
            chunk_config=chunk_config, collection=collection,
            store=store, embeddings=create_embeddings(emb_config), dimensions=emb_config.dimensions,
        )
        # 3. Ghi chunk vào Postgres và chuyển status sang ready
        async with session_factory() as db:
            await db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            db.add_all([
                DocumentChunk(id=c.id, document_id=document_id, kb_id=kb_id,
                              chunk_index=c.index, page=c.page, content=c.text, token_count=c.token_count)
                for c in chunks
            ])
            await db.execute(update(Document).where(Document.id == document_id).values(
                status=DocumentStatus.READY, error=None,
                chunk_count=len(chunks), token_count=sum(c.token_count for c in chunks),
            ))
            await db.commit()
    except Exception as exc:
        # 4. Lỗi: dọn vector rác rồi ghi lý do
        await store.delete_by_document(collection, document_id)
        async with session_factory() as db:
            await db.execute(update(Document).where(Document.id == document_id).values(
                status=DocumentStatus.FAILED, error=str(exc)[:1000],
            ))
            await db.commit()