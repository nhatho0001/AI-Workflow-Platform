from app.modules.base import CRUDBase
from app.modules.knowledge.schemas import KnowladgeCreate , KnowladgeUpdate  , KnowladgeResponse , KnowladgeGrantsCreate , KnowladgeGrantsUpdate , KnowladgeGrantsResponse
from app.modules.knowledge.models import KnowledgeBase
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select , and_ , or_ , exists
from sqlalchemy.orm import selectinload
from fastapi import HTTPException
from app.modules.knowledge.models import Classification , KnowledgeBase , KnowledgeBaseGrants
from app.modules.groups.models import GroupMember , Group
from app.modules.users.models import User
import uuid

knowladge_service =  CRUDBase[KnowledgeBase , KnowladgeCreate , KnowladgeUpdate](KnowledgeBase)
knowladge_grants_service = CRUDBase[KnowledgeBaseGrants , KnowladgeGrantsCreate , KnowladgeGrantsUpdate](KnowledgeBaseGrants)

async def get_knowladge_of_user(db: AsyncSession , classification :  Classification | None , user_id : uuid.UUID):
    is_member = (
        exists()
        .where(GroupMember.group_id == KnowledgeBase.owner_group_id)
        .where(GroupMember.user_id == user_id)
        .where(KnowledgeBase.classification.in_([Classification.Department, Classification.Restricted]))
    )

    is_permission = (
        exists()
        .where(KnowledgeBaseGrants.kb_id == KnowledgeBase.id)
        .where(KnowledgeBaseGrants.subject_type == "user")
        .where(KnowledgeBaseGrants.subject_id == user_id)
        .where(KnowledgeBase.classification.in_([Classification.Restricted, Classification.Secret]))
        .where(KnowledgeBase.owner_group_id == Group.id)
    )

    is_admin = (exists()
                .where(User.id == user_id)
                .where(User.role == "admin")
            )

    stmt = select(
        KnowledgeBase
    ).where(
        or_(KnowledgeBase.classification == Classification.PUBLIC , KnowledgeBase.classification == Classification.Internal , is_member , is_permission , is_admin)
    )

    if classification is not None:
        stmt = stmt.where(KnowledgeBase.classification == classification)

    result = await db.execute(stmt)
    return result.scalars().all()

async def check_user_access_to_knowladge(db , knowladge_id : uuid.UUID ,  user_id : uuid.UUID):

    is_group = (exists()
                .where(GroupMember.group_id == KnowledgeBase.owner_group_id)
                .where(GroupMember.user_id == user_id)
                .where(KnowledgeBase.id == knowladge_id)
            )

    is_permission = (
        exists()
        .where(KnowledgeBaseGrants.kb_id == knowladge_id)
        .where(KnowledgeBaseGrants.subject_type == "user")
        .where(KnowledgeBaseGrants.subject_id == user_id)
        .where(KnowledgeBase.classification.in_([Classification.Restricted, Classification.Secret]))
    )

    is_admin = (exists()
                .where(User.id == user_id)
                .where(User.role == "admin")
    )
    stmt = select(
        KnowledgeBase
    ).where(
        or_(is_group , is_permission , is_admin)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()
async def check_user_ownership_of_knowladge(db , knowladge : KnowledgeBase ,  user : User):
    if user.role == 'admin':
        return True
    if KnowledgeBase.classification in [Classification.Public , Classification.Internal]:
        return False
    elif KnowledgeBase.classification in [Classification.Department , Classification.Restricted] :
        admin_group = await db.execute(select(GroupMember).where(GroupMember.group_id == knowladge.owner_group_id , GroupMember.user_id == user.id , GroupMember.role == 'admin'))
        if admin_group.scalar_one_or_none():
            return True
    elif KnowledgeBase.classification == Classification.Secret:
        stmt = select(
            KnowledgeBaseGrants
        ).where(
            KnowledgeBaseGrants.kb_id == knowladge.id,
            KnowledgeBaseGrants.subject_type == "user",
            KnowledgeBaseGrants.subject_id == user.id,
        )
        result = await db.execute(stmt)
        if result.scalar_one_or_none():
            return True
    return False
async def check_condition_knowladge_update(db: AsyncSession , payload: KnowladgeUpdate , knowladge: KnowledgeBase , user_id : uuid.UUID) -> bool:
    if payload.classification in [Classification.Department , Classification.Restricted] and (payload.owner_group_id is None  and knowladge.owner_group_id is None):
        return False
    return True

async def check_subject_is_active(db: AsyncSession , subject_type : str , subject_id : uuid.UUID) -> bool:
    if subject_type == "user":
        stmt = select(User).where(User.id == subject_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none() is not None
    elif subject_type == "group":
        stmt = select(Group).where(Group.id == subject_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none() is not None
    else:
        raise ValueError("Invalid subject type. Must be 'user' or 'group'.")

async def get_all_grants_of_knowladge(db: AsyncSession , knowladge_id : uuid.UUID):
    stmt = select(
        KnowledgeBaseGrants
    ).where(
        KnowledgeBaseGrants.kb_id == knowladge_id
    )
    result = await db.execute(stmt)
    return result.scalars().all()