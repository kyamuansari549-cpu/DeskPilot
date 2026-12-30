import unittest
from unittest.mock import patch

import check_muse
import muse_provider


class Checks(unittest.TestCase):
    def test_wsl_target(self):
        with patch.dict('os.environ', MUSE_WSL_DISTRO='DeskPilot-Ubuntu'):
            self.assertEqual(muse_provider.wsl_prefix(), [
                'wsl.exe', '--distribution', 'DeskPilot-Ubuntu', '--cd', '/', '--exec'])
        with patch.dict('os.environ', MUSE_WSL_DISTRO=''):
            self.assertEqual(muse_provider.wsl_prefix(), ['wsl.exe', '--cd', '/', '--exec'])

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
