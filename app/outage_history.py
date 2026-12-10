"""The power-cut history: what happened in each power cut and test run.

The logs say all of this too, but they rotate away after a couple of weeks and
their wording changes between versions, so the History page keeps its own
small record instead. It lives next to power_manager.conf, the one folder that
survives rebuilding the container.

Two files:

- CURRENT_FILE holds the incident that is still going on, or still waiting for
  its machines to come back. It exists only while there is one, so the power
  manager's 10-second check only has to look for it.
- HISTORY_FILE holds the finished incidents, oldest first, and the time the
  record started. It is only rewritten when an incident finishes.

Only the power manager writes these files (it runs one check at a time under
its own lock); the web GUI only reads them. Every write is an atomic swap, so a
reader never sees half a file. The one thing the web GUI adds is a line in
WAKE_INBOX_FILE when someone presses Wake on the dashboard; the power manager
takes those lines into the record on its next check.

An incident goes through these stages:

    silence -> blip              a sentinel answered before a cut was declared
    silence -> cut -> ended      power came back
    test -> ended                test mode was switched off
    ups_power -> ended           the UPS lost power while the sentinels kept
                                 answering, then got it back
    wake -> ended                someone pressed Wake on the dashboard outside
                                 any power cut (ended at once; it only waits
                                 for the machine to answer)
    ended -> closed              every machine that went off answered again,
                                 a new incident began, or a day passed

Times are Unix timestamps; the page turns them into local time.
"""
import fcntl
import json
import os
import time
from datetime import datetime, timezone

HISTORY_FILE = "/etc/nut/power_history.json"
CURRENT_FILE = "/etc/nut/power_history_current.json"
WAKE_INBOX_FILE = "/etc/nut/power_history_wakes.jsonl"

# Finished incidents kept. Each is roughly 1-2 KB, so the file stays under 1 MB
# even if a flaky sentinel adds a brief silence every day for over a year.
MAX_INCIDENTS = 500

# After the power is back (or test mode ends), how long the record waits for
# machines that shut down to answer again before it closes the incident with
# them still off. Matches how long the WoL check keeps watching.
WAIT_FOR_MACHINES_SECONDS = 24 * 3600

# A machine's last report must be this recent, relative to the start of the
# incident, to count. Older ones are left over from before it began.
REPORT_GRACE_SECONDS = 15


def _now(now):
    return int(now if now is not None else time.time())


# --- Files -----------------------------------------------------------------

def _read_json(path):
    try:
        with open(path, 'r') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return None
    except (IOError, OSError, ValueError):
        return None


def _write_json(path, data):
    temp = f"{path}.tmp"
    with open(temp, 'w') as f:
        json.dump(data, f, separators=(',', ':'))
    os.replace(temp, path)


def load_history():
    """{'since': timestamp or None, 'incidents': [...]}, oldest first."""
    data = _read_json(HISTORY_FILE) or {}
    incidents = data.get('incidents')
    return {
        'since': data.get('since'),
        'incidents': incidents if isinstance(incidents, list) else [],
    }


def load_current():
    """The incident still in progress, or None."""
    return _read_json(CURRENT_FILE)


def has_current():
    return os.path.exists(CURRENT_FILE)


def ensure_started(now=None):
    """Note the day the record began, the first time the power manager runs."""
    if not os.path.exists(HISTORY_FILE):
        _write_json(HISTORY_FILE, {'since': _now(now), 'incidents': []})


def _save_current(incident):
    _write_json(CURRENT_FILE, incident)


def _close(incident, now):
    """Move an incident from CURRENT_FILE into the finished list."""
    incident['closed_at'] = now
    if not incident.get('ended_at'):
        incident['ended_at'] = now
    history = load_history()
    history['since'] = history['since'] or incident.get('started', now)
    history['incidents'].append(incident)
    history['incidents'] = history['incidents'][-MAX_INCIDENTS:]
    _write_json(HISTORY_FILE, history)
    try:
        os.remove(CURRENT_FILE)
    except FileNotFoundError:
        pass


def _new(kind, now):
    return {
        'id': datetime.fromtimestamp(now, timezone.utc).strftime('%Y%m%d%H%M%S'),
        'kind': kind,
        'started': now,
        'events': [],
        'machines': {},
    }


def _event(incident, now, kind, **details):
    entry = {'t': now, 'type': kind}
    entry.update({k: v for k, v in details.items() if v is not None})
    incident['events'].append(entry)


def _start(kind, now):
    """Begin a new incident, closing one that was only waiting for machines."""
    current = load_current()
    if current:
        _close(current, now)
    return _new(kind, now)


def _active(incident):
    """Still in the middle of it: no power back and no end of test mode yet."""
    return incident is not None and not incident.get('ended_at')


# --- What the power manager reports ------------------------------------------

def silence_started(now=None):
    """Every sentinel was silent on this check, for the first time in a row."""
    now = _now(now)
    current = load_current()
    if current is not None and _active(current):
        # Test mode is running; a real power cut may be starting under it.
        if not current.get('declared_at'):
            _event(current, now, 'silence')
            current['silence_at'] = now
            _save_current(current)
        return
    incident = _start('silence', now)
    incident['silence_at'] = now
    _event(incident, now, 'silence')
    _save_current(incident)


def silence_ended(now=None):
    """A sentinel answered again. Only means something before a cut is declared."""
    now = _now(now)
    current = load_current()
    if current is None or not _active(current):
        return
    if current.get('declared_at') or not current.get('silence_at'):
        return
    _event(current, now, 'silence_ended')
    if current['kind'] == 'test':
        # Ready for the next silence during the same test run.
        current.pop('silence_at', None)
    if current['kind'] == 'silence':
        current['kind'] = 'blip'
        current['ended_at'] = now
        _close(current, now)
    else:
        _save_current(current)


def cut_declared(now=None):
    """The silence lasted long enough: this is a power cut."""
    now = _now(now)
    current = load_current()
    if current is None or not _active(current):
        current = _start('cut', now)
    if current.get('declared_at'):
        return
    if current['kind'] == 'test':
        current['during_test'] = True
    current['kind'] = 'cut'
    current['declared_at'] = now
    _event(current, now, 'declared')
    _save_current(current)


def power_back(now=None):
    """A sentinel answers again after a declared power cut."""
    now = _now(now)
    current = load_current()
    if not current or not current.get('declared_at') or current.get('back_at'):
        return
    current['back_at'] = now
    current['ended_at'] = now
    _event(current, now, 'power_back')
    _save_current(current)


def test_started(now=None, schedule=None):
    """Test mode began, by a schedule (its name) or by hand (None)."""
    now = _now(now)
    current = load_current()
    if current is not None and _active(current):
        if not current.get('test_started_at'):
            current['test_started_at'] = now
            _event(current, now, 'test_started', schedule=schedule)
            _save_current(current)
        return
    incident = _start('test', now)
    incident['test_started_at'] = now
    if schedule:
        incident['schedule'] = schedule
    _event(incident, now, 'test_started', schedule=schedule)
    _save_current(incident)


def test_ended(now=None):
    """Test mode was switched off."""
    now = _now(now)
    current = load_current()
    if not current or not current.get('test_started_at') or current.get('test_ended_at'):
        return
    current['test_ended_at'] = now
    _event(current, now, 'test_ended')
    if current['kind'] == 'test':
        current['ended_at'] = now
    _save_current(current)


def wol_sent(ip, name, now=None):
    """A Wake-on-LAN packet left for this machine. Only the first one counts."""
    now = _now(now)
    current = load_current()
    if not current:
        return
    machine = current['machines'].setdefault(ip, {'name': name})
    if machine.get('wol_at'):
        return
    machine['wol_at'] = now
    # A packet only goes out after the machine failed a ping, so it is off now
    # and counts as back the next time it answers. This covers machines with
    # no UPS script, which never report shutting down.
    machine.setdefault('off_seen_at', now)
    _event(current, now, 'wol_sent', ip=ip, name=name)
    _save_current(current)


def wol_no_answer(ip, name, now=None, waited_minutes=None):
    """The machine still hadn't answered when the WoL check gave its warning."""
    now = _now(now)
    current = load_current()
    if not current:
        return
    machine = current['machines'].setdefault(ip, {'name': name})
    if machine.get('no_answer_at'):
        return
    machine['no_answer_at'] = now
    _event(current, now, 'no_answer', ip=ip, name=name, waited=waited_minutes)
    _save_current(current)


def ups_lost_power(started, now=None):
    """The battery monitor says the UPS is on battery, but the sentinels answer.

    Called once the disagreement has lasted long enough to count. `started` is
    the check at which the battery monitor first said so.
    """
    now = _now(now)
    started = int(min(started, now))
    current = load_current()
    if current is not None and _active(current):
        # Only test mode can be running here: the sentinels are answering, so
        # there is no power cut or silence under way.
        if current['kind'] != 'test' or current.get('ups_lost_at'):
            return
        current['during_test'] = True
        current['kind'] = 'ups_power'
    else:
        current = _start('ups_power', started)
    current['ups_lost_at'] = started
    _event(current, started, 'ups_lost')
    _save_current(current)


def ups_power_back(now=None):
    """The battery monitor says the UPS is fed from the wall again."""
    now = _now(now)
    current = load_current()
    if not current or not current.get('ups_lost_at') or current.get('ups_back_at'):
        return
    current['ups_back_at'] = now
    _event(current, now, 'ups_back')
    if current['kind'] == 'ups_power':
        current['ended_at'] = now
    _save_current(current)


# --- Wake presses from the dashboard ------------------------------------------

def wake_pressed(ip, name, answering, now=None):
    """Called by the web GUI when someone presses Wake on the dashboard.

    Only adds a line to WAKE_INBOX_FILE: the power manager owns the record and
    takes the line in on its next check. `answering` is whether the machine
    answered pings when the button was pressed.
    """
    line = json.dumps({'t': _now(now), 'ip': ip, 'name': name,
                       'answering': bool(answering)}, separators=(',', ':'))
    with open(WAKE_INBOX_FILE, 'a') as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        f.write(line + '\n')


def _take_wake_presses():
    """Read and empty WAKE_INBOX_FILE. Unreadable lines are dropped."""
    if not os.path.exists(WAKE_INBOX_FILE):
        return []
    with open(WAKE_INBOX_FILE, 'r+') as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        lines = f.read().splitlines()
        f.seek(0)
        f.truncate()
    presses = []
    for line in lines:
        try:
            press = json.loads(line)
            presses.append({'t': int(press['t']), 'ip': str(press['ip']),
                            'name': str(press.get('name') or press['ip']),
                            'answering': bool(press.get('answering'))})
        except (ValueError, KeyError, TypeError):
            continue
    return presses


def record_wake_presses(now=None):
    """Take the dashboard's Wake presses into the record.

    During a power cut or test run (or while one waits for its machines) the
    press goes into that incident. Otherwise it gets a small incident of its
    own, which closes once the machine answers.
    """
    for press in sorted(_take_wake_presses(), key=lambda p: p['t']):
        t, ip, name = press['t'], press['ip'], press['name']
        current = load_current()
        if current is None:
            current = _new('wake', t)
            current['ended_at'] = t
        machine = current['machines'].setdefault(ip, {'name': name})
        _event(current, t, 'manual_wake', ip=ip, name=name,
               answering=True if press['answering'] else None)
        if press['answering']:
            machine.setdefault('already_on_at', t)
        elif not machine.get('manual_wake_at') or machine.get('back_at'):
            # Off when the button was pressed, so it counts as back the next
            # time it answers a ping.
            machine['manual_wake_at'] = t
            machine['off_seen_at'] = t
            machine.pop('back_at', None)
        if current['kind'] == 'wake' and not waiting_for(current):
            _close(current, t)  # it was already on: nothing to wait for
        else:
            _save_current(current)


def _parse_report_time(value):
    try:
        text = str(value)
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError):
        return None


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _went_off(machine):
    """It shut down, or it was found off and sent a wake-up signal."""
    return bool(machine.get('shutdown_at') or machine.get('wol_at')
                or machine.get('manual_wake_at'))


def waiting_for(incident):
    """Machines that went off in this incident and haven't answered since."""
    return [m for m in (incident.get('machines') or {}).values()
            if _went_off(m) and not m.get('back_at')]


def observe(hosts, client_statuses, reachable, now=None):
    """Follow the machines through an incident, once per check.

    hosts: {ip: name} for every configured machine.
    client_statuses: client_status.json, the last report from each UPS script.
    reachable: {ip: True/False} from this check's pings (missing = unknown).

    Records each machine's countdown, shutdown, "on battery" and cancelled
    countdown from its script's reports (at the time the script sent them),
    and the check at which a machine that shut down answered a ping again.
    A machine still answers for a while after it starts shutting down, so it
    counts as back only after it has first been seen silent.

    Closes the incident once it has ended and every machine that shut down is
    back, or a day after it ended.
    """
    now = _now(now)
    current = load_current()
    if not current:
        return
    changed = False
    earliest = current['started'] - REPORT_GRACE_SECONDS

    for ip, name in hosts.items():
        record = (client_statuses or {}).get(ip) or {}
        status = str(record.get('status', ''))
        sent_at = _parse_report_time(record.get('timestamp'))
        fresh = sent_at is not None and sent_at >= earliest
        machine = current['machines'].get(ip)

        def track():
            m = current['machines'].setdefault(ip, {'name': name})
            m['name'] = name
            return m

        if fresh and status == 'shutdown_pending':
            m = track()
            if not m.get('countdown_at') and not m.get('shutdown_at'):
                m['countdown_at'] = sent_at
                seconds = _as_int(record.get('remaining_seconds'))
                _event(current, sent_at, 'countdown', ip=ip, name=name, seconds=seconds)
                changed = True
        elif fresh and status == 'shutting_down':
            m = track()
            if not m.get('shutdown_at'):
                m['shutdown_at'] = sent_at
                _event(current, sent_at, 'shutdown', ip=ip, name=name)
                changed = True
        elif fresh and status == 'on_battery':
            m = track()
            if not m.get('on_battery_at'):
                m['on_battery_at'] = sent_at
                _event(current, sent_at, 'on_battery', ip=ip, name=name)
                changed = True
        elif fresh and status == 'online' and machine:
            if (machine.get('countdown_at') and not machine.get('shutdown_at')
                    and not machine.get('cancelled_at') and sent_at > machine['countdown_at']):
                machine['cancelled_at'] = sent_at
                _event(current, sent_at, 'cancelled', ip=ip, name=name)
                changed = True

        machine = current['machines'].get(ip)
        if machine and _went_off(machine) and not machine.get('back_at'):
            up = reachable.get(ip)
            if up is False and not machine.get('off_seen_at'):
                machine['off_seen_at'] = now
                changed = True
            elif up is True and machine.get('off_seen_at'):
                machine['back_at'] = now
                _event(current, now, 'back', ip=ip, name=name)
                changed = True

    ended = current.get('ended_at')
    if ended:
        waiting = waiting_for(current)
        if not waiting or now - ended >= WAIT_FOR_MACHINES_SECONDS:
            _close(current, now)
            return
    if changed:
        _save_current(current)
