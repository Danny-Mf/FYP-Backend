from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_session
from app.fields import NewPassword, text_field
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


class SignupRequest(BaseModel):
    organisation_name: Annotated[str, text_field(200)]
    contact_email: EmailStr
    phone: Annotated[str, text_field(30)] | None = None
    branch_name: Annotated[str, text_field(200)]
    full_name: Annotated[str, text_field(200)]
    email: EmailStr
    password: NewPassword


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: NewPassword


class SessionResponse(BaseModel):
    token: str
    expires_at: datetime
    must_change_password: bool


class CurrentUserResponse(BaseModel):
    id: int
    full_name: str
    email: str
    role: UserRole
    organisation_name: str
    must_change_password: bool


def count_attempt(email: str) -> None:
    """Limit password guessing. Call before checking a password."""
    if not login_limiter.try_attempt(email):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed attempts. Try again in 15 minutes.",
        )


def flush_user(db: Session) -> None:
    """Send a new or edited user to the database. Answer 409 if the email is used."""
    try:
        db.flush()
    except IntegrityError as error:
        if error.orig.diag.constraint_name != "uq_users_email_lower":
            raise
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An account with this email already exists."
        ) from error


def start_session(db: Session, user: User) -> SessionResponse:
    """Add a login for a saved user. The caller commits."""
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
    return SessionResponse(
        token=token,
        expires_at=expires_at,
        must_change_password=user.must_change_password,
    )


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


# Anyone logged in, including people who still have a temporary password.
CurrentUser = Annotated[User, Depends(get_current_user)]


def get_ready_user(user: CurrentUser) -> User:
    if user.must_change_password:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Change your temporary password first."
        )
    return user


# The one to use for most endpoints.
ReadyUser = Annotated[User, Depends(get_ready_user)]


def get_admin(user: ReadyUser) -> User:
    if user.role is not UserRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can do this.")
    return user


Admin = Annotated[User, Depends(get_admin)]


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
    flush_user(db)
    login = start_session(db, user)
    db.commit()
    return login


@router.post("/login")
def login(data: LoginRequest, db: DatabaseSession) -> SessionResponse:
    count_attempt(data.email)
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
        id=user.id,
        full_name=user.full_name,
        email=user.email,
        role=user.role,
        organisation_name=organisation.name,
        must_change_password=user.must_change_password,
    )


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    data: ChangePasswordRequest,
    user: CurrentUser,
    db: DatabaseSession,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
) -> None:
    """Change your own password and log out your other devices."""
    count_attempt(user.email)
    if not verify_password(data.current_password, user.password_hash):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Your current password is incorrect."
        )
    login_limiter.reset(user.email)
    if data.new_password == data.current_password:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Choose a password you are not using now."
        )
    user.password_hash = hash_password(data.new_password)
    user.must_change_password = False
    db.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.token_hash != hash_token(credentials.credentials),
        )
    )
    db.commit()
