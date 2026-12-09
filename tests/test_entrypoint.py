"""entrypoint.sh must survive a container restart.

A restarted container keeps its files but not its processes, so old pid files
name process numbers the new run may have reused. rsyslogd then refused to
start, and with `set -e` that stopped the whole container (web UI, API and
power checks) until Docker restarted it again.
"""
import os
import re
import subprocess

ENTRYPOINT = os.path.join(os.path.dirname(__file__), '..', 'entrypoint.sh')


def read():
    with open(ENTRYPOINT) as f:
        return f.read()


def code_lines():
    return [line.strip() for line in read().splitlines()
            if line.strip() and not line.strip().startswith('#')]


def first_index(lines, pattern):
    return next(i for i, line in enumerate(lines) if re.search(pattern, line))


def test_valid_bash():
    subprocess.run(['bash', '-n', ENTRYPOINT], check=True)


def test_old_pid_files_cleared_before_anything_starts():
    lines = code_lines()
    clear = first_index(lines, r'^rm -f .*/run/rsyslogd\.pid')
    for pid_file in ('/run/rsyslogd.pid', '/run/crond.pid', '/run/nut/*.pid'):
        assert pid_file in lines[clear]
    for daemon in (r'^upsdrvctl', r'^upsd ', r'^(if ! )?rsyslogd\b', r'^cron$', r'^gunicorn', r'^exec gunicorn'):
        assert clear < first_index(lines, daemon), daemon


def test_only_pid_files_are_removed_from_the_state_folder():
    # /var/run/nut also holds power_state.json and friends, which must survive.
    for line in code_lines():
        if line.startswith('rm ') and '/nut' in line:
            assert all(arg.endswith('.pid') for arg in line.split() if '/nut' in arg)


def test_rsyslog_failure_does_not_stop_the_container():
    lines = code_lines()
    start = first_index(lines, r'^(if ! )?rsyslogd\b')
    assert lines[start] == 'if ! rsyslogd; then', lines[start]
