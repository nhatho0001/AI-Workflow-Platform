"""
pipeline.py — Indexing + truy vấn RAG bằng LangChain.

Luồng:
    file ──convert_to_markdown / describer──► markdown
         ──StructureAwareChunker──► children (embed) + parents (trả cho LLM)
         ──[tuỳ chọn] LLM viết ngữ cảnh cho từng chunk (Contextual Retrieval)
         ──► Qdrant (vector)  +  BM25 (từ khoá)  +  docstore (parent)

    câu hỏi ──► BM25 + vector (EnsembleRetriever, RRF)
            ──► [tuỳ chọn] cross-encoder rerank
            ──► đổi child → parent (bỏ trùng)
            ──► prompt + LLM ──► câu trả lời kèm nguồn [1], [2]...

Cần cài:
    pip install langchain langchain-classic langchain-text-splitters langchain-qdrant \
                qdrant-client rank_bm25
    # mô hình chạy trên máy (embedding + reranker tiếng Việt):
    pip install langchain-huggingface sentence-transformers
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from langchain_classic.retrievers import EnsembleRetriever
from langchain_classic.storage import LocalFileStore, create_kv_docstore
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import Runnable, RunnableLambda, RunnableParallel, RunnablePassthrough
from langchain_qdrant import QdrantVectorStore
from pydantic import PrivateAttr
from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from app.ai.rag.chunking import (
    ChunkerConfig,
    StructureAwareChunker,
    format_image_block,
    inline_image_descriptions,
)

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}


# ===========================================================================
# 0. Nối hai hàm của bạn vào đây
# ===========================================================================
def load_markdown(
    path: str | Path,
    convert_to_markdown: Callable[[str], str],
    describe_image: Callable[[str], str] | None = None,
) -> str:
    """Đọc 1 file thành Markdown thống nhất.

    - Ảnh rời  -> describe_image(path) bọc trong khối [HÌNH ẢNH].
    - Còn lại  -> convert_to_markdown(path); nếu Markdown còn ![...](...) và có
                  describe_image thì thay bằng mô tả.

    Nếu chữ ký hàm của bạn khác (vd convert_to_markdown(path, describer=...)),
    chỉ cần sửa trong hàm này.
    """
    path = Path(path)
    if path.suffix.lower() in IMAGE_EXT:
        if describe_image is None:
            raise ValueError(f"Cần describe_image để xử lý ảnh: {path.name}")
        return f"# {path.stem}\n\n" + format_image_block(path.name, describe_image(str(path)))
    md = convert_to_markdown(str(path))
    if describe_image is not None and "![" in md:
        md = inline_image_descriptions(md, describe_image, base_dir=path.parent)
    return md


# ===========================================================================
# 1. Mô hình (embedding / reranker) — tiếng Việt
# ===========================================================================
def make_embeddings(model_name: str = "AITeamVN/Vietnamese_Embedding", device: str = "cpu") -> Embeddings:
    """Embedding chạy trên máy. Thay bằng 'BAAI/bge-m3' nếu muốn bản gốc đa ngôn ngữ."""
    from langchain_huggingface import HuggingFaceEmbeddings

    return HuggingFaceEmbeddings(
        model_name=model_name,
        model_kwargs={"device": device},
        encode_kwargs={"normalize_embeddings": True, "batch_size": 16},
    )


def make_reranker(
    model_name: str = "AITeamVN/Vietnamese_Reranker",
    top_n: int = 6,
    device: str = "cpu",
) -> Callable[[dict], list[Document]]:
    """Cross-encoder rerank. Thay bằng 'BAAI/bge-reranker-v2-m3' nếu cần."""
    from sentence_transformers import CrossEncoder

    model = CrossEncoder(model_name, device=device, max_length=1024)

    def rerank(inp: dict) -> list[Document]:
        q, docs = inp["question"], inp["docs"]
        if not docs:
            return []
        scores = model.predict([(q, d.page_content) for d in docs])
        ranked = sorted(zip(docs, scores), key=lambda x: float(x[1]), reverse=True)[:top_n]
        for d, s in ranked:
            d.metadata["rerank_score"] = float(s)
        return [d for d, _ in ranked]

    return rerank


# ===========================================================================
# 2. BM25 cho tiếng Việt (âm tiết + cặp âm tiết liền nhau)
# ===========================================================================
_WORD_RE = re.compile(r"\w+", re.UNICODE)


def vi_tokenize(text: str) -> list[str]:
    """Tách âm tiết + ghép bigram để BM25 bắt được từ ghép ("mạ_kẽm", "thép_cuộn").

    Dùng pyvi/underthesea nếu muốn tách từ chuẩn hơn.
    """
    toks = _WORD_RE.findall(unicodedata.normalize("NFC", text).lower())
    return toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]


class VietBM25Retriever(BaseRetriever):
    """BM25 trên các child chunk (đã có tiền tố Tài liệu/Mục = 'contextual BM25')."""

    docs: list[Document]
    k: int = 20
    where: dict | None = None
    _bm25: Any = PrivateAttr(default=None)

    def model_post_init(self, __context: Any) -> None:
        from rank_bm25 import BM25Okapi

        if self.where:
            self.docs = [d for d in self.docs if _match(d.metadata, self.where)]
        self._bm25 = BM25Okapi([vi_tokenize(d.page_content) for d in self.docs]) if self.docs else None

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        if self._bm25 is None:
            return []
        scores = self._bm25.get_scores(vi_tokenize(query))
        top = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[: self.k]
        return [self.docs[i] for i in top if scores[i] > 0]


def _match(meta: dict, where: dict) -> bool:
    """where = {"department": "P.KDXK"} hoặc {"department": ["P.KDXK", "P.KT"]}"""
    for k, v in where.items():
        val = meta.get(k)
        if isinstance(v, (list, tuple, set)):
            if val not in v:
                return False
        elif val != v:
            return False
    return True


def _qdrant_filter(where: dict | None) -> qm.Filter | None:
    if not where:
        return None
    must = []
    for k, v in where.items():
        key = f"metadata.{k}"
        if isinstance(v, (list, tuple, set)):
            must.append(qm.FieldCondition(key=key, match=qm.MatchAny(any=list(v))))
        else:
            must.append(qm.FieldCondition(key=key, match=qm.MatchValue(value=v)))
    return qm.Filter(must=must)


# ===========================================================================
# 3. Contextual Retrieval (tuỳ chọn): LLM viết 1-2 câu ngữ cảnh cho mỗi chunk
# ===========================================================================
CONTEXT_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "Bạn giúp cải thiện tìm kiếm tài liệu. Viết 1-2 câu tiếng Việt ngắn gọn cho biết "
     "đoạn trích nằm ở đâu và nói về gì trong tài liệu (tên sản phẩm, mã, thời gian, "
     "đối tượng nếu có). Chỉ trả về câu ngữ cảnh, không giải thích thêm."),
    ("human", "<tai_lieu>\n{parent}\n</tai_lieu>\n\n<doan_trich>\n{chunk}\n</doan_trich>"),
])


def add_llm_context(
    children: list[Document],
    parents: list[Document],
    llm: BaseChatModel,
    max_concurrency: int = 4,
) -> None:
    """Gắn ngữ cảnh vào đầu page_content của từng child (sửa tại chỗ).

    Dùng parent (section) làm ngữ cảnh thay vì cả tài liệu để rẻ hơn. Nếu dùng
    Claude với cả tài liệu, bật prompt caching cho phần <tai_lieu>.
    """
    by_id = {p.metadata["parent_id"]: p.page_content for p in parents}
    chain = CONTEXT_PROMPT | llm | StrOutputParser()
    inputs = [{"parent": by_id[c.metadata["parent_id"]], "chunk": c.page_content} for c in children]
    contexts = chain.batch(inputs, config={"max_concurrency": max_concurrency})
    for c, ctx in zip(children, contexts):
        c.metadata["llm_context"] = ctx.strip()
        c.page_content = f"{ctx.strip()}\n\n{c.page_content}"


# ===========================================================================
# 4. Chỉ mục: Qdrant + docstore parent + BM25, cập nhật theo file
# ===========================================================================
class RAGIndex:
    def __init__(
        self,
        persist_dir: str | Path,
        embeddings: Embeddings,
        collection: str = "documents",
        chunker: StructureAwareChunker | None = None,
    ):
        self.dir = Path(persist_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.embeddings = embeddings
        self.collection = collection
        self.chunker = chunker or StructureAwareChunker(ChunkerConfig())

        self.client = QdrantClient(path=str(self.dir / "qdrant"))
        if not self.client.collection_exists(collection):
            dim = len(embeddings.embed_query("kiểm tra kích thước vector"))
            self.client.create_collection(
                collection, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE)
            )
        self.vectorstore = QdrantVectorStore(self.client, collection, embeddings)
        self.parents = create_kv_docstore(
            LocalFileStore(str(self.dir / "parents")), key_encoder=lambda k: k.replace(":", "_")
        )
        self._chunks_path = self.dir / "chunks.jsonl"
        self._manifest_path = self.dir / "manifest.json"
        self.manifest: dict = json.loads(self._manifest_path.read_text("utf-8")) if self._manifest_path.exists() else {}
        self.children: list[Document] = self._load_children()

    # ---- lưu / đọc --------------------------------------------------------
    def _load_children(self) -> list[Document]:
        if not self._chunks_path.exists():
            return []
        with self._chunks_path.open(encoding="utf-8") as f:
            return [Document(**json.loads(line)) for line in f if line.strip()]

    def _save(self) -> None:
        with self._chunks_path.open("w", encoding="utf-8") as f:
            for d in self.children:
                f.write(json.dumps({"page_content": d.page_content, "metadata": d.metadata}, ensure_ascii=False) + "\n")
        self._manifest_path.write_text(json.dumps(self.manifest, ensure_ascii=False, indent=2), "utf-8")

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))

    # ---- thêm / xoá -------------------------------------------------------
    def remove_source(self, source: str) -> None:
        old = self.manifest.pop(source, None)
        if not old:
            return
        self.vectorstore.delete(ids=[self._point_id(c) for c in old["chunk_ids"]])
        self.parents.mdelete(old["parent_ids"])
        self.children = [d for d in self.children if d.metadata["source"] != source]

    def add_markdown(
        self,
        markdown: str,
        source: str,
        title: str | None = None,
        extra_metadata: dict | None = None,
        context_llm: BaseChatModel | None = None,
    ) -> dict:
        children, parents = self.chunker.split(markdown, source, title, extra_metadata)
        h = children[0].metadata["content_hash"] if children else ""
        if self.manifest.get(source, {}).get("content_hash") == h:
            return {"source": source, "status": "unchanged"}
        self.remove_source(source)
        if not children:
            return {"source": source, "status": "empty"}
        if context_llm is not None:
            add_llm_context(children, parents, context_llm)

        self.vectorstore.add_documents(children, ids=[self._point_id(c.metadata["chunk_id"]) for c in children])
        self.parents.mset([(p.metadata["parent_id"], p) for p in parents])
        self.children.extend(children)
        self.manifest[source] = {
            "content_hash": h,
            "chunk_ids": [c.metadata["chunk_id"] for c in children],
            "parent_ids": [p.metadata["parent_id"] for p in parents],
        }
        self._save()
        return {"source": source, "status": "indexed", "children": len(children), "parents": len(parents)}

    def add_files(
        self,
        paths: Iterable[str | Path],
        convert_to_markdown: Callable[[str], str],
        describe_image: Callable[[str], str] | None = None,
        extra_metadata: dict | Callable[[Path], dict] | None = None,
        context_llm: BaseChatModel | None = None,
    ) -> list[dict]:
        report = []
        for p in map(Path, paths):
            try:
                md = load_markdown(p, convert_to_markdown, describe_image)
                meta = extra_metadata(p) if callable(extra_metadata) else extra_metadata
                report.append(self.add_markdown(md, str(p), p.stem, meta, context_llm))
            except Exception as e:  # một file lỗi không làm dừng cả lô
                report.append({"source": str(p), "status": "error", "error": repr(e)})
        return report

    # ---- truy vấn ----------------------------------------------------------
    def retriever(
        self,
        k_dense: int = 20,
        k_bm25: int = 20,
        weights: Sequence[float] = (0.4, 0.6),
        where: dict | None = None,
    ) -> BaseRetriever:
        """Hybrid BM25 + vector, gộp bằng Reciprocal Rank Fusion. Trả về CHILD chunk."""
        dense = self.vectorstore.as_retriever(search_kwargs={"k": k_dense, "filter": _qdrant_filter(where)})
        bm25 = VietBM25Retriever(docs=self.children, k=k_bm25, where=where)
        return EnsembleRetriever(retrievers=[bm25, dense], weights=list(weights), id_key="chunk_id")

    def to_parents(self, children: list[Document], max_parents: int = 4) -> list[Document]:
        """Đổi child → parent, giữ thứ tự xếp hạng, bỏ trùng."""
        order: list[str] = []
        hits: dict[str, list[str]] = {}
        for c in children:
            pid = c.metadata["parent_id"]
            if pid not in hits:
                order.append(pid)
                hits[pid] = []
            hits[pid].append(c.metadata["chunk_id"])
        order = order[:max_parents]
        out = []
        for pid, doc in zip(order, self.parents.mget(order)):
            if doc is not None:
                doc.metadata["matched_chunks"] = hits[pid]
                out.append(doc)
        return out

    def search_chain(
        self,
        reranker: Callable[[dict], list[Document]] | None = None,
        max_parents: int = 4,
        where: dict | None = None,
        **retriever_kwargs,
    ) -> Runnable:
        """question:str -> list[Document] (parent). Dùng được độc lập để debug."""
        base = self.retriever(where=where, **retriever_kwargs)
        rerank = RunnableLambda(reranker) if reranker else RunnableLambda(lambda x: x["docs"][:12])
        return (
            {"question": RunnablePassthrough(), "docs": base}
            | rerank
            | RunnableLambda(lambda docs: self.to_parents(docs, max_parents))
        )


# ===========================================================================
# 5. Chuỗi hỏi-đáp
# ===========================================================================
ANSWER_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "Bạn là trợ lý tra cứu tài liệu nội bộ. Chỉ trả lời dựa trên phần TÀI LIỆU bên dưới. "
     "Ghi nguồn dạng [1], [2] sau mỗi ý. Nếu tài liệu không có thông tin, nói rõ là không tìm thấy. "
     "Trả lời bằng tiếng Việt."),
    ("human", "TÀI LIỆU:\n{context}\n\nCÂU HỎI: {question}"),
])


def format_docs(docs: list[Document]) -> str:
    parts = []
    for i, d in enumerate(docs, 1):
        m = d.metadata
        where = f"{m.get('title', '')}" + (f" › {m['section']}" if m.get("section") else "")
        parts.append(f"[{i}] ({where})\n{d.page_content}")
    return "\n\n---\n\n".join(parts)


def build_rag_chain(search: Runnable, llm: BaseChatModel) -> Runnable:
    """question:str -> {"answer": str, "sources": list[Document]}"""
    return (
        RunnableParallel(question=RunnablePassthrough(), sources=search)
        | RunnablePassthrough.assign(
            answer=(
                RunnableLambda(lambda x: {"question": x["question"], "context": format_docs(x["sources"])})
                | ANSWER_PROMPT
                | llm
                | StrOutputParser()
            )
        )
    )