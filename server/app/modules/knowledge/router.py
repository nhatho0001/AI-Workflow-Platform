from fastapi import APIRouter , HTTPException
from app.modules.knowledge.schemas import KnowladgeCreate , KnowladgeUpdate , KnowladgeResponse
from app.core.dependencies import DBSession ,  AdminUser , CurrentUser
from app.modules.knowledge.models import Classification , KnowledgeBase , KnowledgeBaseGrants
from app.modules.knowledge.services import check_condition_knowladge_update, check_user_ownership_of_knowladge, get_knowladge_of_user , knowladge_service , check_user_access_to_knowladge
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