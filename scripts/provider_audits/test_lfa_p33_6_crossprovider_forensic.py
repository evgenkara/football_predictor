import unittest
from datetime import datetime, timezone
import lfa_p33_6_crossprovider_forensic as m

class TestP336(unittest.TestCase):
    def test_clock_day09(self):
        dt = datetime(2026,10,9,22,30,tzinfo=timezone.utc)
        self.assertEqual(m.day_alignment('22:30', '2026-10-09', '2026-10-10',dt),
                         'CLOCK_ALIGNS_2026-10-09')
    def test_clock_day10(self):
        dt = datetime(2026,10,10,0,45,tzinfo=timezone.utc)
        self.assertEqual(m.day_alignment('00:45', '2026-10-09', '2026-10-10',dt),
                         'CLOCK_ALIGNS_2026-10-10')
    def test_unsupported_clock(self):
        self.assertEqual(m.day_alignment('unknown', '2026-10-09', '2026-10-10',None),
                         'NO_TEMPORAL_EVIDENCE')
    def test_as_utc_seconds_and_ms(self):
        secs = 1791678600
        self.assertEqual(m.as_utc(secs),m.as_utc(secs * 1000))
    def test_name_similarity(self):
        self.assertEqual(m.norm_name('Maringá FC'), 'maringa fc')
        self.assertGreater(m.similarity('AtlAnta United', 'Atlanta United FC'),.8)
    def test_prevent_false_name_match(self):
        self.assertEqual(m.similarity('', 'Atlanta'), 0)
        self.assertEqual(m.similarity('a', 'long team name'), 0)

if __name__ == '__main__':
    unittest.main()
