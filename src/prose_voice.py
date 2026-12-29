#!/usr/bin/env python3
"""Local prose-only speech for Claude Code. No third-party dependencies."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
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


def send_stop():
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.5)
            client.connect(str(state_dir() / 'playback.sock'))
            client.sendall(b'stop')
    except OSError:
        pass


def voices():
    try:
        result = subprocess.run([SAY, '-v', '?'], capture_output=True, text=True, timeout=5, check=True)
        return [m.group(1).rstrip() for line in result.stdout.splitlines() if (m := re.match(r'^(.*?)\s+[a-z]{2}_[A-Z]{2}\s+#', line))]
    except (OSError, subprocess.SubprocessError):
        return []


def play(text, generation):
    directory = state_dir()
    # Each worker stops the current owner before waiting for exclusive ownership.
    send_stop()
    with open(directory / 'playback.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settings = config()
        try:
            current = (directory / 'generation').read_text()
        except OSError:
            return
        if current != generation or settings.get('enabled', True) is False or not text:
            return
        path = directory / 'playback.sock'
        try:
            path.unlink(missing_ok=True)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path))
            os.chmod(path, 0o600)
            server.listen(1)
            server.settimeout(0.2)
            available = voices()
            requested = settings.get('voice', '')
            chosen = requested if requested in available else ('Samantha' if 'Samantha' in available else '')
            rate = settings.get('rate', 190)
            if not isinstance(rate, int) or not 80 <= rate <= 400:
                rate = 190
            args = [SAY, '-r', str(rate)] + (['-v', chosen] if chosen else [])
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            done = threading.Event()
            def listen():
                while not done.is_set():
                    try:
                        conn, _ = server.accept()
                        with conn:
                            conn.settimeout(0.5)
                            if conn.recv(16) == b'stop' and proc.poll() is None:
                                proc.terminate()
                    except (OSError, socket.timeout):
                        pass
            thread = threading.Thread(target=listen, daemon=True)
            thread.start()
            try:
                proc.communicate(text.encode('utf-8'))
            except BrokenPipeError:
                proc.wait()
            finally:
                done.set()
                thread.join(timeout=1)
                server.close()
        except OSError:
            pass
        finally:
            path.unlink(missing_ok=True)


def hook():
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict) or event.get('stop_hook_active') is True:
            return
        text = extract(event.get('last_assistant_message'))
        if not text or config().get('enabled', True) is False:
            return
        generation = next_generation()
        send_stop()
        worker = subprocess.Popen([sys.executable, os.path.abspath(__file__), '_play', generation], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        worker.stdin.write(text.encode('utf-8'))
        worker.stdin.close()
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass


def main():
    parser = argparse.ArgumentParser(description='Control local prose speech')
    parser.add_argument('action', choices=['hook', '_play', 'on', 'off', 'stop', 'voice', 'rate', 'status', 'voices'])
    parser.add_argument('value', nargs='?')
    args = parser.parse_args()
    if args.action == 'hook':
        hook(); return
    if args.action == '_play':
        play(sys.stdin.read(MAX_CHARS), args.value); return
    if args.action == 'stop':
        next_generation(); send_stop(); return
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
        print(json.dumps({'enabled': data.get('enabled', True), 'voice': data.get('voice', 'Samantha if installed, otherwise macOS default'), 'rate': data.get('rate', 190)}, indent=2))


if __name__ == '__main__':
    main()
