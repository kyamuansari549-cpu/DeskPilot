import unittest

import check_muse


class Checks(unittest.TestCase):
    def test_missing_disk(self):
        for encoding in ('utf-16le', 'utf-8'):
            hint = check_muse.wsl_hint('private MountDisk/ERROR_PATH_NOT_FOUND'.encode(encoding))
            self.assertIn('ext4.vhdx', hint)
            self.assertNotIn('private', hint)
        self.assertIn('verbose', check_muse.wsl_hint(b''))
