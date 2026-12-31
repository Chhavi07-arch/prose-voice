#!/usr/bin/env python3
"""Local prose-only speech for Claude Code. No third-party dependencies."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import tempfile
import uuid

STATE = Path(os.environ.get('PROSE_VOICE_HOME', Path.home() / '.prose-voice'))
SAY = '/usr/bin/say'
MAX_CHARS = 12000


def state_dir():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    return STATE


def config():
    try:
        data = json.loads((state_dir() / 'config.json').read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(data):
    import tempfile
    directory = state_dir()
    fd, name = tempfile.mkstemp(dir=directory, prefix='.config-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f)
        os.replace(name, directory / 'config.json')
    finally:
        if os.path.exists(name):
            os.unlink(name)


COMMAND = re.compile(r'^(?:\$\s|%\s|❯\s|>\s*(?:git|npm|python|cd|ls)\b|(?:sudo|git|npm|npx|pnpm|yarn|pip|pip3|python[0-9.]*|node|ruby|bundle|brew|curl|wget|chmod|chown|rm|mv|cp|mkdir|touch|cd|ls|cat|echo|export|source|docker|kubectl|cargo|make|pytest|ssh|scp|kill|pkill|open|say|claude|defaults|launchctl|swift|xcodebuild|apt|uv|go)\b(?:\s|$)|(?:[A-Za-z_][\w]*=\S+\s+)|(?:\./|/usr/|~/))')
CODE = re.compile(r'^(?:[{}\[\];]|(?:def|class|import|from|const|let|var|function|return|if|for|while)\s+\S|(?:[\w.]+\s*\([^)]*\)\s*[:;{]?)$|[\w.]+\s*=\s*[^=])')


def extract(text):
    if not isinstance(text, str):
        return ''
    lines, fence = [], None
    for raw in text.splitlines():
        marker = re.match(r'^\s{0,3}(`{3,}|~{3,})', raw)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = (token[0], len(token))
            elif token[0] == fence[0] and len(token) >= fence[1]:
                fence = None
            continue
        if fence or raw.startswith(('    ', '\t')):
            continue
        line = raw.strip()
        if not line or COMMAND.match(line) or CODE.match(line):
            continue
        line = re.sub(r'^(?:#{1,6}\s+|>\s+|[-*+]\s+|\d+[.)]\s+)', '', line)
        if COMMAND.match(line) or CODE.match(line):
            continue
        line = re.sub(r'\[\[.*?\]\]', '', line)
        line = re.sub(r'\[\[.*?\]\]', '', line)
        line = re.sub(r'(`+).*?\1', '', line)
        line = re.sub(r'!?\[([^]]*)\]\((?:[^()]|\([^()]*\))*\)', r'\1', line)
        line = re.sub(r'https?://\S+|\bwww\.\S+', '', line)
        line = re.sub(r'<[^>]+>', '', line)
        line = re.sub(r'[*_~]+', '', line).replace('|', ', ')
        line = re.sub(r'\s+', ' ', line).strip(' ,:-')
        if line and re.search(r'[^\W\d_]', line, re.UNICODE) and not re.fullmatch(r'[-:=, ]+', line):
            lines.append(line)
    return '\n'.join(lines)[:MAX_CHARS].strip()


def next_generation():
    directory = state_dir()
    with open(directory / "generation.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        token = uuid.uuid4().hex
        (directory / "generation").write_text(token)
        return token


def send_control(command):
    """Send stop, pause or resume to the worker that currently owns playback."""
    if command not in ('stop', 'pause', 'resume'):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.5)
            client.connect(str(state_dir() / 'playback.sock'))
            client.sendall(command.encode('ascii'))
        return True
    except OSError:
        return False


def send_stop():
    send_control('stop')


def voices():
    try:
        result = subprocess.run([SAY, '-v', '?'], capture_output=True, text=True, timeout=5, check=True)
        return [m.group(1).rstrip() for line in result.stdout.splitlines() if (m := re.match(r'^(.*?)\s+[a-z]{2}_[A-Z]{2}\s+#', line))]
    except (OSError, subprocess.SubprocessError):
        return []


def diagnostic(code):
    # Fixed codes only: never persist response text, exception messages or paths.
    allowed = {'hook_received', 'skipped', 'disabled', 'worker_started',
               'queued', 'playing', 'paused', 'completed', 'cancelled', 'backend_failed',
               'worker_failed', 'invalid_event'}
    if code not in allowed:
        return
    try:
        fd, name = tempfile.mkstemp(dir=state_dir(), prefix='.status-')
        with os.fdopen(fd, 'w') as f:
            json.dump({'event': code}, f)
        os.replace(name, state_dir() / 'status.json')
    except OSError:
        pass


def current_generation():
    try:
        return (state_dir() / 'generation').read_text()
    except OSError:
        return ''


def play(text, generation):
    directory = state_dir()
    ticket_path = None
    ticket = None
    server = None
    path = directory / 'playback.sock'
    try:
        # Tickets contain no text. The held advisory lock marks a live worker;
        # a later worker can safely remove tickets from crashed workers.
        with open(directory / 'queue.lock', 'a') as queue_lock:
            fcntl.flock(queue_lock, fcntl.LOCK_EX)
            ticket_path = directory / ('ticket-' + str(time.time_ns()).zfill(20) + '-' + uuid.uuid4().hex)
            ticket = open(ticket_path, 'x')
            fcntl.flock(ticket, fcntl.LOCK_EX)
        diagnostic('queued')
        while True:
            if current_generation() != generation or config().get('enabled', True) is False:
                diagnostic('cancelled'); return
            with open(directory / 'queue.lock', 'a') as queue_lock:
                fcntl.flock(queue_lock, fcntl.LOCK_EX)
                first = True
                for other in sorted(directory.glob('ticket-*')):
                    if other == ticket_path:
                        break
                    try:
                        with open(other, 'r') as probe:
                            try:
                                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                first = False
                                break
                            other.unlink(missing_ok=True)
                    except FileNotFoundError:
                        pass
                if first:
                    break
            time.sleep(0.05)
        # Serialize socket ownership, including teardown, before the next ticket.
        if current_generation() != generation or config().get('enabled', True) is False:
            diagnostic('cancelled'); return
        path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, 0o600)
        server.listen(1)
        server.settimeout(0.2)
        available = voices()
        settings = config()
        requested = settings.get('voice', '')
        chosen = requested if requested in available else ('Samantha' if 'Samantha' in available else '')
        rate = settings.get('rate', 190)
        if not isinstance(rate, int) or not 80 <= rate <= 400:
            rate = 190
        if current_generation() != generation or settings.get('enabled', True) is False:
            diagnostic('cancelled'); return
        args = [SAY, '-r', str(rate)] + (['-v', chosen] if chosen else [])
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        done = threading.Event()
        cancelled = threading.Event()
        paused = threading.Event()
        def listen():
            while not done.is_set():
                try:
                    conn, _ = server.accept()
                    with conn:
                        conn.settimeout(0.5)
                        command = conn.recv(16)
                        if proc.poll() is not None:
                            pass
                        elif command == b'stop':
                            cancelled.set()
                            if paused.is_set():
                                proc.send_signal(signal.SIGCONT)
                            proc.terminate()
                        elif command == b'pause' and not paused.is_set():
                            # Only this worker's own say child is ever signalled.
                            proc.send_signal(signal.SIGSTOP)
                            paused.set()
                            diagnostic('paused')
                        elif command == b'resume' and paused.is_set():
                            proc.send_signal(signal.SIGCONT)
                            paused.clear()
                            diagnostic('playing')
                except (OSError, socket.timeout):
                    pass
                # Covers stop arriving between the last check and socket setup.
                if current_generation() != generation and proc.poll() is None:
                    cancelled.set()
                    if paused.is_set():
                        proc.send_signal(signal.SIGCONT)
                    proc.terminate()
        thread = threading.Thread(target=listen, daemon=True)
        thread.start()
        diagnostic('playing')
        try:
            proc.communicate(text.encode('utf-8'))
        finally:
            done.set()
            thread.join(timeout=1)
        diagnostic('cancelled' if cancelled.is_set() else ('completed' if proc.returncode == 0 else 'backend_failed'))
    except (OSError, subprocess.SubprocessError):
        diagnostic('backend_failed')
    finally:
        if server is not None:
            server.close()
            path.unlink(missing_ok=True)
        if ticket is not None:
            with open(directory / 'queue.lock', 'a') as queue_lock:
                fcntl.flock(queue_lock, fcntl.LOCK_EX)
                ticket_path.unlink(missing_ok=True)
                ticket.close()


def start_worker(text):
    """Queue already-filtered text in a detached worker. Text travels over stdin only."""
    generation = current_generation()
    worker = subprocess.Popen([sys.executable, os.path.abspath(__file__), '_play', generation], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    worker.stdin.write(text.encode('utf-8'))
    worker.stdin.close()
    diagnostic('worker_started')


def hook():
    try:
        event = json.load(sys.stdin)
        diagnostic('hook_received')
        if not isinstance(event, dict) or event.get('stop_hook_active') is True:
            diagnostic('skipped'); return
        text = extract(event.get('last_assistant_message'))
        if not text:
            diagnostic('skipped'); return
        if config().get('enabled', True) is False:
            diagnostic('disabled'); return
        start_worker(text)
    except (ValueError, TypeError):
        diagnostic('invalid_event')
    except (OSError, subprocess.SubprocessError):
        diagnostic('worker_failed')


def speak(text):
    """Speak arbitrary text through the same filter and queue. Ignores the on/off switch
    because it is an explicit user action; stop still cancels it."""
    filtered = extract(text)
    if not filtered:
        diagnostic('skipped'); return False
    try:
        start_worker(filtered)
        return True
    except (OSError, subprocess.SubprocessError):
        diagnostic('worker_failed'); return False


def clipboard_text():
    try:
        result = subprocess.run(['/usr/bin/pbpaste'], capture_output=True, timeout=5, check=False)
        return result.stdout.decode('utf-8', errors='replace')[:MAX_CHARS]
    except (OSError, subprocess.SubprocessError):
        return ''


def speak_clipboard():
    return speak(clipboard_text())


def read_status():
    data = config()
    try:
        last_event = json.loads((state_dir() / 'status.json').read_text()).get('event', 'none')
    except (OSError, ValueError, AttributeError):
        last_event = 'none'
    return {'enabled': data.get('enabled', True), 'voice': data.get('voice', 'Samantha if installed, otherwise macOS default'),
            'rate': data.get('rate', 190), 'last_event': last_event}


def main():
    parser = argparse.ArgumentParser(description='Control local prose speech')
    parser.add_argument('action', choices=['hook', '_play', 'on', 'off', 'stop', 'pause', 'resume', 'speak-clipboard', 'controller', 'voice', 'rate', 'status', 'voices'])
    parser.add_argument('value', nargs='?')
    args = parser.parse_args()
    if args.action == 'hook':
        hook(); return
    if args.action == '_play':
        play(sys.stdin.read(MAX_CHARS), args.value); return
    if args.action == 'stop':
        next_generation(); send_stop(); return
    if args.action in ('pause', 'resume'):
        send_control(args.action); return
    if args.action == 'speak-clipboard':
        sys.exit(0 if speak_clipboard() else 1)
    if args.action == 'controller':
        import runpy
        runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'controller.py'), run_name='__main__'); return
    if args.action == 'voices':
        print('\n'.join(voices())); return
    data = config()
    if args.action in ('on', 'off'):
        data['enabled'] = args.action == 'on'
        save_config(data)
        if args.action == 'off': next_generation(); send_stop()
    elif args.action == 'voice':
        if not args.value or args.value not in voices():
            parser.error('provide an installed voice name (see voices)')
        data['voice'] = args.value; save_config(data)
    elif args.action == 'rate':
        try: value = int(args.value or '')
        except ValueError: parser.error('rate must be an integer from 80 to 400')
        if not 80 <= value <= 400: parser.error('rate must be from 80 to 400')
        data['rate'] = value; save_config(data)
    else:
        print(json.dumps(read_status(), indent=2))


if __name__ == '__main__':
    main()
