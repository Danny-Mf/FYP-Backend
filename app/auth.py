"""Logging in and out, sessions and passwords (section 3.1)."""

import secrets
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit, clock, messaging
from app.database import get_session
from app.fields import NewPassword, Phone, Username, normalise_phone, text_field
from app.models import (
    Branch,
    Channel,
    Organisation,
    PasswordResetCode,
    Shift,
    User,
    UserRole,
    UserSession,
)
from app.security import (
    LoginLimiter,
    create_token,
    hash_password,
    hash_token,
    verify_password,
)

SESSION_LENGTH = timedelta(hours=24)  # the most a login can last
IDLE_LIMIT = timedelta(minutes=30)  # NFR-06
IDLE_LIMIT_ON_SHIFT = timedelta(hours=8)  # NFR-06, POS with an open shift
MAX_FAILED_LOGINS = 3  # FR-05
LOCK_TIME = timedelta(minutes=15)
CODE_LIFETIME = timedelta(minutes=15)
LOCKED_MESSAGE = (
    "This account is locked for 15 minutes after 3 wrong passwords. Try again later."
)

router = APIRouter(prefix="/auth", tags=["auth"])
# Also stops guessing for names that belong to no account.
login_limiter = LoginLimiter(max_attempts=MAX_FAILED_LOGINS, period_seconds=15 * 60)
bearer = HTTPBearer(auto_error=False)

DatabaseSession = Annotated[Session, Depends(get_session)]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


class SignupRequest(BaseModel):
    organisation_name: Annotated[str, text_field(200)]
    contact_email: EmailStr
    phone: Annotated[str, text_field(30)] | None = None
    mall: Annotated[str, text_field(200)] | None = None
    floor_unit: Annotated[str, text_field(50)] | None = None
    tin: Annotated[str, text_field(20)] | None = None
    branch_name: Annotated[str, text_field(200)]
    full_name: Annotated[str, text_field(200)]
    email: EmailStr
    username: Username | None = None
    user_phone: Phone | None = None
    password: NewPassword


class LoginRequest(BaseModel):
    login: str = Field(min_length=1, max_length=254)  # email, username or phone
    password: str = Field(max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: NewPassword


class ForgotPasswordRequest(BaseModel):
    login: str = Field(min_length=1, max_length=254)


class ResetPasswordRequest(BaseModel):
    login: str = Field(min_length=1, max_length=254)
    code: str = Field(pattern=r"^\d{6}$")
    new_password: NewPassword


class AccountRequest(BaseModel):
    language: str = Field(pattern="^(en|rw)$")


class SessionResponse(BaseModel):
    token: str
    expires_at: datetime
    must_change_password: bool
    role: UserRole


class CurrentUserResponse(BaseModel):
    id: int
    full_name: str
    email: str
    username: str | None
    phone: str | None
    role: UserRole
    language: str
    organisation_id: int | None
    organisation_name: str | None
    branch_id: int | None
    branch_name: str | None
    must_change_password: bool
    has_open_shift: bool


# ---------------------------------------------------------------- helpers


def find_by_login(db: Session, login: str, lock: bool = False) -> User | None:
    """Find an active account by email, username or phone (FR-01)."""
    login = login.strip()
    if "@" in login:
        condition = func.lower(User.email) == login.lower()
    else:
        try:
            phone = normalise_phone(login)
        except ValueError:
            phone = None
        by_name = func.lower(User.username) == login.lower()
        condition = or_(by_name, User.phone == phone) if phone else by_name
    query = (
        select(User)
        .outerjoin(Organisation, Organisation.id == User.organisation_id)
        .where(
            condition,
            User.is_active,
            or_(User.organisation_id.is_(None), Organisation.is_active),
        )
    )
    if lock:
        query = query.with_for_update(of=User.__table__)
    return db.scalar(query)


def flush_user(db: Session) -> None:
    """Save a new or edited user. Answer 409 if the email, username or phone is used."""
    messages = {
        "uq_users_email_lower": "An account with this email already exists.",
        "uq_users_username_lower": "This username is already taken.",
        "ix_users_phone": "An account with this phone number already exists.",
    }
    try:
        db.flush()
    except IntegrityError as error:
        name = error.orig.diag.constraint_name
        if name not in messages:
            raise
        raise HTTPException(status.HTTP_409_CONFLICT, messages[name]) from error


def check_password_with_lock(db: Session, user: User | None, login: str, password: str):
    """Check a password, locking the account after 3 wrong tries (FR-05).

    Commits the failure count, so it survives the error answer.
    """
    if user is None:
        verify_password(password, None)  # same timing as a real check
        if not login_limiter.try_attempt(login.lower()):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, LOCKED_MESSAGE)
        return False
    if user.locked_until is not None and user.locked_until > clock.now():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, LOCKED_MESSAGE)
    if verify_password(password, user.password_hash):
        user.failed_logins = 0
        user.locked_until = None
        return True
    user.failed_logins += 1
    if user.failed_logins >= MAX_FAILED_LOGINS:
        user.failed_logins = 0
        user.locked_until = clock.now() + LOCK_TIME
        audit.record(db, user, "account_locked", "user", user.id)
    db.commit()
    return False


def start_session(db: Session, user: User) -> SessionResponse:
    """Add a login for a saved user. The caller commits."""
    db.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id, UserSession.expires_at <= clock.now()
        )
    )
    token = create_token()
    expires_at = clock.now() + SESSION_LENGTH
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=expires_at,
            last_seen_at=clock.now(),
        )
    )
    user.last_login_at = clock.now()
    return SessionResponse(
        token=token,
        expires_at=expires_at,
        must_change_password=user.must_change_password,
        role=user.role,
    )


def has_open_shift(db: Session, user: User) -> bool:
    return (
        db.scalar(
            select(Shift.id).where(Shift.cashier_id == user.id, Shift.closed_at.is_(None))
        )
        is not None
    )


def get_current_user(db: DatabaseSession, credentials: Credentials) -> User:
    """Find the active user for this login, or answer 401.

    A login ends after 30 minutes without activity, or 8 hours while the person
    has an open till shift (NFR-06).
    """
    found = None
    if credentials is not None:
        found = db.execute(
            select(User, UserSession)
            .join(UserSession, UserSession.user_id == User.id)
            .outerjoin(Organisation, Organisation.id == User.organisation_id)
            .where(
                UserSession.token_hash == hash_token(credentials.credentials),
                UserSession.expires_at > clock.now(),
                User.is_active,
                or_(User.organisation_id.is_(None), Organisation.is_active),
            )
        ).first()
    if found is not None:
        user, session = found
        idle = clock.now() - session.last_seen_at
        if idle > IDLE_LIMIT and not (
            idle <= IDLE_LIMIT_ON_SHIFT and has_open_shift(db, user)
        ):
            db.delete(session)
            db.commit()
            found = None
        elif idle > timedelta(minutes=1):
            db.execute(
                update(UserSession)
                .where(UserSession.id == session.id)
                .values(last_seen_at=clock.now())
            )
            db.commit()
    if found is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Please log in.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return found[0]


# Anyone logged in, including people who still have a temporary password.
CurrentUser = Annotated[User, Depends(get_current_user)]


def get_ready_user(user: CurrentUser) -> User:
    if user.must_change_password:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Change your temporary password first."
        )
    return user


ReadyUser = Annotated[User, Depends(get_ready_user)]


def get_system_admin(user: ReadyUser) -> User:
    if user.role is not UserRole.SYSTEM_ADMIN:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the system administrator can do this."
        )
    return user


SystemAdmin = Annotated[User, Depends(get_system_admin)]


def create_shop(db: Session, data: SignupRequest, owner_password: str) -> User:
    """Create a shop with its first branch, starter layout and categories, and owner."""
    from app.setup_defaults import add_default_categories, add_default_zones

    organisation = Organisation(
        name=data.organisation_name,
        contact_email=data.contact_email,
        phone=data.phone,
        mall=data.mall,
        floor_unit=data.floor_unit,
        tin=data.tin,
    )
    db.add(organisation)
    db.flush()
    branch = Branch(organisation_id=organisation.id, name=data.branch_name)
    user = User(
        organisation_id=organisation.id,
        full_name=data.full_name,
        email=data.email,
        username=data.username,
        phone=data.user_phone,
        password_hash=hash_password(owner_password),
        role=UserRole.ADMIN,
    )
    db.add_all([branch, user])
    flush_user(db)
    add_default_zones(db, branch)
    add_default_categories(db, organisation.id)
    return user


# ---------------------------------------------------------------- endpoints


@router.post("/signup", status_code=status.HTTP_201_CREATED)
def signup(data: SignupRequest, db: DatabaseSession) -> SessionResponse:
    """Register a shop and its owner, then log in."""
    user = create_shop(db, data, data.password)
    audit.record(db, user, "shop_registered", "organisation", user.organisation_id)
    login = start_session(db, user)
    db.commit()
    return login


@router.post("/login")
def login(data: LoginRequest, db: DatabaseSession) -> SessionResponse:
    user = find_by_login(db, data.login, lock=True)
    if not check_password_with_lock(db, user, data.login, data.password):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "The login or password is incorrect."
        )
    login_limiter.reset(data.login.lower())
    new_session = start_session(db, user)
    audit.record(db, user, "login", "user", user.id)
    db.commit()
    return new_session


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(db: DatabaseSession, credentials: Credentials) -> None:
    if credentials is not None:
        db.execute(
            delete(UserSession).where(
                UserSession.token_hash == hash_token(credentials.credentials)
            )
        )
        db.commit()


@router.get("/me")
def me(user: CurrentUser, db: DatabaseSession) -> CurrentUserResponse:
    organisation = db.get(Organisation, user.organisation_id) if user.organisation_id else None
    branch = db.get(Branch, user.branch_id) if user.branch_id else None
    return CurrentUserResponse(
        id=user.id,
        full_name=user.full_name,
        email=user.email,
        username=user.username,
        phone=user.phone,
        role=user.role,
        language=user.language,
        organisation_id=user.organisation_id,
        organisation_name=organisation.name if organisation else None,
        branch_id=user.branch_id,
        branch_name=branch.name if branch else None,
        must_change_password=user.must_change_password,
        has_open_shift=has_open_shift(db, user),
    )


@router.put("/me", status_code=status.HTTP_204_NO_CONTENT)
def update_account(data: AccountRequest, user: CurrentUser, db: DatabaseSession):
    """Change your preferred language (FR-07)."""
    user.language = data.language
    db.commit()


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    data: ChangePasswordRequest,
    user: CurrentUser,
    db: DatabaseSession,
    credentials: Credentials,
) -> None:
    """Change your own password and log out your other devices."""
    user = db.scalar(
        select(User).where(User.id == user.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if not check_password_with_lock(db, user, user.email, data.current_password):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Your current password is incorrect."
        )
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
    audit.record(db, user, "password_changed", "user", user.id)
    db.commit()


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED)
def forgot_password(data: ForgotPasswordRequest, db: DatabaseSession) -> dict:
    """Send a one-time code by email and SMS (FR-06).

    The answer is the same whether or not the account exists.
    """
    user = find_by_login(db, data.login)
    if user is not None:
        recent = db.scalar(
            select(func.count()).where(
                PasswordResetCode.user_id == user.id,
                PasswordResetCode.created_at > clock.now() - timedelta(hours=1),
            )
        )
        if recent < 3:
            code = f"{secrets.randbelow(1_000_000):06d}"
            db.add(
                PasswordResetCode(
                    user_id=user.id,
                    code_hash=hash_token(code),
                    expires_at=clock.now() + CODE_LIFETIME,
                )
            )
            text = (
                f"Your password reset code is {code}. It works for 15 minutes."
                " If you did not ask for it, ignore this message."
            )
            messaging.queue(
                db, Channel.EMAIL, user.email, "Password reset code", text,
                user.organisation_id,
            )
            if user.phone:
                messaging.queue(
                    db, Channel.SMS, user.phone, "Password reset code", text,
                    user.organisation_id,
                )
            db.commit()
    return {"message": "If the account exists, a code has been sent."}


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT)
def reset_password(data: ResetPasswordRequest, db: DatabaseSession) -> None:
    wrong = HTTPException(
        status.HTTP_409_CONFLICT, "The code is wrong or has expired. Ask for a new one."
    )
    user = find_by_login(db, data.login, lock=True)
    if user is None:
        raise wrong
    code = db.scalar(
        select(PasswordResetCode)
        .where(
            PasswordResetCode.user_id == user.id,
            PasswordResetCode.used_at.is_(None),
            PasswordResetCode.expires_at > clock.now(),
        )
        .order_by(PasswordResetCode.id.desc())
        .limit(1)
        .with_for_update()
    )
    if code is None or code.attempts >= 5:
        raise wrong
    if not secrets.compare_digest(code.code_hash, hash_token(data.code)):
        code.attempts += 1
        db.commit()
        raise wrong
    code.used_at = clock.now()
    user.password_hash = hash_password(data.new_password)
    user.must_change_password = False
    user.failed_logins = 0
    user.locked_until = None
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    login_limiter.reset(data.login.lower())
    audit.record(db, user, "password_reset", "user", user.id)
    db.commit()
