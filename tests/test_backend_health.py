from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app


def test_heartbeat_is_uncached_and_independent_of_other_services():
    with patch('routes.health.shutil.disk_usage', side_effect=RuntimeError('diagnostic unavailable')):
        response = app.test_client().get('/api/health/live')
    assert response.status_code == 200
    assert response.get_json() == {'status': 'ok', 'service': 'jobscout'}
    assert 'no-store' in response.headers['Cache-Control']


def test_global_backend_warning_is_accessible_and_loaded_before_search():
    response = app.test_client().get('/')
    soup = BeautifulSoup(response.data, 'html.parser')
    warning = soup.select_one('#backend-connection-warning')
    assert warning is not None and warning['role'] == 'alert' and warning.has_attr('hidden')
    assert warning.select_one('strong').text == 'Backend Offline'
    scripts = [tag.get('src', '') for tag in soup.find_all('script')]
    assert next(i for i, src in enumerate(scripts) if 'backend-health.js' in src) < next(i for i, src in enumerate(scripts) if 'sections/search.js' in src)
