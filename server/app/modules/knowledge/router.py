from fastapi import APIRouter , HTTPException
from app.modules.knowledge.schemas import KnowladgeCreate , KnowladgeUpdate , KnowladgeResponse
from app.core.dependencies import DBSession ,  AdminUser , CurrentUser
from app.modules.knowledge.models import Classification , KnowledgeBase
from app.modules.knowledge.services import get_knowladge_of_user , knowladge_service

router =  APIRouter(prefix= "/knowledge" , 
                    tags= ["knowledge-base"],
                    responses={404: {"description": "Not found"}}
                    )

@router.get('/', response_model=list(KnowladgeResponse))
async def get_knowladge_base(filter : Classification , db : DBSession ,  user :  CurrentUser):
    knowladge_base = get_knowladge_of_user(db , filter , user.id)
    if knowladge_base is None : 
        return HTTPException(status_code = 404 ,  detail = "Not found")
        