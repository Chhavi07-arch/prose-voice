import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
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
    def test_missing_voices(self):
        with mock.patch.object(pv.subprocess, 'run', side_effect=FileNotFoundError): self.assertEqual(pv.voices(), [])
    def test_stop_does_not_signal_processes(self):
        with mock.patch.object(pv.os, 'kill', create=True) as kill:
            pv.send_stop(); kill.assert_not_called()

if __name__ == '__main__': unittest.main()
