from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import require_any_permissions, require_permissions
from app.db.database import get_db
from app.schemas.system_settings import CodePreviewOut, SystemSettingsPayload, UserDashboardOverridePayload
from app.services.code_service import generate_code
from app.services.permission_service import get_user_permission_keys
from app.services.system_settings_service import (
    GUEST_CHARGE_KEYS,
    load_system_settings,
    resolve_dashboard_role_for_user,
    validate_guest_charge_price,
    save_system_settings,
    set_user_dashboard_override,
    settings_meta,
)

router = APIRouter()


def _can_edit_guest_charge_prices(db: Session, user) -> bool:
    return getattr(user, 'role', '') in {'owner', 'admin'} or resolve_dashboard_role_for_user(db, user) == 'owner'


def _settings_meta_for_user(db: Session, user) -> dict:
    return {**settings_meta(), 'can_edit_guest_charge_prices': _can_edit_guest_charge_prices(db, user)}


@router.get('/')
def get_system_settings(
    db: Session = Depends(get_db),
    user=Depends(require_permissions('system_settings.manage')),
):
    return {
        'settings': load_system_settings(db),
        'meta': _settings_meta_for_user(db, user),
    }


@router.put('/')
def update_system_settings(
    payload: SystemSettingsPayload,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('system_settings.manage')),
):
    data = payload.model_dump(exclude_unset=True)
    if not data:
        return {
            'settings': load_system_settings(db),
            'meta': _settings_meta_for_user(db, user),
        }
    hospitality = data.get('hospitality') or {}
    if any(key in hospitality for key in GUEST_CHARGE_KEYS):
        if not _can_edit_guest_charge_prices(db, user):
            existing = load_system_settings(db)['hospitality']
            # Existing forms submit all sections. Identical prices are not an update.
            try:
                unchanged = all(key not in hospitality or validate_guest_charge_price(hospitality[key]) == validate_guest_charge_price(existing[key]) for key in GUEST_CHARGE_KEYS)
            except ValueError:
                unchanged = False
            if not unchanged:
                raise HTTPException(status_code=403, detail='Only the owner can change guest charge prices.')
            data['hospitality'] = {key: value for key, value in hospitality.items() if key not in GUEST_CHARGE_KEYS}
    try:
        settings = save_system_settings(db, data, updated_by=getattr(user, 'username', None))
        return {
            'settings': settings,
            'meta': _settings_meta_for_user(db, user),
        }
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.get('/next-code', response_model=CodePreviewOut)
def get_next_code(
    entity: str,
    draft: str | None = None,
    db: Session = Depends(get_db),
    user=Depends(
        require_any_permissions(
            'room_setup.manage',
            'suppliers.manage',
            'purchase_requests.create',
            'purchase_orders.create',
            'receiving.post',
            'chart_of_accounts.manage',
            'cashflow.view',
            'assets.manage',
            'system_settings.manage',
        )
    ),
):
    try:
        code = generate_code(db, entity, requested_code=draft)
        return {'entity': entity, 'code': code}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/dashboard/user-override')
def save_dashboard_user_override(
    payload: UserDashboardOverridePayload,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('dashboard.view')),
):
    effective_keys = get_user_permission_keys(db, user)
    can_manage = 'system_settings.manage' in effective_keys or getattr(user, 'role', '') in {'owner', 'admin'}
    if int(payload.user_id) != int(user.id) and not can_manage:
        raise HTTPException(status_code=403, detail='Not allowed to edit dashboard override for other users.')

    settings = set_user_dashboard_override(
        db,
        user_id=int(payload.user_id),
        widgets=payload.widgets,
        updated_by=getattr(user, 'username', None),
    )
    return {
        'settings': settings,
        'meta': _settings_meta_for_user(db, user),
    }
