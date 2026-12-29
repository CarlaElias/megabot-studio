"""Oficina virtual: datos reales, seguridad y elementos visuales ligeros."""
from tests.test_smoke import F  # Configura SQLite de pruebas antes de importar la app.
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.models import Admin, SessionLocal, init_db
from app.security import ph


def test_virtual_office_reporting_is_private_and_read_only():
    init_db()
    with SessionLocal() as db:
        if not db.scalar(select(Admin).where(Admin.username == 'office_viewer')):
            db.add(Admin(username='office_viewer', display_name='Office Viewer',
                         password_hash=ph.hash('LongPasswordForOffice!')))
            db.commit()
    with TestClient(app) as client:
        assert client.get('/api/office/live-report').status_code == 401
        login = client.post('/api/login', json={
            'username': 'office_viewer', 'password': 'LongPasswordForOffice!'
        })
        assert login.status_code == 200, login.text
        summary = client.get('/api/office/live-report')
        assert summary.status_code == 200, summary.text
        data = summary.json()
        assert data['mode'] == 'lectura_de_actividad_registrada'
        assert set(data['bots']) == {'publicaciones', 'estadisticas', 'entregas', 'importadora'}
        assert len(data['bots']['publicaciones']['numbers']) >= 3
        assert data['bots']['importadora']['has_background_task'] is False
        assert data['bots']['estadisticas']['has_background_task'] is False
        assert 'generated_at' in data
        page = client.get('/oficina')
        assert page.status_code == 200
        assert 'office-view-central' in page.text
        assert 'virtual-rooms' in page.text
        assert 'office-virtual.js' in page.text
        assert client.get('/static/office-virtual.js').status_code == 200
        assert client.get('/static/office-virtual.css').status_code == 200
