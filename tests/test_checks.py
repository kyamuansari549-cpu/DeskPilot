import unittest

import check_muse


class Checks(unittest.TestCase):
    def test_missing_disk(self):
        for encoding in ('utf-16le', 'utf-8'):
            hint = check_muse.wsl_hint('private MountDisk/ERROR_PATH_NOT_FOUND'.encode(encoding))
            self.assertIn('ext4.vhdx', hint)
            self.assertNotIn('private', hint)
        self.assertIn('verbose', check_muse.wsl_hint(b''))

    def test_ble_requires_power_and_peripheral(self):
        self.assertTrue(check_muse.ble_ready(' Powered: yes\n Roles: peripheral'))
        self.assertFalse(check_muse.ble_ready('Powered: no\nRoles: peripheral'))
        self.assertFalse(check_muse.ble_ready('Powered: yes\nRoles: central'))
