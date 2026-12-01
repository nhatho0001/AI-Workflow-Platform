from fastapi import APIRouter , HTTPException
from app.modules.knowledge.schemas import KnowladgeCreate , KnowladgeUpdate , KnowladgeResponse
from app.core.dependencies import DBSession ,  AdminUser , CurrentUser
from app.modules.knowledge.models import Classification , KnowledgeBase
from app.modules.knowledge.services import get_knowladge_of_user , knowladge_service , check_user_access_to_knowladge
import uuid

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
async def updaate_knowladge_base(payload :KnowladgeUpdate ,knowladge_id : uuid.UUID , db : DBSession ,  user : AdminUser):
    return await knowladge_service.update(db, knowladge_id , payload)

    