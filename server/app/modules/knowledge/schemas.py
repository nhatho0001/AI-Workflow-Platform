from pydantic import BaseModel , Field
from app.modules.knowledge.models import Classification
from app.modules.groups.schemas import GroupResponse
from server.app.modules.ai_models.schemas import AIModelResponse
import uuid


class SchemalKnowladgeBase(BaseModel):
    name: str = Field(...,  description="The name of the knowladge")
    description: str | None = Field(None , description="The description of the knowladge")
    classification: Classification = Field(...,  "The classificatom of the knowladge")

class KnowladgeCreate(SchemalKnowladgeBase):
    owner_group_id:  uuid.UUID = Field(... , description="The owner group of the knowladge")
    embedding_model_id:  uuid.UUID = Field(... , description="The embeding model id of the knowladge")
    chunk_size : int = Field(... , description= "Chunk size of the knowdlage")
    chunk_overlap : int = Field(... , description= "Chunk overlap of the knowladge")
    is_archived : bool =  Field(... , descriptions= "Knowladge is active")

class KnowladgeUpdate(SchemalKnowladgeBase):
    owner_group_id:  uuid.UUID = Field(... , description="The owner group of the knowladge")
    embedding_model_id:  uuid.UUID = Field(... , description="The embeding model id of the knowladge")
    chunk_size : int = Field(... , description= "Chunk size of the knowdlage")
    chunk_overlap : int = Field(... , description= "Chunk overlap of the knowladge")
    is_archived : bool =  Field(... , descriptions= "Knowladge is active")

class KnowladgeResponse(SchemalKnowladgeBase):
    id: uuid.UUID = Field(... ,  'The ID of the knowladge')
    owner_group: GroupResponse | None = Field(None , description="The owner group of the knowladge")
    embedding_model: AIModelResponse | None = Field(None , description="The embeding model of the knowladge")


class KnowladgeGrantsBase(BaseModel):
    kb_id: uuid.UUID = Field(... ,  'The ID of the knowladge')
    subject_type: str = Field(... ,  'The subject type of the knowladge grants')
    subject_id: uuid.UUID = Field(... ,  'The subject ID of the knowladge grants')
    granted_by: uuid.UUID = Field(... ,  'The granted by of the knowladge grants')
    
class KnowladgeGrantsResponse(BaseModel):
    pass

class KnowladgeGrantsCreate(BaseModel):
    pass

class KnowladgeGrantsUpdate(BaseModel):
    pass
    