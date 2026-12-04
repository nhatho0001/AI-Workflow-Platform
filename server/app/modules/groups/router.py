from fastapi import APIRouter
from app.modules.groups.services import get_user_of_groups, group_service, group_member_service, get_user_group_ids, get_is_manager , get_member_groups
from app.modules.groups.schemas import GroupCreate, GroupUpdate, GroupMemberBase , GroupResponse , GroupMemberOut , GroupMemberUpdate
from sqlalchemy.ext.asyncio import AsyncSession
from app.modules.groups.models import Group, GroupMember
from app.core.dependencies import CurrentUser, AdminUser , DBSession
from fastapi import HTTPException
from sqlalchemy import select
import uuid


router = APIRouter(
    prefix="/groups",
    tags=["groups"],
    responses={404: {"description": "Not found"}},
)

@router.get("/" , summary="Get all groups" , response_model=list[GroupResponse])
async def get_groups(db: DBSession , admin_user: AdminUser , skip: int = 0, limit: int = 100):
    return await group_service.get_multi(db, skip, limit)

@router.get("/{group_id}" , summary="Get group by ID" , response_model=GroupResponse)
async def get_group(group_id: int, db: DBSession ,  admin_user: AdminUser):
    group = await group_service.get(db, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return group

@router.post("/create" , summary="Create a new group" , response_model=GroupResponse)
async def create_group(group_in: GroupCreate, db: DBSession , admin_user: AdminUser):
    return await group_service.create(db, obj_in=group_in)

@router.patch("/{group_id}" , summary="Update a group" , response_model=GroupResponse)
async def update_group(group_id: int, group_in: GroupUpdate, db: DBSession , admin_user: AdminUser):
    group = await group_service.get(db, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return await group_service.update(db, db_obj=group, obj_in=group_in)

@router.delete("/{group_id}" , summary="Delete a group" , status_code=204)
async def delete_group(group_id: int, db: DBSession , admin_user: AdminUser):
    group = await group_service.get(db, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    await group_service.remove(db, id=group_id)

@router.get("/me", summary="Get groups for current user", response_model=list[GroupMemberOut])
async def get_group_me(db: DBSession , current_user: CurrentUser):
    groups  =  await get_user_group_ids(db , current_user.id)
    return groups

@router.get("/{group_id}/members", summary="Get members of a group", response_model=list[GroupMemberOut])
async def get_group_members(group_id: int, db: DBSession , current_user: CurrentUser):
    group = await group_service.get(db, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    is_manager = await get_is_manager(db, current_user.id, group_id)
    if not is_manager and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized to view members of this group")
    members = await get_user_of_groups(db, group_id)
    return members

@router.post("/members", summary="Add a member to a group", response_model=GroupMemberOut)
async def add_group_member(member_in: GroupMemberBase, db: DBSession , current_user: CurrentUser):
    group = await group_service.get(db, member_in.group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    is_manager = await get_is_manager(db, current_user.id, member_in.group_id)
    if not is_manager and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized to add members to this group")
    member = await group_member_service.create(db, obj_in=member_in)
    return member

@router.patch("/{group_id}/{user_id}/members", summary="Update a member's role in a group", response_model=GroupMemberOut)
async def update_group_member(group_id: uuid.UUID, user_id: uuid.UUID, member_in: GroupMemberUpdate, db: DBSession , current_user: CurrentUser):
    # Implementation for updating a member's role in a group
    is_manager = await get_is_manager(db, current_user.id, group_id)
    if not is_manager and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized to update members in this group")
    # Check if the member exists
    result = await get_member_groups(db, group_id, user_id)
    if not result:
        raise HTTPException(status_code=404, detail="Member not found in the group")
    member = await group_member_service.update(db, db_obj=result, obj_in=member_in)
    return member

@router.delete("/{group_id}/{user_id}/members", summary="Remove a member from a group", status_code=204)
async def remove_group_member(group_id: uuid.UUID, user_id: uuid.UUID, db: DBSession , current_user: CurrentUser):
    # Implementation for removing a member from a group
    is_manager = await get_is_manager(db, current_user.id, group_id)
    if not is_manager and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Not authorized to remove members from this group")
    # Check if the member exists
    result = await get_member_groups(db, group_id, user_id)
    if not result:
        raise HTTPException(status_code=404, detail="Member not found in the group")
    await group_member_service.remove(db, id=result.id)