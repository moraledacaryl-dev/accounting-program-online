import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session
from sqlalchemy import select
from app.db.database import get_db
from app.models.entities import User
from app.schemas.common import (
    UserCreate,
    UserUpdate,
    LoginPayload,
    ChangePasswordPayload,
    TokenOut,
    IntegrationTokenPayload,
)
from app.services.auth_service import (
    authenticate_user,
    create_access_token,
    decode_access_token,
    ensure_admin_user,
    ensure_integration_user,
    hash_password,
    verify_password,
    is_integration_username,
)
from app.api.deps import get_password_session_user, require_permissions
from app.core.settings import settings
from app.services.auth_security_service import (
    LOGIN_MAX_FAILURES,
    clear_login_failures,
    login_failure_key,
    recent_login_failure_count,
    record_login_failure,
    revoke_access_token,
)
from app.services.permission_service import assign_user_roles, get_user_effective_permissions, get_user_roles

router = APIRouter()


def _login_failure_key(request: Request, username: str) -> str:
    client_host = request.client.host if request.client else 'unknown'
    return login_failure_key(client_host, username)


def _assert_login_allowed(db: Session, key_hash: str):
    if recent_login_failure_count(db, key_hash) >= LOGIN_MAX_FAILURES:
        raise HTTPException(status_code=429, detail='Too many failed login attempts. Please wait a few minutes and try again.')


def _request_access_token(request: Request) -> str | None:
    authorization = (request.headers.get('authorization') or '').strip()
    if authorization.lower().startswith('bearer '):
        token = authorization[7:].strip()
        if token:
            return token
    return request.cookies.get(settings.auth_cookie_name)


def _set_session_cookie(response: Response, token: str):
    max_age = int(settings.access_token_expire_minutes) * 60
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        max_age=max_age,
        expires=max_age,
        path='/',
        domain=settings.auth_cookie_domain_value,
        secure=settings.auth_cookie_secure_effective,
        httponly=True,
        samesite=settings.auth_cookie_samesite_value,
    )


def _set_csrf_cookie(response: Response) -> str:
    token = secrets.token_urlsafe(32)
    max_age = int(settings.access_token_expire_minutes) * 60
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=token,
        max_age=max_age,
        expires=max_age,
        path='/',
        domain=settings.auth_cookie_domain_value,
        secure=settings.auth_cookie_secure_effective,
        httponly=False,
        samesite=settings.auth_cookie_samesite_value,
    )
    return token


def _clear_session_cookie(response: Response):
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path='/',
        domain=settings.auth_cookie_domain_value,
        secure=settings.auth_cookie_secure_effective,
        httponly=True,
        samesite=settings.auth_cookie_samesite_value,
    )
    response.delete_cookie(
        key=settings.csrf_cookie_name,
        path='/',
        domain=settings.auth_cookie_domain_value,
        secure=settings.auth_cookie_secure_effective,
        httponly=False,
        samesite=settings.auth_cookie_samesite_value,
    )


@router.post('/bootstrap')
def bootstrap(db: Session = Depends(get_db)):
    if not settings.bootstrap_enabled:
        raise HTTPException(status_code=403, detail='Default admin bootstrap is disabled in this environment')
    admin_result = ensure_admin_user(db)
    if settings.integration_enabled:
        ensure_integration_user(db)
    response = {
        'ok': True,
        'admin_username': 'admin',
        'admin_created': bool(admin_result.get('created')),
        'integration_user': settings.integration_username,
        'integration_user_ready': bool(settings.integration_enabled),
        'message': 'Admin bootstrap is ready. Store the temporary password now if one was generated.',
    }
    if admin_result.get('temporary_password'):
        response['temporary_password'] = admin_result['temporary_password']
        response['temporary_password_shown_once'] = True
    return response


@router.post('/login')
def login(payload: LoginPayload, request: Request, response: Response, db: Session = Depends(get_db)):
    failure_key = _login_failure_key(request, payload.username)
    _assert_login_allowed(db, failure_key)
    user = authenticate_user(db, payload.username, payload.password)
    if not user:
        record_login_failure(db, failure_key)
        raise HTTPException(status_code=401, detail='Incorrect username or password')
    clear_login_failures(db, failure_key)
    perms = get_user_effective_permissions(db, user.id)
    token = create_access_token(user.username, user.session_version)
    _set_session_cookie(response, token)
    csrf_token = _set_csrf_cookie(response)
    return {
        'access_token': token,
        'token_type': 'bearer',
        'csrf_token': csrf_token,
        'user': {
            'id': user.id,
            'username': user.username,
            'full_name': user.full_name,
            'role': user.role,
            'roles': perms.get('roles', {}).get('roles', []),
            'permissions': [] if user.must_change_password else perms.get('permissions', []),
            'must_change_password': user.must_change_password,
        },
    }


@router.post('/logout')
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_password_session_user),
):
    token = _request_access_token(request)
    if token:
        payload = decode_access_token(token)
        expires_at = None
        raw_exp = payload.get('exp')
        if raw_exp is not None:
            expires_at = datetime.fromtimestamp(float(raw_exp), tz=timezone.utc)
        revoke_access_token(db, token, subject=user.username, expires_at=expires_at)
    _clear_session_cookie(response)
    return {'ok': True}


@router.get('/csrf')
def csrf(response: Response, user: User = Depends(get_password_session_user)):
    return {'csrf_token': _set_csrf_cookie(response)}


@router.get('/me')
def me(user: User = Depends(get_password_session_user), db: Session = Depends(get_db)):
    perms = get_user_effective_permissions(db, user.id)
    return {
        'id': user.id,
        'username': user.username,
        'full_name': user.full_name,
        'role': user.role,
        'is_active': user.is_active,
        'roles': perms.get('roles', {}).get('roles', []),
        'permissions': [] if user.must_change_password else perms.get('permissions', []),
        'must_change_password': user.must_change_password,
    }


def _validate_password(password: str):
    if len(password) < 12 or len(password.encode('utf-8')) > 72 or not password.strip():
        raise HTTPException(status_code=422, detail='Use at least 12 characters (up to 72 UTF-8 bytes).')


@router.post('/change-password')
def change_password(payload: ChangePasswordPayload, request: Request, response: Response,
                    db: Session = Depends(get_db), user: User = Depends(get_password_session_user)):
    if is_integration_username(user.username):
        raise HTTPException(status_code=403, detail='Service accounts cannot change passwords here.')
    _validate_password(payload.new_password)
    expected_version = user.session_version
    user = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    if not user or not user.is_active or user.session_version != expected_version:
        raise HTTPException(status_code=401, detail='Sign in again to continue.')
    failure_key = _login_failure_key(request, user.username)
    _assert_login_allowed(db, failure_key)
    if not verify_password(payload.current_password, user.hashed_password):
        record_login_failure(db, failure_key)
        raise HTTPException(status_code=400, detail='Current password is incorrect.')
    if verify_password(payload.new_password, user.hashed_password):
        raise HTTPException(status_code=422, detail='Choose a password different from your temporary password.')
    user.hashed_password = hash_password(payload.new_password)
    user.must_change_password = False
    user.session_version += 1
    db.commit()
    clear_login_failures(db, failure_key)
    token = create_access_token(user.username, user.session_version)
    _set_session_cookie(response, token)
    return {'ok': True, 'access_token': token, 'token_type': 'bearer', 'csrf_token': _set_csrf_cookie(response)}


@router.post('/integration/token', response_model=TokenOut)
def integration_token(payload: IntegrationTokenPayload, db: Session = Depends(get_db)):
    if not settings.integration_enabled:
        raise HTTPException(status_code=403, detail='Integration tokens are disabled in this environment')
    if settings.is_production and settings.integration_secret_is_placeholder:
        raise HTTPException(status_code=503, detail='Integration secret is not configured for production')
    if payload.secret != settings.integration_secret:
        raise HTTPException(status_code=401, detail='Invalid integration secret')
    integration_user = ensure_integration_user(db)
    return {'access_token': create_access_token(settings.integration_username, integration_user.session_version)}


@router.get('/users')
def list_users(db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    rows = db.query(User).order_by(User.username.asc()).all()
    out = []
    for row in rows:
        roles = get_user_roles(db, row.id)
        out.append({
            'id': row.id,
            'username': row.username,
            'full_name': row.full_name,
            'role': row.role,
            'is_active': bool(row.is_active),
            'must_change_password': row.must_change_password,
            'role_ids': roles.get('role_ids', []),
            'roles': roles.get('roles', []),
        })
    return out


@router.post('/users')
def create_user(payload: UserCreate, db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(status_code=400, detail='Username already exists')
    if is_integration_username(payload.username):
        raise HTTPException(status_code=403, detail='This username is reserved for system integrations.')
    _validate_password(payload.password)
    obj = User(username=payload.username, full_name=payload.full_name, hashed_password=hash_password(payload.password), role=payload.role, is_active=payload.is_active, must_change_password=True)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    if payload.role_ids:
        assign_user_roles(db, obj.id, payload.role_ids)
    roles = get_user_roles(db, obj.id)
    return {
        'id': obj.id,
        'username': obj.username,
        'full_name': obj.full_name,
        'role': obj.role,
        'is_active': bool(obj.is_active),
        'must_change_password': obj.must_change_password,
        'role_ids': roles.get('role_ids', []),
        'roles': roles.get('roles', []),
    }


@router.put('/users/{user_id}')
def update_user(user_id: int, payload: UserUpdate, db: Session = Depends(get_db), user: User = Depends(require_permissions('users.manage'))):
    obj = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if not obj:
        raise HTTPException(status_code=404, detail='User not found')
    data = payload.model_dump(exclude_unset=True)
    password = data.pop('password', None)
    if password is not None:
        if is_integration_username(obj.username):
            raise HTTPException(status_code=403, detail='Service passwords are managed through integration settings.')
        _validate_password(password)
        obj.hashed_password = hash_password(password)
        obj.must_change_password = True
        obj.session_version += 1
    for k, v in data.items():
        if k == 'role_ids':
            continue
        setattr(obj, k, v)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    if payload.role_ids is not None:
        assign_user_roles(db, obj.id, payload.role_ids)
    roles = get_user_roles(db, obj.id)
    return {
        'id': obj.id,
        'username': obj.username,
        'full_name': obj.full_name,
        'role': obj.role,
        'is_active': bool(obj.is_active),
        'must_change_password': obj.must_change_password,
        'role_ids': roles.get('role_ids', []),
        'roles': roles.get('roles', []),
    }
