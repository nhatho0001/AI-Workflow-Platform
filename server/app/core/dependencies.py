import uuid

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError
from sqlalchemy.ext.asyncio import AsyncSession
from app.modules.users.models import Status, User
from app.modules.auth.utils import decode_token
from app.modules.users.service import user_service
from app.core.database import get_session
from app.core.storage import FileStorage
from typing import Annotated
from app.modules.knowledge.ingestion import InProcessIngestionQueue

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_session),
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(token)
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
        if payload.get("token_type") != "access_token":
            raise credentials_exception
        user_uuid = uuid.UUID(user_id)
    except (JWTError, ValueError):
        raise credentials_exception

    user = await user_service.get(db, user_uuid)
    if user is None:
        raise credentials_exception
    return user

async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if current_user.status != Status.Active:
        raise HTTPException(status_code=403, detail="Inactive user")
    return current_user


async def get_current_admin(
    current_user: User = Depends(get_current_active_user),
) -> User:
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user

def get_file_storage(request: Request) -> FileStorage:
    return request.app.state.file_storage

def get_queue_pieline_embeding(request: Request)-> InProcessIngestionQueue:
    return request.app.state.queue

QueueDep = Annotated[InProcessIngestionQueue, Depends(get_queue_pieline_embeding)]
FileStorageDep = Annotated[FileStorage, Depends(get_file_storage)]
DBSession = Annotated[AsyncSession ,  Depends(get_session)]
CurrentUser  = Annotated[User, Depends(get_current_active_user)]
AdminUser    = Annotated[User, Depends(get_current_admin)]