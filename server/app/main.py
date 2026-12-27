import json
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from app.core.config import settings
from app.router import api_router
from app.core.storage import FileStorage , LocalFileStorage
from app.modules.knowledge.ingest import init_rag_engine
from app.modules.knowledge.storage import init_file_store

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
file_store = init_file_store()
rag_engine = init_rag_engine()
app.state.file_storage = file_store
app.state.rag_engine = rag_engine
app.include_router(api_router)

@app.get("/health")
def healthServer():
    return {
        "status" :  True ,
        "message" :  "Server is runing"
    }