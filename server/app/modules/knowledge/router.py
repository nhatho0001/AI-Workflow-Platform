from fastapi import APIRouter, File , HTTPException , UploadFile
from langchain_protocol import Annotated
from app.modules.knowledge.schemas import DocumentUpdate, KnowladgeCreate, KnowladgeGrantsCreate, KnowladgeGrantsResponse , KnowladgeUpdate , KnowladgeResponse , DocumentResponse, DocumentCreate , UploadResult
from app.core.dependencies import DBSession ,  AdminUser , CurrentUser, FileStorageDep , QueueDep
from app.modules.knowledge.models import Classification, DocumentStatus , KnowledgeBase , KnowledgeBaseGrants
from app.modules.knowledge.services import check_condition_knowladge_update, check_subject_is_active, check_user_ownership_of_knowladge, delete_document, get_all_grants_of_knowladge, get_documents_of_knowladge, get_grants_from_user_kb, get_knowladge_of_user , knowladge_service , check_user_access_to_knowladge , knowladge_grants_service, reindex_document_of_knowladge_base_service, upload_documents , get_document_of_knowladge
from app.modules.groups.models import GroupMember , Group
import uuid

from server.app.modules.groups.models import GroupMember

router =  APIRouter(prefix= "/knowledge-base" , 
                    tags= ["knowledge-base"],
                    responses={404: {"description": "Not found"}}
                    )

@router.get('/', response_model=list(KnowladgeResponse))
async def get_knowladge_base(filter : Classification , db : DBSession ,  user :  CurrentUser):
    knowladge_base = get_knowladge_of_user(db , filter , user.id)
    if knowladge_base is None : 
        raise HTTPException(status_code = 404 ,  detail = "Not found")

    return knowladge_base

@router.get('/{knowladge_id}' ,  response_class=KnowladgeResponse)
async def get_knowladge_base_id(knowladge_id : uuid.UUID ,  db : DBSession ,  user : CurrentUser):
    knowladge_base = await knowladge_service.get(db=db , id = knowladge_id)
    if not knowladge_base: 
        raise HTTPException(status_code=404, detail="Knowladge is not found")
    if knowladge_base.classification ==  'public' or knowladge_base.classification == 'Internal':
        return knowladge_base
    
    knowladge_base_private =  await check_user_access_to_knowladge(db , knowladge_id , user.id)
    if not knowladge_base_private:
        raise HTTPException(status_code = 403, detail="Forbiden!")

    return knowladge_base_private

@router.patch('/{knowladge_id}' ,  response_class = KnowladgeResponse)
async def updaate_knowladge_base(payload :KnowladgeUpdate ,knowladge_id : uuid.UUID , db : DBSession ,  user : CurrentUser):
    # Check if the user is the owner of the knowledge base
    knowladge_base = await knowladge_service.get(db, knowladge_id)
    if not knowladge_base:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    if not await check_user_ownership_of_knowladge(db, knowladge_id, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to update the knowledge base")
    check_conditions = await check_condition_knowladge_update(db, payload, knowladge_base, user.id)
    if not check_conditions:
        raise HTTPException(status_code=403, detail="Not allowed to update the knowledge base due to classification department or restricted conditions not groups_id_owners")

    return await knowladge_service.update(db, knowladge_id , payload)

@router.delete('/{knowladge_id}' ,  response_class = KnowladgeResponse)
async def delete_knowladge_base(knowladge_id : uuid.UUID , db : DBSession ,  user : AdminUser):
    return await knowladge_service.delete(db, knowladge_id)
    return [row[0] for row in result.fetchall()]

@router.post('/{knowladge_id}/grants' ,  response_class = KnowladgeResponse)
async def add_grants_to_knowladge_base(knowladge_id : uuid.UUID , payload : KnowladgeGrantsCreate , db : DBSession ,  user : CurrentUser):
    knowladge_base = await knowladge_service.get(db, knowladge_id)
    if not knowladge_base:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    if knowladge_base.classification == Classification.Public or knowladge_base.classification == Classification.Internal:
        raise HTTPException(status_code=403, detail="Cannot add grants to public or internal knowledge base")
    if payload.subject_type not in ["user", "group"] or (payload.subject_type == "group" and knowladge_base.classification != "restricted") or (payload.subject_type == "user" and knowladge_base.classification != "secret"):
        raise HTTPException(status_code=400, detail="Invalid subject type. Must be 'user' for knowledge base restricted or 'group' for knowledge base secret")
    if not await check_subject_is_active(db , payload.subject_type , payload.subject_id) :
        raise HTTPException(status_code=400, detail="Invalid subject. The specified subject is not active.")
    if not await check_user_ownership_of_knowladge(db, knowladge_id, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to add grants to the knowledge base")
    payload.kb_id = knowladge_id
    payload.granted_by = user.id
    return await knowladge_grants_service.create(db, payload)

@router.get('/{knowladge_id}/grants' ,  response_class = list(KnowladgeGrantsResponse))
async def get_grants_of_knowladge_base(knowladge_id : uuid.UUID , db : DBSession ,  user : CurrentUser):
    knowladge_base = await knowladge_service.get(db, knowladge_id)
    if not knowladge_base:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    if knowladge_base.classification not in [Classification.Restricted, Classification.Secret]:
        raise HTTPException(status_code=403, detail="Not have grants for public or internal or departmental knowledge base")
    if not await check_user_ownership_of_knowladge(db, knowladge_id, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to view grants of the knowledge base")
    return await get_all_grants_of_knowladge(db, knowladge_id)

@router.delete('/{knowladge_id}/grants/{user_id}' ,  response_class = KnowladgeGrantsResponse)
async def delete_grants_of_knowladge_base(knowladge_id : uuid.UUID , user_id : uuid.UUID , db : DBSession ,  user : CurrentUser):
    if not await check_user_ownership_of_knowladge(db, knowladge_id, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to delete grants of the knowledge base")
    grant = await get_grants_from_user_kb(db, knowladge_id, user_id)
    if not grant:
        raise HTTPException(status_code=404, detail="Grant not found")
    return await knowladge_grants_service.delete(db, grant.id)


@router.get('/{knowladge_id}/documents' ,  response_class = list(DocumentResponse))
async def get_documents_of_knowladge_base(knowladge_id : uuid.UUID , db : DBSession ,  user : CurrentUser , status_filter: DocumentStatus | None = None):
    if not await check_user_access_to_knowladge(db , knowladge_id , user.id):
        raise HTTPException(status_code=403, detail="Not allowed to view documents of the knowledge base")
    return await get_documents_of_knowladge(db, knowladge_id ,  status_filter)

@router.post('/{knowladge_id}/documents' ,  response_class = UploadResult)
async def add_document_to_knowladge_base(knowladge_id : uuid.UUID ,  storage : FileStorageDep , queue : QueueDep , payload : DocumentCreate , db : DBSession ,  user : CurrentUser ,  file : Annotated[UploadFile, File(description="Các file PDF, DOCX, TXT, MD")]):
    knowladge_base = await knowladge_service.get(db, knowladge_id)
    if not knowladge_base:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    if not await check_user_ownership_of_knowladge(db, knowladge_base, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to add documents to the knowledge base")
    upload_result = await upload_documents(db, user , knowladge_base , file ,storage = storage)
    if isinstance(upload_result , UploadResult) and len(upload_result.accepted) > 0:
        for doc in upload_result.accepted :
            queue.enqueue(doc.id)
    return upload_result

@router.get('/{knowladge_id}/documents/{document_id}' ,  response_class = DocumentResponse)
async def get_document_of_knowladge_base(knowladge_id : uuid.UUID , document_id : uuid.UUID , db : DBSession ,  user : CurrentUser):
    if not await check_user_access_to_knowladge(db , knowladge_id , user.id):
        raise HTTPException(status_code=403, detail="Not allowed to view this document")
    return await get_document_of_knowladge(db, knowladge_id , document_id)

@router.delete('/{knowladge_id}/documents/{document_id}' ,  status_code=204)
async def delete_document_of_knowladge_base(knowladge_id : uuid.UUID , document_id : uuid.UUID ,  storage : FileStorageDep , db : DBSession ,  user : CurrentUser):
    documents =  await get_document_of_knowladge(db, knowladge_id , document_id)
    if not documents:
        raise HTTPException(status_code=404, detail="Document not found")
    if not await check_user_ownership_of_knowladge(db, documents, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to delete this document")
    if documents.status == DocumentStatus.Pending:
        raise HTTPException(status_code=409, detail="Document status 'Pending' can't be deleted")
    await delete_document(db, knowladge_id , documents , storage = storage)

@router.patch('/{knowladge_id}/documents/{document_id}/reindex' ,  response_class = DocumentResponse)
async def reindex_document_of_knowladge_base(knowladge_id : uuid.UUID , document_id : uuid.UUID ,  storage : FileStorageDep ,  payload : DocumentUpdate , db : DBSession ,  user : CurrentUser):
    documents =  await get_document_of_knowladge(db, knowladge_id , document_id)
    if not documents:
        raise HTTPException(status_code=404, detail="Document not found")
    if not await check_user_ownership_of_knowladge(db, documents, user.id):
        raise HTTPException(status_code=403, detail="Not allowed to delete this document")
    if documents.status in [DocumentStatus.Failed , DocumentStatus.Ready] and not documents.is_archived:
        return await reindex_document_of_knowladge_base_service(db, knowladge_id , documents , storage = storage)
    else :
        raise HTTPException(status_code=409, detail="Document can't be reindexed with status not 'Failed' or 'Ready' and is_archived")
