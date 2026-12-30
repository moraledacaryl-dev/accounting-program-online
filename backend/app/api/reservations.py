from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import require_any_permissions, require_permissions
from app.core.settings import settings
from app.db.database import get_db
from app.schemas.beds24 import Beds24FolioLineReclassifyPayload
from app.schemas.common import BookingCreate, BookingUpdate, RoomBreakfastCreate
from app.services.beds24_sync_service import reclassify_historical_folio_lines
from app.services.pos_booking_provider_identity import add_pos_provider_identities
from app.services.hospitality_service import (
    create_booking_with_accounting,
    create_room_breakfast_log,
    get_booking,
    list_booking_calendar,
    list_bookings,
    list_room_breakfast_logs,
    update_booking_with_accounting,
)

router = APIRouter()


@router.get('/bookings')
def bookings(db: Session = Depends(get_db), user=Depends(require_permissions('bookings.view'))):
    return list_bookings(db)


@router.get('/bookings/calendar')
def booking_calendar(
    start_date: str,
    end_date: str,
    room_id: int | None = None,
    status: str | None = None,
    channel_id: int | None = None,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('bookings.view')),
):
    try:
        rows = list_booking_calendar(
            db,
            start_date=start_date,
            end_date=end_date,
            room_id=room_id,
            status=status,
            channel_id=channel_id,
        )
        # The existing authorized integration account may consume the narrow
        # native mirror identity; human booking-view callers remain unchanged.
        if settings.integration_username and getattr(user, 'username', None) == settings.integration_username:
            return add_pos_provider_identities(db, rows)
        return rows
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get('/bookings/{booking_id}')
def booking_detail(booking_id: int, db: Session = Depends(get_db), user=Depends(require_permissions('bookings.view'))):
    try:
        return get_booking(db, booking_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post('/bookings/{booking_id}/folio-lines/reclassify')
def reclassify_booking_folio_lines(
    booking_id: int,
    payload: Beds24FolioLineReclassifyPayload,
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('bookings.edit', 'folios.manage')),
):
    try:
        return reclassify_historical_folio_lines(
            db,
            dry_run=payload.dry_run,
            include_manual_source=True,
            include_payment_lines=payload.include_payment_lines,
            booking_id=booking_id,
            limit=payload.limit,
            triggered_by=getattr(user, 'username', None),
        )
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/bookings')
def add_booking(
    payload: BookingCreate,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('bookings.create')),
):
    try:
        return create_booking_with_accounting(db, payload, username=getattr(user, 'username', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.put('/bookings/{booking_id}')
def edit_booking(
    booking_id: int,
    payload: BookingUpdate,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('bookings.edit')),
):
    try:
        return update_booking_with_accounting(db, booking_id, payload, username=getattr(user, 'username', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))


@router.get('/breakfast-logs')
def breakfast_logs(db: Session = Depends(get_db), user=Depends(require_permissions('bookings.view'))):
    return list_room_breakfast_logs(db)


@router.post('/breakfast-logs')
def add_breakfast_log(
    payload: RoomBreakfastCreate,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('staff_meals.manage')),
):
    try:
        # A booking with a confirmed dated entitlement uses POS exclusively.
        # Lock the same booking row as confirmation/reservation to prevent races.
        if payload.booking_id:
            from app.models.entities import Booking, BreakfastAllowance
            from app.core.business_clock import business_today
            booking = db.query(Booking).filter_by(id=payload.booking_id).with_for_update().first()
            from datetime import date
            raw_date=payload.meal_date or (booking.check_in if booking else None) or business_today()
            try:meal_date=date.fromisoformat(str(raw_date).strip()[:10]).isoformat()
            except ValueError:raise ValueError('A verified breakfast meal date is required.')
            if db.query(BreakfastAllowance).filter_by(booking_id=payload.booking_id,service_date=meal_date).first():
                raise ValueError('This breakfast uses confirmed POS guest slots. Do not post another legacy breakfast log.')
        return create_room_breakfast_log(db, payload, username=getattr(user, 'username', None))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
