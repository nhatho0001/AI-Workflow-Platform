"""QdrantHybridStore: lưu child chunk với 2 loại vector trên cùng một point.

    point = {
        vector: {"dense": [...embedding...], "bm25": SparseVector(TF)},
        payload: {text, context, parent_id, document_id, knowledge_base_id, title, heading_path}
    }

Tìm kiếm hybrid chạy hoàn toàn trong Qdrant (Query API):
    prefetch dense (top N) + prefetch bm25 (top N) → fusion RRF → top k
Filter theo knowledge_base_id nằm ngay trong cùng câu query (phân quyền + multi-tenant).
"""

from __future__ import annotations

import asyncio
from typing import Literal

from langchain_core.embeddings import Embeddings
from qdrant_client import AsyncQdrantClient, models

from app.ai.rag.sparse import SparseEncoder
from app.ai.rag.types import ChildChunk, RetrievedChild, SparseVec

DENSE = "dense"
SPARSE = "bm25"
SearchMode = Literal["hybrid", "dense", "sparse"]


def _to_qdrant(vec: SparseVec) -> models.SparseVector:
    return models.SparseVector(indices=vec.indices, values=vec.values)


class QdrantHybridStore:
    def __init__(
        self,
        client: AsyncQdrantClient,
        collection: str,
        dense: Embeddings,
        sparse: SparseEncoder,
        batch_size: int = 64,
    ) -> None:
        self.client = client
        self.collection = collection
        self.dense = dense
        self.sparse = sparse
        self.batch_size = batch_size
        self._ready = False

    # ------------------------------------------------------------- collection

    async def ensure_collection(self) -> None:
        """Tạo collection nếu chưa có. Kích thước vector lấy bằng cách embed thử 1 câu."""
        if self._ready:
            return
        dim = len(await self.dense.aembed_query("kiểm tra kích thước vector"))
        if await self.client.collection_exists(self.collection):
            info = await self.client.get_collection(self.collection)
            vectors = info.config.params.vectors
            existing = vectors[DENSE].size if isinstance(vectors, dict) else None
            if existing != dim:
                raise RuntimeError(
                    f"Collection '{self.collection}' có dense size={existing}, model hiện tại ra {dim}. "
                    "Đổi model embedding thì phải dùng collection mới và index lại."
                )
        else:
            await self.client.create_collection(
                self.collection,
                vectors_config={DENSE: models.VectorParams(size=dim, distance=models.Distance.COSINE)},
                sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
            )
            # is_tenant: Qdrant tối ưu lưu trữ theo knowledge base (mỗi KB như một tenant)
            await self.client.create_payload_index(
                self.collection,
                "knowledge_base_id",
                models.KeywordIndexParams(type=models.KeywordIndexType.KEYWORD, is_tenant=True),
            )
            await self.client.create_payload_index(
                self.collection, "document_id", models.PayloadSchemaType.KEYWORD
            )
        self._ready = True

    # ------------------------------------------------------------------ write

    async def upsert_children(self, children: list[ChildChunk], title: str) -> None:
        await self.ensure_collection()
        for start in range(0, len(children), self.batch_size):
            batch = children[start : start + self.batch_size]
            texts = [c.embedding_text(title) for c in batch]
            dense_vecs = await self.dense.aembed_documents(texts)
            sparse_vecs = await asyncio.to_thread(self.sparse.encode_documents, texts)
            points = [
                models.PointStruct(
                    id=c.id,
                    vector={DENSE: d, SPARSE: _to_qdrant(s)},
                    payload={
                        "text": c.text,
                        "context": c.context,
                        "parent_id": c.parent_id,
                        "document_id": c.document_id,
                        "knowledge_base_id": c.knowledge_base_id,
                        "title": title,
                        "heading_path": c.heading_path,
                        "index": c.index,
                        **c.metadata,
                    },
                )
                for c, d, s in zip(batch, dense_vecs, sparse_vecs, strict=True)
            ]
            await self.client.upsert(self.collection, points=points, wait=True)

    async def delete_document(self, document_id: str) -> None:
        await self.ensure_collection()
        await self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="document_id", match=models.MatchValue(value=document_id))]
                )
            ),
            wait=True,
        )

    # ------------------------------------------------------------------- read

    async def search(
        self,
        query: str,
        knowledge_base_ids: list[str],
        limit: int = 30,
        prefetch_limit: int = 60,
        document_ids: list[str] | None = None,
        mode: SearchMode = "hybrid",
    ) -> list[RetrievedChild]:
        """Tìm child. Bắt buộc có knowledge_base_ids: danh sách rỗng → không trả gì (an toàn)."""
        if not knowledge_base_ids:
            return []
        await self.ensure_collection()

        must = [models.FieldCondition(key="knowledge_base_id", match=models.MatchAny(any=knowledge_base_ids))]
        if document_ids:
            must.append(models.FieldCondition(key="document_id", match=models.MatchAny(any=document_ids)))
        query_filter = models.Filter(must=must)

        dense_q = await self.dense.aembed_query(query) if mode != "sparse" else None
        sparse_q = _to_qdrant(self.sparse.encode_query(query)) if mode != "dense" else None

        if mode == "hybrid":
            response = await self.client.query_points(
                self.collection,
                prefetch=[
                    models.Prefetch(query=dense_q, using=DENSE, limit=prefetch_limit, filter=query_filter),
                    models.Prefetch(query=sparse_q, using=SPARSE, limit=prefetch_limit, filter=query_filter),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
            )
        else:
            response = await self.client.query_points(
                self.collection,
                query=dense_q if mode == "dense" else sparse_q,
                using=DENSE if mode == "dense" else SPARSE,
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
            )

        results: list[RetrievedChild] = []
        for point in response.points:
            p = point.payload or {}
            results.append(
                RetrievedChild(
                    id=str(point.id),
                    parent_id=p.get("parent_id", ""),
                    document_id=p.get("document_id", ""),
                    knowledge_base_id=p.get("knowledge_base_id", ""),
                    title=p.get("title", ""),
                    text=p.get("text", ""),
                    heading_path=list(p.get("heading_path", [])),
                    score=float(point.score),
                    context=p.get("context", ""),
                )
            )
        return results
