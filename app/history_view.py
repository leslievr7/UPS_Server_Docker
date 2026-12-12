"""Turns the power-cut record (outage_history.py) into what the History page shows.

Kept apart from the template so the wording can be tested, and so the page
never has to work anything out itself. Times are shown in the server's local
time, like the rest of the web GUI.
"""
from datetime import datetime

import outage_history


def duration(seconds):
    """'31 s', '4 min 12 s', '5 h 41 min', '2 d 3 h'."""
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        return f"{seconds} s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {secs} s" if secs else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h" if hours else f"{days} d"


def _local(ts):
    return datetime.fromtimestamp(ts)


def clock(ts):
    return _local(ts).strftime('%H:%M:%S')


def day(ts, now_local=None):
    """'Mon 24 Nov', with the year added when it isn't this year."""
    when = _local(ts)
    text = f"{when:%a} {when.day} {when:%b}"
    if now_local is not None and when.year != now_local.year:
        text += f" {when.year}"
    return text


def _names(names):
    names = list(names)
    if len(names) <= 1:
        return ''.join(names)
    return ', '.join(names[:-1]) + ' and ' + names[-1]


# --- One incident -------------------------------------------------------------

def _ended_word(incident):
    """What the wake-up signal's timing is measured from."""
    if incident.get('back_at'):
        return 'the power came back'
    if incident.get('ups_back_at'):
        return 'the UPS got its power back'
    return 'test mode ended'


def _woken_at(machine):
    """When it was sent a wake-up signal, by the server or from the dashboard."""
    times = [t for t in (machine.get('wol_at'), machine.get('manual_wake_at')) if t]
    return min(times) if times else None


def _timeline(incident):
    items = []
    machines = incident.get('machines') or {}
    ended_at = incident.get('back_at') or incident.get('ups_back_at') or incident.get('test_ended_at')

    def add(ts, icon, tone, text, note=None):
        items.append({'time': clock(ts), 'icon': icon, 'tone': tone, 'text': text, 'note': note})

    for e in sorted(incident.get('events') or [], key=lambda e: e.get('t', 0)):
        t, kind, name = e.get('t', 0), e.get('type'), e.get('name') or e.get('ip')
        m = machines.get(e.get('ip')) or {}
        if kind == 'silence':
            add(t, 'activity', 'muted', 'Every sentinel went silent')
        elif kind == 'silence_ended':
            add(t, 'activity', 'muted', 'A sentinel answered again',
                None if incident.get('kind') == 'test' else "It wasn't a power cut.")
        elif kind == 'declared':
            note = ("Sentinels remained silent." if incident.get('silence_at')
                    and incident['silence_at'] < t else None)
            if incident.get('during_test'):
                note = ((note + ' ') if note else '') + 'Test mode was switched off.'
            add(t, 'unplug', 'danger', 'Power cut declared', note)
        elif kind == 'power_back':
            add(t, 'plug-zap', 'success', 'Power back', 'A sentinel answered again.')
        elif kind == 'test_started':
            schedule = e.get('schedule')
            add(t, 'flask-conical', 'info', 'Test mode started',
                f'By the schedule "{schedule}".' if schedule else 'Switched on by hand.')
        elif kind == 'test_ended':
            add(t, 'flask-conical', 'info', 'Test mode ended')
        elif kind == 'countdown':
            seconds = e.get('seconds')
            add(t, 'timer', 'warning', f'{name} started shutdown countdown',
                f'{duration(seconds)} to go.' if seconds else None)
        elif kind == 'cancelled':
            add(t, 'circle-check', 'success', f'{name} cancelled its shutdown',
                'Before its countdown ended.')
        elif kind == 'shutdown':
            note = "No countdown"
            if m.get('countdown_at'):
                note = f"After a {duration(t - m['countdown_at'])} countdown."
            add(t, 'power-off', 'warning', f'{name} started shutting down', note)
        elif kind == 'on_battery':
            add(t, 'battery-charging', 'muted', f'{name} kept running on battery',
                'Set to keep running.')
        elif kind == 'wol_sent':
            note = (f"{duration(t - ended_at)} after {_ended_word(incident)}."
                    if ended_at and t >= ended_at else None)
            add(t, 'power', 'info', f'WoL sent to {name}', note)
        elif kind == 'no_answer':
            waited = e.get('waited')
            note = (f"Still silent {waited} min after the wake-up signal. " if waited is not None
                    else "Still silent after the wake-up signal. ") + "One more signal was sent."
            add(t, 'triangle-alert', 'warning', f"{name} didn't answer", note)
        elif kind == 'ups_lost':
            add(t, 'battery-warning', 'danger', 'The UPS switched to its battery',
                'Every sentinel was still answering, so the house still had power.')
        elif kind == 'ups_back':
            add(t, 'plug-zap', 'success', 'The UPS has power again',
                'The battery monitor sees it running from the wall.')
        elif kind == 'manual_wake':
            add(t, 'power', 'info', f'{name} woken by hand',
                'It was already answering pings.' if e.get('answering')
                else "From the dashboard's Wake button.")
        elif kind == 'back':
            since = _woken_at(m) or m.get('shutdown_at')
            what = 'the wake-up signal' if _woken_at(m) else 'it started shutting down'
            add(t, 'circle-check', 'success', f'{name} answered again',
                f"~{duration(t - since)} after {what}." if since and t >= since else None)
    return items


def _machine_rows(incident, closed):
    rows = []
    for ip, m in (incident.get('machines') or {}).items():
        name = m.get('name') or ip
        if m.get('shutdown_at'):
            facts = []
            if m.get('countdown_at'):
                facts.append(('Countdown started', clock(m['countdown_at'])))
            facts.append(('Started shutting down', clock(m['shutdown_at'])))
            if m.get('back_at'):
                facts.append(('Answered again', clock(m['back_at'])))
                facts.append(('Off for', '~' + duration(m['back_at'] - m['shutdown_at'])))
            else:
                facts.append(('Answered again', 'Not when this was closed' if closed else 'Not yet'))
            tone = 'warning' if m.get('no_answer_at') or not m.get('back_at') else 'muted'
            rows.append({'name': name, 'label': 'Shut down', 'tone': tone, 'facts': facts})
        elif _woken_at(m):
            # No UPS script: all the server knows is that it was off and woken.
            if m.get('wol_at') and m.get('wol_at') == _woken_at(m):
                facts = [('WoL sent', clock(m['wol_at']))]
            else:
                facts = [('Woken by hand', clock(m['manual_wake_at']))]
            if m.get('back_at'):
                facts.append(('Answered again', clock(m['back_at'])))
            else:
                facts.append(('Answered again', 'Not when this was closed' if closed else 'Not yet'))
            tone = 'warning' if m.get('no_answer_at') or not m.get('back_at') else 'muted'
            rows.append({'name': name, 'label': 'Woken', 'tone': tone, 'facts': facts})
        elif m.get('cancelled_at'):
            rows.append({'name': name, 'label': 'Shutdown cancelled', 'tone': 'success', 'facts': [
                ('Countdown started', clock(m['countdown_at'])),
                ('Cancelled', clock(m['cancelled_at'])),
            ]})
        elif m.get('countdown_at'):
            rows.append({'name': name, 'label': 'Counting down', 'tone': 'warning', 'facts': [
                ('Countdown started', clock(m['countdown_at'])),
            ]})
        elif m.get('on_battery_at'):
            rows.append({'name': name, 'label': 'Kept running', 'tone': 'muted', 'facts': []})
        elif m.get('already_on_at'):
            rows.append({'name': name, 'label': 'Already on', 'tone': 'muted', 'facts': [
                ('Wake pressed', clock(m['already_on_at'])),
            ]})
    order = {'Shut down': 0, 'Woken': 1, 'Counting down': 2, 'Shutdown cancelled': 3,
             'Kept running': 4, 'Already on': 5}
    rows.sort(key=lambda r: order.get(r['label'], 9))
    return rows


def _summary(incident, closed):
    machines = list((incident.get('machines') or {}).values())
    off = [m for m in machines if m.get('shutdown_at')]
    back = [m for m in off if m.get('back_at')]
    woken = [m for m in machines if _woken_at(m) and not m.get('shutdown_at')]
    missing = [m for m in off + woken if not m.get('back_at')]
    late = [m for m in back + woken if m.get('back_at') and m.get('no_answer_at')]
    cancelled = [m for m in machines if m.get('cancelled_at') and not m.get('shutdown_at')]
    kept = [m for m in machines if m.get('on_battery_at') and not m.get('countdown_at')
            and not m.get('shutdown_at')]

    parts = []
    for m in back:
        parts.append(f"{m['name']} was off for ~{duration(m['back_at'] - m['shutdown_at'])}.")
    for m in woken:
        if m.get('back_at'):
            parts.append(f"{m['name']} was woken and answered ~{duration(m['back_at'] - _woken_at(m))} later.")
    for m in missing:
        what = 'shut down' if m.get('shutdown_at') else 'was woken'
        parts.append(f"{m['name']} {what} and {'was still off when this was closed' if closed else 'hasn’t answered yet'}.")
    if cancelled:
        parts.append(f"{_names(m['name'] for m in cancelled)} cancelled "
                     f"{'its' if len(cancelled) == 1 else 'their'} shutdown.")
    if kept:
        parts.append(f"{_names(m['name'] for m in kept)} kept running.")
    if not off and not cancelled and not woken:
        parts.append('No machine shut down.' if closed else 'No machine has shut down so far.')

    if missing and closed:
        outcome = (f"{missing[0]['name']} didn't come back", 'danger', 'circle-x')
    elif late:
        outcome = (f"{late[0]['name']} woke late", 'warning', 'triangle-alert')
    elif (off or woken) and not missing:
        outcome = ('All back up', 'success', 'circle-check')
    elif not off:
        outcome = ('Nothing shut down', 'muted', None)
    else:
        outcome = None
    return ' '.join(parts), outcome


def _ups_note(in_progress):
    """Why this looks like the UPS's own supply, and what to check."""
    if in_progress:
        return ("The sentinels are still answering, so the house has power. "
                "Check the UPS's plug, socket and breaker.")
    return ("The sentinels kept answering, so the house had power. "
            "The likely cause was the UPS's plug, socket or breaker.")


def _build_wake(incident, now, in_progress):
    """A Wake press on the dashboard outside any power cut: one line."""
    machines = [m for m in (incident.get('machines') or {}).values()]
    pressed = [m for m in machines if m.get('manual_wake_at')]
    already = [m for m in machines if m.get('already_on_at') and not m.get('manual_wake_at')]
    answered = [m for m in pressed if m.get('back_at')]
    silent = [m for m in pressed if not m.get('back_at')]
    start = incident.get('started')

    parts = []
    for m in answered:
        parts.append(f"{m['name']} answered ~{duration(m['back_at'] - m['manual_wake_at'])} "
                     "after the wake-up signal.")
    for m in already:
        parts.append(f"{m['name']} was already answering pings.")
    for m in silent:
        if in_progress:
            parts.append(f"{m['name']} hasn’t answered yet.")
        else:
            parts.append(f"{m['name']} hadn’t answered by {clock(incident.get('closed_at') or now)}.")

    if in_progress:
        length, unit = duration(now - start), 'waiting so far'
        outcome = (f"Waiting for {_names(m['name'] for m in silent)}", 'info', 'loader-circle')
    elif silent:
        length, unit = duration((incident.get('closed_at') or now) - start), 'without an answer'
        outcome = (f"{silent[0]['name']} didn't answer", 'warning', 'triangle-alert')
    elif answered:
        length = '~' + duration(max(m['back_at'] for m in answered) - start)
        unit = 'to answer'
        outcome = ('Answered', 'success', 'circle-check')
    else:
        length, unit = None, None
        outcome = ('Already on', 'muted', None)

    names = [m['name'] for m in pressed + already]
    return {
        'title': f"{_names(names) or 'A machine'} woken by hand",
        'start': start,
        'length': length,
        'length_unit': unit,
        'outcome': outcome,
        'summary': ' '.join(parts),
    }


def build_incident(incident, now, now_local=None, in_progress=False):
    kind = incident.get('kind')
    closed = not in_progress
    start = incident.get('silence_at') or incident.get('declared_at') or incident.get('test_started_at') \
        or incident.get('started')
    if kind == 'wake':
        wake = _build_wake(incident, now, in_progress)
        start = wake['start']
        return {
            'id': incident.get('id'),
            'kind': 'wake',
            'group': 'other',
            'expandable': False,
            'title': wake['title'],
            'day': day(start, now_local),
            'time': _local(start).strftime('%H:%M'),
            'month': _local(start).strftime('%B %Y'),
            'subtitle': None,
            'length': wake['length'],
            'length_unit': wake['length_unit'],
            'outcome': wake['outcome'],
            'summary': wake['summary'],
            'timeline': [],
            'machines': [],
            'in_progress': in_progress,
        }
    if kind == 'test':
        start = incident.get('test_started_at') or start
        end = incident.get('test_ended_at')
        title, unit = 'Test run', 'test mode on'
    elif kind == 'ups_power':
        start = incident.get('ups_lost_at') or start
        end = incident.get('ups_back_at')
        title, unit = 'UPS lost power', 'on battery'
        if incident.get('during_test'):
            title = 'UPS lost power during a test run'
    elif kind == 'blip':
        end = incident.get('ended_at')
        title, unit = 'Brief silence', 'silent'
    elif kind == 'silence':
        end = None
        title, unit = 'Sentinels silent', 'silent'
    else:
        end = incident.get('back_at')
        title, unit = 'Power cut', 'without power'
        if kind == 'cut' and incident.get('during_test'):
            title = 'Power cut during a test run'

    length = duration((end or now) - start)
    if not end:
        unit += ' so far'
    elif kind in ('cut', 'blip'):
        length = '~' + length  # measured by the sentinel pings, every 10 s

    if kind == 'blip':
        summary = 'Every sentinel went silent, then one answered again before it counted as a power cut.'
        outcome = ('Not a power cut', 'muted', None)
    else:
        summary, outcome = _summary(incident, closed)
        if kind == 'ups_power':
            summary = _ups_note(in_progress and not end) + ' ' + summary

    if in_progress:
        if kind in ('cut', 'silence') and not incident.get('back_at'):
            outcome = ('Power is out' if kind == 'cut' else 'Checking', 'danger' if kind == 'cut' else 'warning', None)
        elif kind == 'test' and not incident.get('test_ended_at'):
            outcome = ('Test mode is on', 'info', None)
        elif kind == 'ups_power' and not end:
            outcome = ('UPS on battery', 'danger', None)
        else:
            waiting = [m.get('name') or '?' for m in outage_history.waiting_for(incident)]
            outcome = (f"Waiting for {_names(waiting)}" if waiting else 'Finishing', 'info', 'loader-circle')

    schedule = incident.get('schedule')
    shown_kind = 'cut' if kind == 'silence' else kind
    return {
        'id': incident.get('id'),
        'kind': shown_kind,
        # Which filter button shows it.
        'group': {'cut': 'cut', 'ups_power': 'cut', 'test': 'test'}.get(shown_kind, 'other'),
        'expandable': kind != 'blip',
        'title': title,
        'day': day(start, now_local),
        'time': _local(start).strftime('%H:%M'),
        'month': _local(start).strftime('%B %Y'),
        'subtitle': f'Schedule "{schedule}"' if kind == 'test' and schedule else None,
        'length': length,
        'length_unit': unit,
        'outcome': outcome,
        'summary': summary,
        'timeline': [] if kind == 'blip' else _timeline(incident),
        'machines': [] if kind == 'blip' else _machine_rows(incident, closed),
        'in_progress': in_progress,
    }


# --- The page ---------------------------------------------------------------------

def renamed(incident, names):
    """A copy of the incident using each machine's name today.

    The record keeps the name a machine had at the time; machines are known by
    their address, so one renamed since is shown by its new name. A machine
    that's gone from Settings, or changed address, keeps its old name.
    """
    if not incident or not names:
        return incident
    copy = dict(incident)
    copy['machines'] = {ip: dict(m, name=names[ip]) if ip in names else m
                        for ip, m in (incident.get('machines') or {}).items()}
    copy['events'] = [dict(e, name=names[e['ip']]) if e.get('ip') in names else e
                      for e in incident.get('events') or []]
    return copy


def build_history(history, current, now=None, now_local=None, names=None):
    """Everything history.html needs: incidents grouped by month, newest first.

    names: {ip: name} for the machines in Settings now (see renamed()).
    """
    now = int(now if now is not None else datetime.now().timestamp())
    now_local = now_local or datetime.now()

    entries = []
    if current:
        entries.append(build_incident(renamed(current, names), now, now_local, in_progress=True))
    for incident in reversed(history.get('incidents') or []):
        entries.append(build_incident(renamed(incident, names), now, now_local))

    # The newest power cut or test run starts open; one-line entries have nothing to open.
    for entry in entries:
        if entry['expandable']:
            entry['open'] = True
            break

    months = []
    for entry in entries:
        if not months or months[-1]['name'] != entry['month']:
            months.append({'name': entry['month'], 'entries': []})
        months[-1]['entries'].append(entry)

    since = history.get('since')
    since_local = _local(since) if since else None
    return {
        'months': months,
        'count': len(entries),
        'counts': {
            'cut': sum(1 for e in entries if e['group'] == 'cut'),
            'test': sum(1 for e in entries if e['group'] == 'test'),
        },
        # "9 December 2026": the day the power manager first ran with this record.
        'since': f"{since_local.day} {since_local:%B %Y}" if since_local else None,
    }


def last_power_cut(history, current, now=None, now_local=None):
    """One line for the dashboard about the most recent power cut, or None.

    A time the UPS alone lost power counts too, worded as such.
    """
    now = int(now if now is not None else datetime.now().timestamp())
    candidates = list(reversed(history.get('incidents') or []))
    if current and current.get('kind') == 'cut':
        if not current.get('back_at'):
            return None  # still out: the dashboard's banner already says so
        candidates.insert(0, current)  # power is back; machines may still be starting
    if current and current.get('kind') == 'ups_power':
        if not current.get('ups_back_at'):
            return None  # still on battery: the alert already went out
        candidates.insert(0, current)
    for incident in candidates:
        if incident.get('kind') in ('cut', 'ups_power'):
            entry = build_incident(incident, now, now_local)
            label = 'Last power cut' if incident['kind'] == 'cut' else 'UPS last lost power'
            return f"{label}: {entry['day']}, {entry['length']}"
    return None
