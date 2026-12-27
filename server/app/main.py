import json
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from app.core.config import settings
from app.router import api_router
from app.core.storage import FileStorage , LocalFileStorage
# from app.modules.knowledge.ingest import init_rag_engine
from app.ai.rag import DocumentMeta, RagEngine, RagSettings, build_rag_engine
from app.modules.knowledge.parent_store import PostgresParentStore
from app.core.database import AsyncSessionLocal

class UTF8JSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, ensure_ascii=False).encode("utf-8")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    default_response_class=UTF8JSONResponse,
)
file_store = LocalFileStorage(settings.KNOWLEDGE_STORAGE_DIR)
rag_settings = RagSettings(
    qdrant_url=settings.QDRANT_URL,
    qdrant_api_key=settings.QDRANT_API_KEY,
    embedding_provider=settings.RAG_EMBEDDING_PROVIDER,
    embedding_model=settings.RAG_EMBEDDING_MODEL,
    use_contextual=settings.RAG_USE_CONTEXTUAL,
    use_reranker=settings.RAG_USE_RERANKER,
)
rag_engine = build_rag_engine(rag_settings, PostgresParentStore(AsyncSessionLocal))
app.state.file_storage = file_store
app.state.rag_engine = rag_engine
app.include_router(api_router)

@app.get("/health")
def healthServer():
    return {
        "status" :  True ,
        "message" :  "Server is runing"
    }