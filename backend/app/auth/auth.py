import uuid
from datetime import datetime, timedelta
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import jwt, JWTError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models.user_model import UserModel
from app.models.user_session_model import UserSessionModel

SECRET_KEY = settings.SECRET_KEY
REFRESH_SECRET_KEY = settings.REFRESH_SECRET_KEY
ALGORITHM = settings.ALGORITHM
ACCESS_TOKEN_EXPIRE_MINUTES = settings.ACCESS_TOKEN_EXPIRE_MINUTES
REFRESH_TOKEN_EXPIRE_DAYS = settings.REFRESH_TOKEN_EXPIRE_DAYS

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="login")

def create_access_token(data: dict, expires_delta: timedelta | None = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta if expires_delta else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    jti = str(uuid.uuid4())
    to_encode.update({
        "exp": expire,
        "jti": jti,
        "type": "access"
    })
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def create_refresh_token(data: dict, expires_delta: timedelta | None = None):
    """
    Crea un refresh token con duración más larga
    """
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta if expires_delta else timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS))
    jti = str(uuid.uuid4())
    to_encode.update({
        "exp": expire,
        "jti": jti,
        "type": "refresh"
    })
    encoded_jwt = jwt.encode(to_encode, REFRESH_SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def verify_refresh_token(token: str) -> dict | None:
    """
    Verifica un refresh token y retorna el payload si es válido
    """
    try:
        payload = jwt.decode(token, REFRESH_SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "refresh":
            return None
        return payload
    except JWTError:
        return None


def get_token_expiration(token: str, is_refresh: bool = False) -> datetime | None:
    """
    Obtiene la fecha de expiración de un token sin verificar la firma
    """
    try:
        secret = REFRESH_SECRET_KEY if is_refresh else SECRET_KEY
        payload = jwt.decode(token, secret, algorithms=[ALGORITHM], options={"verify_exp": False})
        exp = payload.get("exp")
        if exp:
            return datetime.utcfromtimestamp(exp)
        return None
    except JWTError:
        return None

def get_token_jti(token: str) -> str | None:
    """
    Extrae el JTI (JWT ID) de un token
    
    Args:
        token: JWT token
        
    Returns:
        JTI del token o None si no existe
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM], options={"verify_exp": False})
        return payload.get("jti")
    except JWTError:
        return None

def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def is_session_closed(db: AsyncSession, jti: str | None) -> bool:
    """
    True solo si la sesión fue cerrada de forma explícita. Un token sin registro
    de sesión se acepta: registrar la sesión en el login puede fallar sin bloquearlo.
    """
    if not jti:
        return False
    result = await db.execute(
        select(UserSessionModel.is_active).where(UserSessionModel.token_jti == jti)
    )
    return result.scalars().first() is False


async def authenticate(token: str, db: AsyncSession) -> UserModel:
    """Valida el token, que el usuario siga habilitado y que su sesión no esté cerrada."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise _unauthorized("Token inválido o expirado")

    username = payload.get("sub")
    if username is None:
        raise _unauthorized("Token inválido o sin usuario")

    result = await db.execute(select(UserModel).where(UserModel.str_username == username))
    user = result.scalar_one_or_none()
    if not user:
        raise _unauthorized("Usuario no encontrado en la base de datos")
    if not user.bln_allow_entry:
        raise _unauthorized("Usuario deshabilitado")
    if await is_session_closed(db, payload.get("jti")):
        raise _unauthorized("La sesión fue cerrada")
    return user


async def get_current_user(token: str = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db)) -> str:
    """Nombre de usuario autenticado"""
    return (await authenticate(token, db)).str_username


async def get_current_user_obj(token: str = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db)):
    """
    Obtiene el objeto completo UserModel del usuario autenticado
    """
    return await authenticate(token, db)
