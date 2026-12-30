import os
import threading
import unittest
from unittest.mock import patch

import app


@unittest.skipUnless(os.name == "nt", "Windows floating panel")
class PanelTest(unittest.TestCase):
    def test_review_pause_stop_and_restore(self):
        import agent
        root = app.tk.Tk()
        self.addCleanup(root.destroy)
        bar = app.DeskPilotBar(root)
        root.update()
        self.assertEqual((root.winfo_width(), root.winfo_height()), (300, 45))
        self.assertEqual(root.winfo_x(), (root.winfo_screenwidth()-300)//2)
        self.assertEqual(root.winfo_y(), 23)
        bar.resize(False)
        bar.ui_queue.put(("voice_text", "Open Notepad and type Hello"))
        with patch.dict(os.environ, PROVIDER="muse"):
            bar._poll_queue()
        self.assertTrue(bar.status["text"].startswith("Notepad only"))
        self.assertIsNone(bar.worker)
        bar.collapse()
        self.assertTrue(bar.small)
        bar.resize(False)
        self.assertEqual(bar.entry.get(), "Open Notepad and type Hello")
        started = threading.Event()

        def wait_for_stop(task, **kwargs):
            started.set()
            kwargs["stop_event"].wait(3)
            return 1

        with patch.object(agent, "run", side_effect=wait_for_stop):
            bar.run_btn.invoke()
            self.assertTrue(started.wait(1))
            self.assertEqual(bar.run_btn["text"], "Stop")
            bar.pause_btn.invoke()
            self.assertTrue(bar.pause.active)
            bar.pause_btn.invoke()
            self.assertFalse(bar.pause.active)
            bar.run_btn.invoke()
            bar.worker.join(2)
            bar._poll_queue()
        self.assertEqual(bar.run_btn["text"], "Start")
        self.assertEqual(str(bar.mic_btn["state"]), "normal")
