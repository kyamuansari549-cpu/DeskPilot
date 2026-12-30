import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import agent
import app
import muselink


class Regression(unittest.TestCase):
    def setUp(self):
        self.bar = app.DeskPilotBar.__new__(app.DeskPilotBar)
        self.bar.ui_queue = queue.Queue()
        self.bar.stop_event = threading.Event()
        self.mouse = Mock()
        self.mouse.size.return_value = (1000, 1000)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.multiple(agent, pyautogui=self.mouse, mss=Mock(), LOG_DIR=Path(tmp.name),
                           load_env=Mock(), foreground_title=lambda: 'Notepad',
                           read_controls=lambda: [], screenshot_png=lambda: b'fake',
                           time=Mock(), ask_model=Mock())
        p.start()
        self.addCleanup(p.stop)

    def test_stop_during_inference(self):
        def reply(*args):
            self.bar.stop_event.set()
            return dict(action='click', x=50, y=50)
        agent.ask_model.side_effect = reply
        self.bar._run_agent('open calculator')
        self.mouse.click.assert_not_called()

    def test_failed_task(self):
        with patch.object(agent, 'run', return_value=1):
            self.bar._run_agent('open calculator')
        self.assertNotIn('Ho gaya', str(self.bar.ui_queue.get_nowait()))

    def test_approval(self):
        self.bar._approval_result = queue.Queue()
        self.bar._approval_result.put(False)
        agent.ask_model.return_value = dict(action='click', x=50, y=50)
        with patch.object(agent, 'needs_approval', return_value=True):
            self.bar._run_agent('open calculator')
        self.assertIn('approve', [k for k, v in self.bar.ui_queue.queue])
        self.mouse.click.assert_not_called()

    def test_sensitive_screen(self):
        capture = Mock(return_value=b'fake')
        d = muselink.DeskDispatcher(Mock(), capture, lambda: [], lambda: 'PayPal',
                                    Mock(return_value=False), lambda: (100, 100))
        self.assertFalse(d.dispatch('desk.screen', {})['ok'])
        capture.assert_not_called()

    def test_right_double_click(self):
        agent.execute(dict(action='click', x=100, y=100, button='right', double=True))
        self.mouse.click.assert_called_once_with(100, 100, button='right', clicks=2)


class MuseProvider(unittest.TestCase):
    def test_muse_only(self):
        with patch.dict('os.environ', PROVIDER='muse'), patch('muse_provider.request') as call:
            self.assertEqual(agent.provider_order(), ['muse'])
            call.return_value = '{"action":"done"}'
            self.assertEqual(agent.ask_model('look', [], b'png')['action'], 'done')
            call.side_effect = TimeoutError()
            with self.assertRaises(agent.ModelError):
                agent.ask_model('look', [], b'png')

    @unittest.skipIf(__import__('os').name == 'nt', 'Linux helper')
    def test_cli_cleanup(self):
        import muse_provider
        paths = []

        def fake(command, **kwargs):
            image = Path(command[command.index('--image') + 1])
            paths.append(image)
            self.assertEqual(image.read_bytes(), b'png')
            return Mock(returncode=0, stdout=b'{"action":"done"}')
        with patch('muse_provider.subprocess.run', side_effect=fake), patch('muse_provider.os.name', 'posix'):
            muse_provider.request('look', b'png')
        self.assertFalse(paths[0].exists())


class Privacy(unittest.TestCase):
    def test_unknown_provider(self):
        with patch.dict('os.environ', PROVIDER='musee'):
            with self.assertRaises(agent.ModelError):
                agent.provider_order()
