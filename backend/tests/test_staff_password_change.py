"""Synthetic end-to-end HTTP tests of the first-login gate."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.db.database import Base, get_db
from app.models.entities import User
from app.services.auth_service import hash_password
from app.core.settings import settings

TEMP = 'Temporary-local-4792'
FIRST = 'Private-first-local-915'
RESET = 'Temporary-reset-7425'
SECOND = 'Private-second-local-693'

@pytest.fixture
def clients():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(User(username='local-owner',full_name='Synthetic Owner',role='owner',hashed_password=hash_password('Owner-password-8391'),is_active=True))
        db.commit()
    def db_dep():
        with Session() as db:
            yield db
    app.dependency_overrides[get_db] = db_dep
    try:
        yield [TestClient(app, base_url='https://testserver') for _ in range(4)]
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()

def sign_in(client, username, password):
    return client.post('/api/auth/login', json={'username':username,'password':password})

def csrf(client):
    return {settings.csrf_header_name:client.cookies[settings.csrf_cookie_name]}

def test_new_staff_then_reset(clients):
    owner, staff, other, bare = clients
    assert sign_in(owner, 'local-owner', 'Owner-password-8391').status_code == 200
    assert owner.get('/api/auth/me').json()['must_change_password'] is False
    new = owner.post('/api/auth/users', headers=csrf(owner), json={'username':'local-staff','full_name':'Synthetic Staff','password':TEMP,'role':'staff'})
    assert new.status_code == 200, new.text
    uid = new.json()['id']
    assert new.json()['must_change_password'] is True
    response = sign_in(staff,'local-staff',TEMP)
    assert response.status_code == 200 and response.json()['user']['must_change_password']
    token = response.json()['access_token']
    assert staff.get('/api/auth/me').json()['permissions'] == []
    assert staff.get('/api/dashboard/summary').status_code == 428
    assert bare.get('/api/dashboard/summary',headers={'Authorization':f'Bearer {token}'}).status_code == 428
    assert bare.get('/api/auth/users',headers={'Authorization':f'Bearer {token}'}).status_code == 428
    assert staff.post('/api/auth/change-password',json={'current_password':TEMP,'new_password':FIRST}).status_code == 403
    assert staff.post('/api/auth/change-password',headers=csrf(staff),json={'current_password':TEMP,'new_password':TEMP}).status_code == 422
    assert staff.post('/api/auth/change-password',headers=csrf(staff),json={'current_password':'wrong','new_password':FIRST}).status_code == 400
    assert staff.post('/api/auth/change-password',headers=csrf(staff),json={'current_password':TEMP,'new_password':FIRST}).status_code == 200
    assert staff.get('/api/auth/me').json()['must_change_password'] is False
    assert bare.get('/api/auth/me',headers={'Authorization':f'Bearer {token}'}).status_code == 401
    assert sign_in(other,'local-staff',TEMP).status_code == 401
    old = sign_in(other,'local-staff',FIRST)
    assert old.status_code == 200
    old_token = old.json()['access_token']
    updated = owner.put(f'/api/auth/users/{uid}', headers=csrf(owner), json={'password':RESET})
    assert updated.status_code == 200 and updated.json()['must_change_password'] is True
    assert other.get('/api/auth/me').status_code == 401
    assert bare.get('/api/auth/me',headers={'Authorization':f'Bearer {old_token}'}).status_code == 401
    assert sign_in(staff,'local-staff',FIRST).status_code == 401
    assert sign_in(other,'local-staff',RESET).json()['user']['must_change_password'] is True
    assert other.get('/api/dashboard/summary').status_code == 428
    assert other.post('/api/auth/change-password',headers=csrf(other),json={'current_password':RESET,'new_password':SECOND}).status_code == 200
    assert other.get('/api/auth/me').json()['must_change_password'] is False
    assert owner.get('/api/auth/me').status_code == 200


def test_migration_does_not_force_existing_users():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text

    # Alembic's versions directory is not an installed module; use the
    # migration script loader against the same revision used in deployment.
    from app.core.migrations import get_alembic_config
    from alembic.script import ScriptDirectory
    revision = ScriptDirectory.from_config(get_alembic_config()).get_revision('0018_staff_password_change').module
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL)'))
        conn.execute(text("INSERT INTO users (id, username) VALUES (1, 'legacy-owner'), (2, 'legacy-staff')"))
        with Operations.context(MigrationContext.configure(conn)):
            revision.upgrade()
        assert conn.execute(text('SELECT username, must_change_password, session_version FROM users ORDER BY id')).all() == [('legacy-owner', 0, 0), ('legacy-staff', 0, 0)]
    engine.dispose()
