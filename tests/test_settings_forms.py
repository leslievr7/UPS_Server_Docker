"""The markup the Settings page script (static/js/settings-forms.js) relies on.

The behaviour itself runs in the browser; these catch a template or route edit
that would quietly break saving in place or the unsaved-changes marks.
"""

import json
import os
import re

import pytest

from test_web_settings import env, parsed, signed_in, token  # noqa: F401

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app')


@pytest.fixture
def page(env):  # noqa: F811
    return signed_in(env).get('/config').get_data(as_text=True)


def guarded_forms(page):
    return {m.group(2): m.group(0) for m in
            re.finditer(r'<form[^>]*action="([^"]+)"[^>]*data-guard="([^"]+)".*?</form>', page, re.S)}


def test_every_tab_with_a_save_button_is_guarded(page):
    actions = dict(re.findall(r'<form[^>]*action="([^"]+)"[^>]*data-guard="([^"]+)"', page))
    assert actions == {'/settings/general': 'General', '/settings/notifications': 'Notifications',
                       '/settings/battery': 'Battery', '/security/proxies': 'Security'}


def test_each_guarded_form_has_its_note_and_undo_button(page):
    forms = guarded_forms(page)
    assert len(forms) == 4
    for name, html in forms.items():
        assert html.count('data-undo') == 1, name
        assert 'Unsaved changes' in html, name


def test_notes_and_dots_start_hidden(page):
    for tag in re.findall(r'<[^>]*(?:data-unsaved|class="tab-unsaved")[^>]*>', page):
        assert re.search(r'\bhidden>$', tag), tag


def test_every_tab_has_a_dot(page):
    tabs = re.findall(r'<button type="button" role="tab".*?</button>', page, re.S)
    assert len(tabs) == 6
    assert all('tab-unsaved' in tab for tab in tabs)


def test_a_test_button_says_when_it_will_save_first(page):
    button = re.search(r'<button[^>]*form="test-email-form".*?</button>',
                       guarded_forms(page)['Notifications'], re.S).group(0)
    assert '<span data-no-edits>Send a test email</span>' in button
    assert '<span data-unsaved hidden>Save and send a test</span>' in button


def test_pop_ups_ask_before_throwing_edits_away(page):
    assert 'id="discard-dialog"' in page
    assert 'id="discard-keep"' in page and 'id="discard-yes"' in page
    # Cancel says it's on purpose, so only Escape or a tap outside asks.
    assert "close('cancel')" in page and ".close()\"" not in page
    script = open(os.path.join(APP, 'static', 'js', 'settings-forms.js')).read()
    assert "pop.close('saved')" in script


def test_switches_that_save_themselves_are_not_guarded(page):
    for html in guarded_forms(page).values():
        assert 'data-autosave' not in html


def test_the_page_loads_the_script_and_everything_it_looks_up(page):
    assert 'js/settings-forms.js' in page
    script = open(os.path.join(APP, 'static', 'js', 'settings-forms.js')).read()
    for element in re.findall(r"getElementById\('([^']+)'\)", script):
        assert f'id="{element}"' in page


def test_every_form_but_logout_saves_in_place(page):
    reloading = [tag for tag in re.findall(r'<form[^>]*>', page) if 'data-in-place' not in tag]
    assert reloading and all('action="/logout"' in tag for tag in reloading)


def test_regions_redrawn_after_a_save_have_an_id(page):
    ids = [re.search(r'\bid="([^"]+)"', tag).group(1)
           for tag in re.findall(r'<[^>]*\bdata-refresh\b[^>]*>', page)]
    assert set(ids) == {'test-mode-region', 'panel-machines', 'panel-schedules',
                        'test-mode-dialog', 'host-battery', 'settings-data', 'machine-data'}


def test_page_data_is_readable_json(page):
    data = json.loads(re.search(r'id="settings-data"[^>]*>(.*?)</script>', page, re.S).group(1))
    assert data['schedules']['SCHEDULE_1']['TIME'] == '03:00'
    machines = json.loads(re.search(r'id="machine-data"[^>]*>(.*?)</script>', page, re.S).group(1))
    assert machines['hosts']['WAKE_HOST_1']['NAME'] == 'Proxmox'
    assert machines['broadcast'] == '192.0.2.255'


def test_the_dashboard_edits_machines_in_place(env):  # noqa: F811
    """Edit and Delete in a machine's details open the same pop-ups as Settings,
    on the dashboard, instead of going to Settings."""
    page = signed_in(env).get('/').get_data(as_text=True)
    for element in ('host-dialog', 'host-form', 'delete-dialog', 'delete-form', 'discard-dialog',
                    'machine-data', 'machine-edit', 'machine-delete'):
        assert f'id="{element}"' in page, element
    assert 'js/machine-form.js' in page and '?edit=' not in page
    script = open(os.path.join(APP, 'static', 'js', 'machine-form.js')).read()
    for element in re.findall(r"getElementById\('([^']+)'\)", script):
        # Only while the battery monitor is on; only on the Settings page.
        if element not in ('host-power-source', 'settings'):
            assert f'id="{element}"' in page, element


# The script reads the outcome off the page a save leads to: an error message
# means "keep what was typed"; anything else means it was saved.

def save(client, url, **data):
    data['csrf_token'] = token(client)
    r = client.post(url, data=data, headers={'X-Requested-With': 'fetch'}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert 'id="settings"' in html
    return re.findall(r'class="toast"[^>]*data-category="([^"]+)"', html)


def test_a_save_that_works_says_so_without_an_error(env):  # noqa: F811
    client = signed_in(env)
    assert save(client, '/settings/notifications', smtp_server='mail.example.com') == ['success']


@pytest.mark.parametrize('url, data', [
    ('/settings/general', {'sentinel_hosts': 'not-an-address'}),
    ('/settings/notifications', {'smtp_port': '99999'}),
    ('/settings/battery', {'battery_enabled': 'true', 'battery_api_url': 'nope'}),
    ('/security/proxies', {'trusted_proxies': 'nope'}),
    ('/add_wake_host', {'name': 'X', 'ip': 'nope', 'mac': '02:00:00:00:00:11'}),
    ('/security/password', {'current': 'wrong', 'password': 'a-new-password', 'confirm': 'a-new-password'}),
])
def test_a_save_that_is_turned_down_says_so_with_an_error(env, url, data):  # noqa: F811
    before = env['conf'].read_text()
    assert save(signed_in(env), url, **data) == ['error']
    assert env['conf'].read_text() == before


def test_saving_one_tab_leaves_the_other_tabs_settings_alone(env):  # noqa: F811
    client = signed_in(env)
    before = parsed(env)
    save(client, '/settings/notifications', smtp_server='mail.example.com', smtp_recipients='a@example.com')
    after = parsed(env)
    changed = {k for k in set(before[0]) | set(after[0]) if before[0].get(k, '') != after[0].get(k, '')}
    assert 'SMTP_SERVER' in changed
    assert all(k.startswith('SMTP_') for k in changed)
    assert before[1:] == after[1:]


def test_a_signed_out_save_is_refused_rather_than_sent_to_the_sign_in_page(env):  # noqa: F811
    client = signed_in(env)
    tok = token(client)
    with client.session_transaction() as s:
        del s['signed_in']
    r = client.post('/settings/general', data={'csrf_token': tok}, headers={'X-Requested-With': 'fetch'})
    assert r.status_code == 401
