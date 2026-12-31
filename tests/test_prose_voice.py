import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('pv', Path(__file__).resolve().parents[1] / 'src/prose_voice.py')
pv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pv)

class ExtractionTests(unittest.TestCase):
    def test_fences_and_prose(self):
        self.assertEqual(pv.extract('Intro here.\n```python\nprint(1)\n```\nDone.'), 'Intro here.\nDone.')
        self.assertEqual(pv.extract('~~~\nsecret\n~~~\nEnd'), 'End')
    def test_indented_inline_commands(self):
        result = pv.extract('    print(1)\nRun `npm test` now.\n$ git status\nnpm install\n- git status\nUseful words.')
        self.assertEqual(result, 'Run now.\nUseful words.')
    def test_markdown_unicode(self):
        result = pv.extract('# Hello 世界\n- Next item\nSee [docs](https://example.com) https://example.com\n| One | Two |')
        self.assertIn('Hello 世界', result); self.assertIn('Next item', result); self.assertNotIn('https', result)
    def test_empty_and_long(self):
        self.assertEqual(pv.extract(None), '')
        self.assertLessEqual(len(pv.extract('word ' * 10000)), pv.MAX_CHARS)
    def test_code_lookalikes(self):
        self.assertEqual(pv.extract('const x = 1;\npython app.py\nPython is a language.'), 'Python is a language.')

class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.old = pv.STATE; pv.STATE = Path(self.tmp.name); self.addCleanup(setattr, pv, 'STATE', self.old)
    def test_config(self):
        pv.save_config({'enabled': False}); self.assertFalse(pv.config()['enabled'])
    def test_stale_worker_does_not_play(self):
        first = pv.next_generation(); pv.next_generation()
        with mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.play('hello', first); popen.assert_not_called()
    def test_hook_malformed_silent(self):
        with mock.patch('sys.stdin', io.StringIO('{bad')), mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.hook(); popen.assert_not_called()
    def test_hook_empty_silent(self):
        with mock.patch('sys.stdin', io.StringIO(json.dumps({'last_assistant_message':'```\ncode\n```'}))), mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.hook(); popen.assert_not_called()
    def test_hook_actual_stop_payload_uses_private_stdin(self):
        text = 'Private response with a unique marker.'
        event = {'session_id': 'session-one', 'transcript_path': '/private/transcript.jsonl',
                 'cwd': '/private/project', 'hook_event_name': 'Stop',
                 'stop_hook_active': False, 'last_assistant_message': text}
        worker = mock.MagicMock()
        with mock.patch('sys.stdin', io.StringIO(json.dumps(event))), \
             mock.patch.object(pv.subprocess, 'Popen', return_value=worker) as popen:
            pv.hook()
        popen.assert_called_once()
        args, kwargs = popen.call_args
        self.assertNotIn(text, repr(args))
        self.assertNotIn(text, repr(kwargs))
        worker.stdin.write.assert_called_once_with(text.encode('utf-8'))
        worker.stdin.close.assert_called_once()

    def test_hook_ignores_recursive_stop(self):
        event = {'stop_hook_active': True, 'last_assistant_message': 'Do not narrate this.'}
        with mock.patch('sys.stdin', io.StringIO(json.dumps(event))), \
             mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.hook()
        popen.assert_not_called()

    def test_hook_disabled_does_not_spawn(self):
        pv.save_config({'enabled': False})
        with mock.patch('sys.stdin', io.StringIO(json.dumps({'last_assistant_message': 'Hello.'}))), \
             mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.hook()
        popen.assert_not_called()

    def test_hook_worker_start_failure_does_not_escape(self):
        with mock.patch('sys.stdin', io.StringIO(json.dumps({'last_assistant_message': 'Hello.'}))), \
             mock.patch.object(pv.subprocess, 'Popen', side_effect=OSError('backend unavailable')):
            pv.hook()

    def test_missing_voices(self):
        with mock.patch.object(pv.subprocess, 'run', side_effect=FileNotFoundError): self.assertEqual(pv.voices(), [])
    def test_two_workers_play_serially_without_interrupting(self):
        started = threading.Event()
        release = threading.Event()
        received = []
        processes = []

        class FakeProcess:
            def __init__(self):
                self.terminated = False
                self.returncode = 0
                processes.append(self)
            def poll(self):
                return None
            def terminate(self):
                self.terminated = True
                release.set()
            def communicate(self, data):
                received.append(data.decode())
                if len(received) == 1:
                    started.set()
                    if not release.wait(3):
                        raise RuntimeError('first playback was not released')
            def wait(self):
                return 0

        generation = pv.next_generation()
        with mock.patch.object(pv, 'voices', return_value=[]), \
             mock.patch.object(pv.subprocess, 'Popen', side_effect=lambda *a, **kw: FakeProcess()):
            first = threading.Thread(target=pv.play, args=('First private response.', generation))
            second = threading.Thread(target=pv.play, args=('Second private response.', generation))
            first.start()
            try:
                self.assertTrue(started.wait(3), 'first playback did not start')
                second.start()
                time.sleep(0.3)
                self.assertEqual(received, ['First private response.'])
                self.assertFalse(processes[0].terminated)
            finally:
                release.set()
                first.join(5)
                if second.ident is not None:
                    second.join(5)
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
        self.assertEqual(received, ['First private response.', 'Second private response.'])
        self.assertTrue(all(not proc.terminated for proc in processes))
        for path in pv.STATE.rglob('*'):
            if path.is_file():
                contents = path.read_bytes()
                self.assertNotIn(b'private response', contents)

    def test_backend_start_failure_is_reported_without_text(self):
        with mock.patch.object(pv, 'voices', return_value=[]), \
             mock.patch.object(pv.subprocess, 'Popen', side_effect=OSError('secret backend detail')):
            pv.play('Private backend text.', pv.current_generation())
        status = (pv.STATE / 'status.json').read_text()
        self.assertEqual(json.loads(status)['event'], 'backend_failed')
        self.assertNotIn('secret', status)
        self.assertNotIn('Private', status)
        self.assertFalse(list(pv.STATE.glob('ticket-*')))

    def test_active_playback_stop_terminates_backend(self):
        started = threading.Event()
        terminated = threading.Event()
        class FakeProcess:
            returncode = None
            def poll(self):
                return self.returncode
            def communicate(self, data):
                started.set()
                if not terminated.wait(3):
                    raise RuntimeError('playback was not cancelled')
            def terminate(self):
                self.returncode = -15
                terminated.set()
        with mock.patch.object(pv, 'voices', return_value=[]), \
             mock.patch.object(pv.subprocess, 'Popen', return_value=FakeProcess()):
            worker = threading.Thread(target=pv.play, args=('Private.', pv.current_generation()))
            worker.start()
            try:
                self.assertTrue(started.wait(3))
                with mock.patch('sys.argv', ['prose_voice.py', 'stop']):
                    pv.main()
                self.assertTrue(terminated.wait(3))
            finally:
                terminated.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(json.loads((pv.STATE / 'status.json').read_text())['event'], 'cancelled')

    def test_stop_invalidates_queued_work(self):
        token = pv.next_generation()
        with mock.patch('sys.argv', ['prose_voice.py', 'stop']), \
             mock.patch.object(pv, 'send_stop') as send_stop:
            pv.main()
        send_stop.assert_called_once()
        with mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.play('Should not play.', token)
        popen.assert_not_called()

    def test_off_invalidates_queued_work_and_disables(self):
        token = pv.next_generation()
        with mock.patch('sys.argv', ['prose_voice.py', 'off']), \
             mock.patch.object(pv, 'send_stop') as send_stop:
            pv.main()
        self.assertFalse(pv.config()['enabled'])
        send_stop.assert_called_once()
        with mock.patch.object(pv.subprocess, 'Popen') as popen:
            pv.play('Should not play.', token)
        popen.assert_not_called()

    def test_stop_does_not_signal_processes(self):
        with mock.patch.object(pv.os, 'kill', create=True) as kill:
            pv.send_stop(); kill.assert_not_called()

    def test_pause_and_resume_signal_only_own_child(self):
        import signal
        started = threading.Event(); finished = threading.Event(); signals = []
        class FakeProcess:
            returncode = None
            def poll(self): return self.returncode
            def send_signal(self, sig): signals.append(sig)
            def terminate(self): self.returncode = -15; finished.set()
            def communicate(self, data):
                started.set()
                if not finished.wait(5): raise RuntimeError('not finished')
                self.returncode = self.returncode if self.returncode is not None else 0
        with mock.patch.object(pv, 'voices', return_value=[]), \
             mock.patch.object(pv.subprocess, 'Popen', return_value=FakeProcess()):
            worker = threading.Thread(target=pv.play, args=('Private.', pv.current_generation()))
            worker.start()
            try:
                self.assertTrue(started.wait(3))
                deadline = time.time() + 3
                while not (pv.STATE / 'playback.sock').exists() and time.time() < deadline: time.sleep(0.02)
                self.assertTrue(pv.send_control('pause'))
                deadline = time.time() + 3
                while time.time() < deadline and json.loads((pv.STATE / 'status.json').read_text())['event'] != 'paused': time.sleep(0.02)
                self.assertEqual(json.loads((pv.STATE / 'status.json').read_text())['event'], 'paused')
                self.assertTrue(pv.send_control('resume'))
                deadline = time.time() + 3
                while time.time() < deadline and json.loads((pv.STATE / 'status.json').read_text())['event'] != 'playing': time.sleep(0.02)
                self.assertEqual(json.loads((pv.STATE / 'status.json').read_text())['event'], 'playing')
                self.assertEqual(signals, [signal.SIGSTOP, signal.SIGCONT])
            finally:
                finished.set(); worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(pv.send_control('bogus'))

    def test_speak_clipboard_filters_and_uses_stdin(self):
        clip = 'Spoken sentence here.\n```sh\nrm -rf secret-code\n```\n'
        fake = mock.MagicMock(); fake.stdout = clip.encode()
        worker = mock.MagicMock()
        with mock.patch.object(pv.subprocess, 'run', return_value=fake), \
             mock.patch.object(pv.subprocess, 'Popen', return_value=worker) as popen:
            pv.save_config({'enabled': False})
            self.assertTrue(pv.speak_clipboard())
        popen.assert_called_once()
        self.assertNotIn('Spoken sentence', repr(popen.call_args))
        payload = worker.stdin.write.call_args[0][0].decode()
        self.assertIn('Spoken sentence here.', payload)
        self.assertNotIn('secret-code', payload)

    def test_speak_clipboard_empty_is_silent(self):
        fake = mock.MagicMock(); fake.stdout = b'```\ncode only\n```'
        with mock.patch.object(pv.subprocess, 'run', return_value=fake), \
             mock.patch.object(pv.subprocess, 'Popen') as popen:
            self.assertFalse(pv.speak_clipboard())
        popen.assert_not_called()

    def test_controller_actions_without_display(self):
        spec = importlib.util.spec_from_file_location('controller', Path(__file__).resolve().parents[1] / 'src/controller.py')
        controller = importlib.util.module_from_spec(spec); spec.loader.exec_module(controller)
        controller.pv.STATE = pv.STATE
        actions = controller.build_actions()
        actions['set_rate'](999); self.assertEqual(pv.config()['rate'], 400)
        actions['set_voice']('Samantha'); self.assertEqual(pv.config()['voice'], 'Samantha')
        with mock.patch.object(controller.pv, 'send_control') as send:
            actions['set_enabled'](False)
        self.assertFalse(pv.config()['enabled']); send.assert_called_with('stop')
        self.assertEqual(actions['status']()['enabled'], False)

if __name__ == '__main__': unittest.main()
