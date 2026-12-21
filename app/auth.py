from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import Branch, Organisation, User, UserRole, UserSession
from app.security import (
    LoginLimiter,
    create_token,
    hash_password,
    hash_token,
    verify_password,
)

SESSION_LENGTH = timedelta(hours=12)

router = APIRouter(prefix="/auth", tags=["auth"])
login_limiter = LoginLimiter(max_attempts=5, period_seconds=15 * 60)
bearer = HTTPBearer(auto_error=False)

DatabaseSession = Annotated[Session, Depends(get_session)]


def text_field(max_length: int):
    """Text that is trimmed, not empty and free of control characters."""
    return StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=max_length,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    )


class SignupRequest(BaseModel):
    organisation_name: Annotated[str, text_field(200)]
    contact_email: EmailStr
    phone: Annotated[str, text_field(30)] | None = None
    branch_name: Annotated[str, text_field(200)]
    full_name: Annotated[str, text_field(200)]
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)


class SessionResponse(BaseModel):
    token: str
    expires_at: datetime


class CurrentUserResponse(BaseModel):
    full_name: str
    email: str
    role: UserRole
    organisation_name: str


def start_session(db: Session, user: User) -> SessionResponse:
    """Add a login for the user. The caller commits."""
    db.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id, UserSession.expires_at <= func.now()
        )
    )
    token = create_token()
    expires_at = datetime.now(UTC) + SESSION_LENGTH
    db.add(
        UserSession(
            user_id=user.id, token_hash=hash_token(token), expires_at=expires_at
        )
    )
    return SessionResponse(token=token, expires_at=expires_at)


def get_current_user(
    db: DatabaseSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    """Find the active user for this login, or answer 401."""
    user = None
    if credentials is not None:
        user = db.scalar(
            select(User)
            .join(UserSession, UserSession.user_id == User.id)
            .join(Organisation, Organisation.id == User.organisation_id)
            .where(
                UserSession.token_hash == hash_token(credentials.credentials),
                UserSession.expires_at > func.now(),
                User.is_active,
                Organisation.is_active,
            )
        )
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Please log in.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


@router.post("/signup", status_code=status.HTTP_201_CREATED)
def signup(data: SignupRequest, db: DatabaseSession) -> SessionResponse:
    """Create an organisation, its first branch and its admin, then log in."""
    organisation = Organisation(
        name=data.organisation_name, contact_email=data.contact_email, phone=data.phone
    )
    db.add(organisation)
    db.flush()
    user = User(
        organisation_id=organisation.id,
        full_name=data.full_name,
        email=data.email,
        password_hash=hash_password(data.password),
        role=UserRole.ADMIN,
    )
    db.add_all([Branch(organisation_id=organisation.id, name=data.branch_name), user])
    try:
        db.flush()
    except IntegrityError as error:
        if error.orig.diag.constraint_name != "uq_users_email_lower":
            raise
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An account with this email already exists."
        ) from error
    login = start_session(db, user)
    db.commit()
    return login


@router.post("/login")
def login(data: LoginRequest, db: DatabaseSession) -> SessionResponse:
    if not login_limiter.try_attempt(data.email):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed logins. Try again in 15 minutes.",
        )
    user = db.scalar(
        select(User)
        .join(Organisation, Organisation.id == User.organisation_id)
        .where(
            func.lower(User.email) == func.lower(data.email),
            User.is_active,
            Organisation.is_active,
        )
    )
    if not verify_password(data.password, user.password_hash if user else None):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Email or password is incorrect."
        )
    login_limiter.reset(data.email)
    new_session = start_session(db, user)
    db.commit()
    return new_session


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    db: DatabaseSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    if credentials is not None:
        db.execute(
            delete(UserSession).where(
                UserSession.token_hash == hash_token(credentials.credentials)
            )
        )
        db.commit()


@router.get("/me")
def me(user: CurrentUser, db: DatabaseSession) -> CurrentUserResponse:
    organisation = db.get_one(Organisation, user.organisation_id)
    return CurrentUserResponse(
        full_name=user.full_name,
        email=user.email,
        role=user.role,
        organisation_name=organisation.name,
    )
