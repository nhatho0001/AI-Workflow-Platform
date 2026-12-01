from app.modules.base import CRUDBase
from app.modules.knowledge.schemas import KnowladgeCreate , KnowladgeUpdate 
from app.modules.knowledge.models import KnowledgeBase
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select , and_ , or_ , exists
from app.modules.knowledge.models import Classification , KnowledgeBase
from app.modules.groups.models import GroupMember , Group
import uuid

knowladge_service =  CRUDBase[KnowledgeBase , KnowladgeCreate , KnowladgeUpdate](KnowledgeBase)

async def get_knowladge_of_user(db: AsyncSession , classification :  Classification | None , user_id : uuid.UUID):
    is_member = (
        exists()
        .where(GroupMember.group_id == KnowledgeBase.owner_group_id)
        .where(GroupMember.user_id == user_id)
    )

    stmt = select(
        KnowledgeBase.id,
        KnowledgeBase.owner_group_id,
        KnowledgeBase.classification,
        KnowledgeBase.name,
    ).where(
        or_(KnowledgeBase.classification == Classification.PUBLIC , KnowledgeBase.classification == Classification.Internal , is_member)
    )

    if classification is not None:
        stmt = stmt.where(KnowledgeBase.classification == classification)

    result = await db.execute(stmt)
    return result.all()

async def check_user_access_to_knowladge(db , knowladge_id : uuid.UUID ,  user_id : uuid.UUID):
    is_group = (exists()
                .where(GroupMember.group_id == KnowledgeBase.owner_group_id)
                .where(GroupMember.user_id == user_id)
            )
    stmt = select(
        KnowledgeBase
    ).where(
        or_(is_group , KnowledgeBase.id == knowladge_id)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()