import unittest

from softphone.audio.tones import DTMF_KEYPAD, dtmf_beep


class DtmfBeepTest(unittest.TestCase):
    def test_every_key_has_a_160ms_beep(self):
        for digit in DTMF_KEYPAD:
            data = dtmf_beep(digit)
            self.assertEqual(len(data), 1280 * 2)
            self.assertTrue(any(data))
        self.assertNotEqual(dtmf_beep("1"), dtmf_beep("2"))
