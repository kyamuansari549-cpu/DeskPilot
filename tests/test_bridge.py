import io
import os
import unittest
from unittest.mock import patch, Mock
from PIL import Image
import muse_provider as bridge


class BridgeTests(unittest.TestCase):
    def test_large_png(self):
        image = Image.frombytes('RGB', (1200, 800), os.urandom(1200 * 800 * 3))
        buf = io.BytesIO()
        image.save(buf, 'PNG')
        self.assertGreater(buf.tell(), bridge.MAX_IMAGE)
        reduced = bridge.fit_image(buf.getvalue())
        self.assertLessEqual(len(reduced), bridge.MAX_IMAGE)
        with Image.open(io.BytesIO(reduced)) as result:
            self.assertEqual(result.width * 2, result.height * 3)

    def test_partial_answer_rejected(self):
        with patch('muse_provider.subprocess.run', return_value=Mock(returncode=3, stdout=b'{}')):
            with self.assertRaises(RuntimeError):
                bridge.request('test', b'png')
