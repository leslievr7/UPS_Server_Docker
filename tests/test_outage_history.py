"""The power-cut history: the record (outage_history.py), its wording on the
History page (history_view.py), the power manager's hooks into it, and the page.

Nothing here touches the network: pings, Wake-on-LAN and email are replaced.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone

import pytest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app')
sys.path.insert(0, APP)

import history_view  # noqa: E402
import outage_history as oh  # noqa: E402
import power_manager  # noqa: E402
from test_web_settings import env, signed_in  # noqa: E402,F401  (fixture)

SERVER, NAS = '192.0.2.10', '192.0.2.20'
HOSTS = {SERVER: 'Server', NAS: 'Storage'}
T0 = 1_764_000_000  # any fixed moment


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(oh, 'HISTORY_FILE', str(tmp_path / 'power_history.json'))
    monkeypatch.setattr(oh, 'CURRENT_FILE', str(tmp_path / 'power_history_current.json'))
    monkeypatch.setattr(oh, 'WAKE_INBOX_FILE', str(tmp_path / 'power_history_wakes.jsonl'))
    return tmp_path


def report(status, at, **extra):
    stamp = datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return dict(status=status, timestamp=stamp, **extra)


def incidents():
    return oh.load_history()['incidents']


# --- The record -----------------------------------------------------------------------

def test_a_brief_silence_is_kept_as_a_blip(files):
    oh.silence_started(now=T0)
    assert oh.has_current()
    oh.silence_ended(now=T0 + 10)
    assert not oh.has_current()
    [blip] = incidents()
    assert blip['kind'] == 'blip'
    assert blip['silence_at'] == T0 and blip['ended_at'] == T0 + 10


def test_a_power_cut_follows_each_machine_until_it_is_back(files):
    oh.silence_started(now=T0)
    oh.cut_declared(now=T0 + 10)
    # Server reports switching off; it still answers pings while it does.
    statuses = {SERVER: report('shutting_down', T0 + 15), NAS: report('on_battery', T0 + 17)}
    oh.observe(HOSTS, statuses, {SERVER: True, NAS: True}, now=T0 + 20)
    current = oh.load_current()
    assert current['machines'][SERVER]['shutdown_at'] == T0 + 15
    assert current['machines'][NAS]['on_battery_at'] == T0 + 17
    assert 'back_at' not in current['machines'][SERVER]

    oh.observe(HOSTS, statuses, {SERVER: False, NAS: True}, now=T0 + 80)
    oh.power_back(now=T0 + 100)
    oh.wol_sent(SERVER, 'Server', now=T0 + 400)
    oh.wol_sent(SERVER, 'Server', now=T0 + 410)  # repeat packets are not new events
    oh.observe(HOSTS, statuses, {SERVER: False, NAS: True}, now=T0 + 420)
    assert oh.has_current(), "still waiting for Server"

    oh.observe(HOSTS, statuses, {SERVER: True, NAS: True}, now=T0 + 500)
    assert not oh.has_current()
    [cut] = incidents()
    assert cut['kind'] == 'cut'
    assert (cut['silence_at'], cut['declared_at'], cut['back_at']) == (T0, T0 + 10, T0 + 100)
    server = cut['machines'][SERVER]
    assert (server['wol_at'], server['back_at']) == (T0 + 400, T0 + 500)
    assert [e['type'] for e in cut['events']] == [
        'silence', 'declared', 'shutdown', 'on_battery', 'power_back', 'wol_sent', 'back']


def test_reports_from_before_the_incident_are_ignored(files):
    oh.silence_started(now=T0)
    oh.cut_declared(now=T0 + 10)
    # Left over from a power cut last week; the machine never reported again.
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 - 7 * 86400)}, {SERVER: False}, now=T0 + 20)
    assert oh.load_current()['machines'] == {}


def test_a_cancelled_countdown(files):
    oh.silence_started(now=T0)
    oh.cut_declared(now=T0 + 10)
    oh.observe(HOSTS, {SERVER: report('shutdown_pending', T0 + 12, remaining_seconds=300)},
               {SERVER: True}, now=T0 + 20)
    oh.power_back(now=T0 + 60)
    oh.observe(HOSTS, {SERVER: report('online', T0 + 65)}, {SERVER: True}, now=T0 + 70)
    assert not oh.has_current(), "nothing shut down, so nothing to wait for"
    [cut] = incidents()
    assert cut['machines'][SERVER]['cancelled_at'] == T0 + 65


def test_a_test_run_by_a_schedule(files):
    oh.test_started(now=T0, schedule='Weekly test')
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 + 7)}, {SERVER: True}, now=T0 + 10)
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 + 7)}, {SERVER: False}, now=T0 + 70)
    oh.test_ended(now=T0 + 600)
    oh.wol_sent(SERVER, 'Server', now=T0 + 900)
    oh.wol_no_answer(SERVER, 'Server', now=T0 + 1500, waited_minutes=10)
    oh.observe(HOSTS, {SERVER: report('wol_sent', T0 + 900)}, {SERVER: True}, now=T0 + 3000)
    [test] = incidents()
    assert test['kind'] == 'test' and test['schedule'] == 'Weekly test'
    assert test['machines'][SERVER]['no_answer_at'] == T0 + 1500


def test_a_real_power_cut_during_a_test_run(files):
    oh.test_started(now=T0)
    oh.silence_started(now=T0 + 100)
    oh.cut_declared(now=T0 + 110)
    oh.power_back(now=T0 + 200)
    oh.observe(HOSTS, {}, {}, now=T0 + 210)
    [cut] = incidents()
    assert cut['kind'] == 'cut' and cut['during_test']


def test_a_new_silence_closes_an_incident_still_waiting_for_machines(files):
    oh.cut_declared(now=T0)
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 + 5)}, {SERVER: False}, now=T0 + 10)
    oh.power_back(now=T0 + 60)
    oh.observe(HOSTS, {}, {SERVER: False}, now=T0 + 70)
    oh.silence_started(now=T0 + 120)
    [first] = incidents()
    assert first['kind'] == 'cut' and 'back_at' not in first['machines'][SERVER]
    assert oh.load_current()['kind'] == 'silence'


def test_after_a_day_the_record_stops_waiting(files):
    oh.cut_declared(now=T0)
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 + 5)}, {SERVER: False}, now=T0 + 10)
    oh.power_back(now=T0 + 60)
    oh.observe(HOSTS, {}, {SERVER: False}, now=T0 + 60 + oh.WAIT_FOR_MACHINES_SECONDS - 1)
    assert oh.has_current()
    oh.observe(HOSTS, {}, {SERVER: False}, now=T0 + 60 + oh.WAIT_FOR_MACHINES_SECONDS)
    assert not oh.has_current()


def test_only_the_newest_incidents_are_kept(files, monkeypatch):
    monkeypatch.setattr(oh, 'MAX_INCIDENTS', 3)
    for i in range(5):
        oh.silence_started(now=T0 + i * 100)
        oh.silence_ended(now=T0 + i * 100 + 10)
    assert [i['silence_at'] for i in incidents()] == [T0 + 200, T0 + 300, T0 + 400]


def test_the_start_of_the_record_is_noted_once(files):
    oh.ensure_started(now=T0)
    oh.ensure_started(now=T0 + 999)
    assert oh.load_history() == {'since': T0, 'incidents': []}


def test_damaged_files_read_as_empty(files):
    (files / 'power_history.json').write_text('{not json')
    (files / 'power_history_current.json').write_text('[]')
    assert oh.load_history() == {'since': None, 'incidents': []}
    assert oh.load_current() is None


def test_nothing_is_recorded_outside_an_incident(files):
    oh.power_back(now=T0)
    oh.test_ended(now=T0)
    oh.wol_sent(SERVER, 'Server', now=T0)
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0)}, {SERVER: False}, now=T0)
    assert not oh.has_current() and incidents() == []


# --- Wording on the page --------------------------------------------------------------

@pytest.mark.parametrize('seconds, text', [
    (0, '0 s'), (31, '31 s'), (60, '1 min'), (252, '4 min 12 s'),
    (3600, '1 h'), (20460, '5 h 41 min'), (86400, '1 d'), (183600, '2 d 3 h'),
])
def test_durations(seconds, text):
    assert history_view.duration(seconds) == text


def test_the_page_describes_a_power_cut(files):
    test_a_power_cut_follows_each_machine_until_it_is_back(files)
    view = history_view.build_history(oh.load_history(), None, now=T0 + 600)
    [entry] = view['months'][0]['entries']
    assert entry['title'] == 'Power cut' and entry['open']
    assert entry['length'] == '~1 min 40 s'
    assert entry['outcome'][0] == 'All back up'
    assert entry['summary'] == 'Server was off for ~8 min 5 s. Storage kept running.'
    texts = [i['text'] for i in entry['timeline']]
    assert texts == ['Every sentinel went silent', 'Power cut declared', 'Server started shutting down',
                     'Storage kept running on battery', 'Power back', 'WoL sent to Server',
                     'Server answered again']
    wol = entry['timeline'][5]
    assert wol['note'] == '5 min after the power came back.'
    assert entry['timeline'][6]['note'] == '~1 min 40 s after the wake-up signal.'
    assert entry['timeline'][1]['note'] == 'Sentinels remained silent.'
    assert entry['timeline'][2]['note'] == 'No countdown'
    assert [m['label'] for m in entry['machines']] == ['Shut down', 'Kept running']
    assert view['counts'] == {'cut': 1, 'test': 0}


def test_the_page_describes_a_late_wake_up(files):
    test_a_test_run_by_a_schedule(files)
    entry = history_view.build_history(oh.load_history(), None, now=T0 + 4000)['months'][0]['entries'][0]
    assert entry['title'] == 'Test run' and entry['subtitle'] == 'Schedule "Weekly test"'
    assert entry['outcome'][0] == 'Server woke late'
    notes = {i['text']: i['note'] for i in entry['timeline']}
    assert notes['Test mode started'] == 'By the schedule "Weekly test".'
    assert notes["Server didn't answer"] == 'Still silent 10 min after the wake-up signal. One more signal was sent.'


def test_the_page_says_when_a_machine_never_came_back(files):
    test_after_a_day_the_record_stops_waiting(files)
    entry = history_view.build_history(oh.load_history(), None)['months'][0]['entries'][0]
    assert entry['outcome'][0] == "Server didn't come back"
    assert 'was still off when this was closed' in entry['summary']


def test_an_incident_in_progress_is_shown_first(files):
    test_a_brief_silence_is_kept_as_a_blip(files)
    oh.cut_declared(now=T0 + 500)
    view = history_view.build_history(oh.load_history(), oh.load_current(), now=T0 + 530)
    first, second = view['months'][0]['entries']
    assert first['in_progress'] and first['outcome'][0] == 'Power is out'
    assert first['length'] == '30 s' and first['length_unit'] == 'without power so far'
    assert second['kind'] == 'blip' and not second.get('open')


def test_a_machine_without_a_script_is_followed_from_its_wake_up(files):
    MEDIA = '192.0.2.13'
    oh.cut_declared(now=T0)
    oh.power_back(now=T0 + 60)
    oh.wol_sent(MEDIA, 'Media PC', now=T0 + 120)
    oh.observe({MEDIA: 'Media PC'}, {}, {MEDIA: False}, now=T0 + 130)
    view = history_view.build_history(oh.load_history(), oh.load_current(), now=T0 + 130)
    entry = view['months'][0]['entries'][0]
    assert entry['outcome'][0] == 'Waiting for Media PC'
    assert [m['label'] for m in entry['machines']] == ['Woken']
    oh.observe({MEDIA: 'Media PC'}, {}, {MEDIA: True}, now=T0 + 150)
    [cut] = incidents()
    entry = history_view.build_history(oh.load_history(), None)['months'][0]['entries'][0]
    assert entry['outcome'][0] == 'All back up'
    assert entry['summary'] == 'Media PC was woken and answered ~30 s later.'

    # Renamed in Settings since: shown by its new name, by address.
    entry = history_view.build_history(oh.load_history(), None, names={MEDIA: 'Living room PC'})
    entry = entry['months'][0]['entries'][0]
    assert entry['summary'] == 'Living room PC was woken and answered ~30 s later.'
    assert 'WoL sent to Living room PC' in [i['text'] for i in entry['timeline']]
    assert oh.load_history()['incidents'][-1]['machines'][MEDIA]['name'] == 'Media PC'


def test_the_dashboard_line_while_machines_are_still_starting(files):
    oh.cut_declared(now=T0)
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 + 5)}, {SERVER: False}, now=T0 + 10)
    assert history_view.last_power_cut(oh.load_history(), oh.load_current()) is None, "still out"
    oh.power_back(now=T0 + 60)
    line = history_view.last_power_cut(oh.load_history(), oh.load_current())
    assert line.endswith(', ~1 min')


def test_the_dashboard_line_names_the_last_power_cut(files):
    assert history_view.last_power_cut(oh.load_history(), None) is None
    test_a_power_cut_follows_each_machine_until_it_is_back(files)
    line = history_view.last_power_cut(oh.load_history(), None)
    assert line.startswith('Last power cut: ') and line.endswith(', ~1 min 40 s')


# --- The power manager's hooks ------------------------------------------------------------

CONFIG = '''SENTINEL_HOSTS="192.0.2.101"
WOL_DELAY_MINUTES="0"
WOL_CONFIRM_TIMEOUT_MINUTES="0"
DEFAULT_BROADCAST_IP="192.0.2.255"
API_TOKEN="test-token"
POWER_SIMULATION_MODE="false"
BATTERY_MONITOR_ENABLED="false"

[WAKE_HOST_1]
NAME="Server"
IP="192.0.2.10"
MAC="02:00:00:00:00:10"
AUTO_WOL="true"
SHUTDOWN_DELAY_MINUTES="0"
'''


@pytest.fixture
def world(tmp_path, monkeypatch, files):
    """A pretend site: one sentinel, one machine, and a fake ping and WoL."""
    for module in (power_manager,):
        for name, value in list(vars(module).items()):
            if isinstance(value, str) and value.startswith(('/var/run/nut/', '/etc/nut/')):
                monkeypatch.setattr(module, name, str(tmp_path / os.path.basename(value)))
    (tmp_path / 'power_manager.conf').write_text(CONFIG)
    (tmp_path / 'client_status.json').write_text('{}')
    up = {'192.0.2.101': True, SERVER: True}
    sent = []

    class Done:
        def __init__(self, code):
            self.returncode, self.stderr, self.stdout = code, b'', b''

    def fake_run(cmd, **kw):
        if cmd[0] == power_manager.WAKEONLAN_CMD:
            sent.append(cmd[-1])
            return Done(0)
        return Done(0 if up.get(cmd[-1]) else 1)

    monkeypatch.setattr(power_manager, 'WAKEONLAN_CMD', '/nonexistent/wakeonlan')
    monkeypatch.setattr(power_manager.subprocess, 'run', fake_run)
    monkeypatch.setattr(power_manager.reachability, 'check',
                        lambda ips, **kw: {ip: bool(up.get(ip)) for ip in ips})
    monkeypatch.setattr(power_manager.Notifier, 'send', lambda self, *a, **k: None)

    def check():
        power_manager.PowerManager().run(iteration=1)

    def client(status):
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        (tmp_path / 'client_status.json').write_text(json.dumps({SERVER: {'status': status, 'timestamp': stamp}}))

    return {'up': up, 'sent': sent, 'check': check, 'client': client}


def test_the_power_manager_records_a_whole_power_cut(world):
    up, check = world['up'], world['check']
    check()
    assert oh.load_history()['since'] and not oh.has_current()

    up['192.0.2.101'] = False
    check()                              # first silent check
    assert oh.load_current()['kind'] == 'silence'
    check()                              # second: a power cut
    assert oh.load_current()['kind'] == 'cut'
    world['client']('shutting_down')
    check()
    up[SERVER] = False
    check()                              # Server has switched off
    up['192.0.2.101'] = True
    check()                              # power back
    check()                              # WoL (no delay in this config)
    assert world['sent'] == ['02:00:00:00:00:10']
    up[SERVER] = True
    check()                              # Server answers
    assert not oh.has_current()
    [cut] = incidents()
    assert [e['type'] for e in cut['events']] == [
        'silence', 'declared', 'shutdown', 'power_back', 'wol_sent', 'back']


def test_the_power_manager_records_a_brief_silence(world):
    world['check']()
    world['up']['192.0.2.101'] = False
    world['check']()
    world['up']['192.0.2.101'] = True
    world['check']()
    assert [i['kind'] for i in incidents()] == ['blip']


def test_a_broken_history_never_stops_the_power_logic(world, monkeypatch):
    def broken(*a, **k):
        raise OSError('disk full')
    for name in ('silence_started', 'cut_declared', 'observe', 'ensure_started'):
        monkeypatch.setattr(oh, name, broken)
    sent = []
    monkeypatch.setattr(power_manager.Notifier, 'send', lambda self, kind, *a: sent.append(kind))
    world['up']['192.0.2.101'] = False
    world['check']()
    world['check']()
    assert 'POWER_FAIL' in sent, "the power cut is still announced"


def test_a_test_run_is_stamped_when_the_check_began(world, tmp_path, monkeypatch):
    """Clients hear about test mode part-way through the check and stamp their
    own countdown, so a stamp from the end of the check came after theirs."""
    conf = tmp_path / 'power_manager.conf'
    conf.write_text(conf.read_text().replace('POWER_SIMULATION_MODE="false"',
                                             'POWER_SIMULATION_MODE="true"'))
    clock = [1_800_000_000]
    monkeypatch.setattr(power_manager.time, 'time', lambda: clock[0])
    pings = power_manager.reachability.check

    def slow_pings(ips, **kw):
        clock[0] += 6  # each round of pings takes a while
        return pings(ips, **kw)

    monkeypatch.setattr(power_manager.reachability, 'check', slow_pings)
    world['check']()
    assert oh.load_current()['test_started_at'] == 1_800_000_000


# --- The page -------------------------------------------------------------------------------

def test_history_page_and_nav(env, files):
    client = signed_in(env)
    html = client.get('/history').get_data(as_text=True)
    assert 'No power cuts yet' in html
    assert re.search(r'href="/history"[^>]*aria-current="page"', html)

    test_a_power_cut_follows_each_machine_until_it_is_back(files)
    html = client.get('/history').get_data(as_text=True)
    # Settings has the machine at Server's address as "Proxmox": today's name is shown.
    assert 'Proxmox answered again' in html and 'data-filter="test"' in html
    dash = client.get('/').get_data(as_text=True)
    assert 'Last power cut: ' in dash and 'View history' in dash


def test_history_page_needs_sign_in(env, files):
    r = env['client'].get('/history')
    assert r.status_code in (302, 303)


# --- The UPS losing power while the house has it --------------------------------------------

def test_the_ups_losing_power_alone(files):
    oh.ups_lost_power(started=T0, now=T0 + 80)
    current = oh.load_current()
    assert current['kind'] == 'ups_power' and current['started'] == T0
    oh.observe(HOSTS, {SERVER: report('shutting_down', T0 + 300)}, {SERVER: True}, now=T0 + 310)
    oh.observe(HOSTS, {}, {SERVER: False}, now=T0 + 400)
    oh.ups_power_back(now=T0 + 600)
    assert oh.has_current(), "still waiting for Server"
    oh.observe(HOSTS, {}, {SERVER: True}, now=T0 + 700)
    [ups] = incidents()
    assert [e['type'] for e in ups['events']] == ['ups_lost', 'shutdown', 'ups_back', 'back']


def test_the_page_describes_the_ups_losing_power(files):
    oh.ups_lost_power(started=T0, now=T0 + 80)
    view = history_view.build_history(oh.load_history(), oh.load_current(), now=T0 + 90)
    entry = view['months'][0]['entries'][0]
    assert entry['title'] == 'UPS lost power' and entry['outcome'][0] == 'UPS on battery'
    assert entry['length_unit'] == 'on battery so far'
    assert entry['summary'].startswith('The sentinels are still answering, so the house has power. '
                                       "Check the UPS's plug, socket and breaker.")
    assert history_view.last_power_cut(oh.load_history(), oh.load_current()) is None

    oh.ups_power_back(now=T0 + 300)
    oh.observe(HOSTS, {}, {}, now=T0 + 310)
    view = history_view.build_history(oh.load_history(), None, now=T0 + 400)
    entry = view['months'][0]['entries'][0]
    assert entry['group'] == 'cut' and entry['expandable'] and entry['length'] == '5 min'
    assert entry['summary'].startswith('The sentinels kept answering, so the house had power. '
                                       "The likely cause was the UPS's plug, socket or breaker.")
    assert [i['text'] for i in entry['timeline']] == ['The UPS switched to its battery',
                                                      'The UPS has power again']
    assert view['counts'] == {'cut': 1, 'test': 0}
    assert history_view.last_power_cut(oh.load_history(), None).startswith('UPS last lost power: ')


def test_the_ups_losing_power_during_a_test_run(files):
    oh.test_started(now=T0)
    oh.ups_lost_power(started=T0 + 100, now=T0 + 180)
    oh.test_ended(now=T0 + 200)
    assert oh.load_current()['kind'] == 'ups_power' and not oh.load_current().get('ended_at')
    oh.ups_power_back(now=T0 + 400)
    oh.observe(HOSTS, {}, {}, now=T0 + 410)
    entry = history_view.build_history(oh.load_history(), None)['months'][0]['entries'][0]
    assert entry['title'] == 'UPS lost power during a test run'


def test_the_power_manager_records_the_ups_losing_power(tmp_path, monkeypatch, files):
    monkeypatch.setattr(power_manager, 'BATTERY_OUTAGE_STATE_FILE', str(tmp_path / 'battery_outage.json'))
    pm = power_manager.PowerManager.__new__(power_manager.PowerManager)
    pm.config = {'BATTERY_ONLY_OUTAGE_CYCLES': '1'}
    pm.battery_monitor = type('Monitor', (), {'enabled': True})()
    pm.real_power_offline = False
    pm.sentinel_online_count = pm.sentinel_total_count = 1
    pm.notifier = type('Quiet', (), {'send': lambda self, *a, **k: None})()
    pm._battery_context = pm._shutdown_plan = lambda: ''

    pm.battery_status = type('Battery', (), {'ac_power': False})()
    pm._check_battery_only_outage()
    assert oh.load_current()['kind'] == 'ups_power'
    pm.battery_status = type('Battery', (), {'ac_power': True})()
    pm._check_battery_only_outage()
    assert oh.load_current()['ups_back_at']


# --- Wake presses on the dashboard ---------------------------------------------------------------

def test_a_wake_press_outside_a_power_cut_waits_for_an_answer(files):
    oh.wake_pressed(SERVER, 'Server', answering=False, now=T0)
    oh.record_wake_presses()
    assert oh.load_current()['kind'] == 'wake'
    view = history_view.build_history(oh.load_history(), oh.load_current(), now=T0 + 20)
    entry = view['months'][0]['entries'][0]
    assert entry['title'] == 'Server woken by hand' and entry['outcome'][0] == 'Waiting for Server'
    assert entry['group'] == 'other' and not entry['expandable']

    oh.observe(HOSTS, {}, {SERVER: False}, now=T0 + 30)
    oh.observe(HOSTS, {}, {SERVER: True}, now=T0 + 70)
    assert not oh.has_current()
    entry = history_view.build_history(oh.load_history(), None)['months'][0]['entries'][0]
    assert entry['outcome'][0] == 'Answered'
    assert entry['length'] == '~1 min 10 s' and entry['length_unit'] == 'to answer'
    assert entry['summary'] == 'Server answered ~1 min 10 s after the wake-up signal.'
    assert not os.path.getsize(oh.WAKE_INBOX_FILE), "the press was taken in"


def test_a_wake_press_on_a_machine_that_was_already_on(files):
    oh.wake_pressed(NAS, 'Storage', answering=True, now=T0)
    oh.record_wake_presses()
    assert not oh.has_current()
    entry = history_view.build_history(oh.load_history(), None)['months'][0]['entries'][0]
    assert entry['outcome'][0] == 'Already on' and entry['length'] is None
    assert entry['summary'] == 'Storage was already answering pings.'


def test_a_wake_press_during_a_power_cut_goes_into_it(files):
    oh.cut_declared(now=T0)
    oh.power_back(now=T0 + 60)
    oh.wake_pressed(SERVER, 'Server', answering=False, now=T0 + 90)
    oh.record_wake_presses()
    oh.observe(HOSTS, {}, {SERVER: True}, now=T0 + 150)
    [cut] = incidents()
    assert cut['kind'] == 'cut'
    entry = history_view.build_history(oh.load_history(), None)['months'][0]['entries'][0]
    texts = [i['text'] for i in entry['timeline']]
    assert 'Server woken by hand' in texts and 'Server answered again' in texts
    assert entry['machines'][0]['facts'][0] == ('Woken by hand', history_view.clock(T0 + 90))
    assert entry['summary'] == 'Server was woken and answered ~1 min later.'


def test_a_new_power_cut_closes_an_unanswered_wake_press(files):
    oh.wake_pressed(SERVER, 'Server', answering=False, now=T0)
    oh.record_wake_presses()
    oh.silence_started(now=T0 + 300)
    wake = incidents()[0]
    entry = history_view.build_incident(wake, T0 + 400)
    assert entry['outcome'][0] == "Server didn't answer"
    assert entry['summary'] == f"Server hadn’t answered by {history_view.clock(T0 + 300)}."


def test_broken_lines_in_the_wake_inbox_are_skipped(files):
    with open(oh.WAKE_INBOX_FILE, 'w') as f:
        f.write('not json\n{"ip": "x"}\n')
    oh.wake_pressed(SERVER, 'Server', answering=True, now=T0)
    oh.record_wake_presses()
    assert [i['kind'] for i in incidents()] == ['wake']


def _press_wake(client):
    from test_web_settings import token
    return client.post('/wol/WAKE_HOST_1', headers={'X-CSRF-Token': token(client),
                                                    'X-Requested-With': 'fetch'})


def test_the_wake_button_notes_the_press(env, files, monkeypatch):
    import web_gui
    monkeypatch.setattr(web_gui, 'get_reachability', lambda: ({}, {'192.0.2.10': False}))
    r = _press_wake(signed_in(env))
    assert r.get_json()['success']
    with open(oh.WAKE_INBOX_FILE) as f:
        [press] = [json.loads(line) for line in f]
    assert press['ip'] == '192.0.2.10' and press['answering'] is False


def test_a_broken_history_never_fails_the_wake_button(env, files, monkeypatch):
    def broken(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(oh, 'wake_pressed', broken)
    r = _press_wake(signed_in(env))
    assert r.get_json()['success'] and env['sent']
