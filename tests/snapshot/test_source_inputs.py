"""Regression coverage for the GTFS input correction workflow."""
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from build_from_source import apply_stop_time_corrections, apply_timetable_update
from extract_osm_rail import canonicalize_name, clean_line_name, pick_primary_name
from snapshot.import_gtfs import import_trip_numbers, normalize_terminal_departures, repair_overnight_arrivals


class SourceInputsTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.feed = self.root / 'output_gtfs.zip'
        with zipfile.ZipFile(self.feed, 'w') as archive:
            archive.writestr('feed_info.txt', 'original metadata')
            archive.writestr('stop_times.txt',
                             'trip_id,stop_id,stop_sequence,arrival_time,departure_time\n'
                             'T,A,1,24:00:00,24:02:00\n'
                             'T,B,2,24:14:00,24:15:00\n')
        self.change = dict(trip_id='T', stop_id='B', stop_sequence=2,
                           before=['24:14:00', '24:15:00'], after=['24:16:00', '24:17:00'],
                           source='Verified schedule')

    def test_cross_midnight_correction(self):
        apply_stop_time_corrections(self.feed, [self.change])
        with zipfile.ZipFile(self.feed) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read('feed_info.txt'), b'original metadata')
            self.assertIn(b'24:16:00,24:17:00', archive.read('stop_times.txt'))

    def test_stale_correction_keeps_original(self):
        original = self.feed.read_bytes()
        self.change['before'] = ['24:12:00', '24:15:00']
        with self.assertRaisesRegex(ValueError, 'Stale'):
            apply_stop_time_corrections(self.feed, [self.change])
        self.assertEqual(original, self.feed.read_bytes())

    def test_impossible_schedule_is_rejected(self):
        self.change['after'] = ['24:01:00', '24:02:00']
        with self.assertRaisesRegex(ValueError, 'chronological'):
            apply_stop_time_corrections(self.feed, [self.change])

    def test_timetable_update_accepts_optional_train_numbers(self):
        ref = self.root / 'gtfs-coordinates.reference.json'
        ref.write_text('{}\n')
        digest = hashlib.sha256(self.feed.read_bytes()).hexdigest()
        supplement = self.root / '12306-timetable.zip'
        with zipfile.ZipFile(supplement, 'w') as archive:
            archive.writestr('source.json', json.dumps({'baseSha256': digest}))
            archive.writestr('train_numbers.txt', 'trip_id,start_sequence,train_number\nT,1,G1\nT,2,G2\n')
        apply_timetable_update(self.feed, supplement)
        with zipfile.ZipFile(self.feed) as archive:
            self.assertIn('train_numbers.txt', archive.namelist())
            self.assertIn(b'T,2,G2', archive.read('train_numbers.txt'))

        bad = self.root / 'bad-supplement.zip'
        with zipfile.ZipFile(bad, 'w') as archive:
            archive.writestr('source.json', json.dumps({'baseSha256': hashlib.sha256(self.feed.read_bytes()).hexdigest()}))
            archive.writestr('unexpected.txt', 'x\n')
        with self.assertRaisesRegex(ValueError, 'Unexpected GTFS table'):
            apply_timetable_update(self.feed, bad)

    def test_import_trip_numbers_supports_multi_and_non_monotonic(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE trips(id TEXT PRIMARY KEY, number TEXT COLLATE NOCASE);
                CREATE TABLE times(trip TEXT, seq INTEGER, PRIMARY KEY(trip, seq));
            """)
            db.executemany('INSERT INTO trips VALUES (?, ?)', [
                ('single', 'G1211'),
                ('dual', 'G2412'),
                ('triple', 'C6084'),
                ('switchback', 'Z55'),
            ])
            db.executemany('INSERT INTO times VALUES (?, ?)', [
                ('single', 1), ('single', 2),
                ('dual', 1), ('dual', 2), ('dual', 3),
                ('triple', 1), ('triple', 2), ('triple', 3),
                ('switchback', 1), ('switchback', 2), ('switchback', 3),
            ])
            pack = self.root / 'numbers.zip'
            with zipfile.ZipFile(pack, 'w') as archive:
                archive.writestr(
                    'train_numbers.txt',
                    'trip_id,start_sequence,train_number\n'
                    'dual,1,G2412\ndual,2,G2409\n'
                    'triple,1,C6084\ntriple,2,C6081\ntriple,3,C6086\n'
                    'switchback,1,Z55\nswitchback,2,Z58\nswitchback,3,Z55\n',
                )
            with zipfile.ZipFile(pack) as archive:
                self.assertEqual(import_trip_numbers(db, archive), 3)

            def active(trip, seq):
                return db.execute(
                    'SELECT number FROM trip_numbers WHERE trip=? AND seq<=? ORDER BY seq DESC LIMIT 1',
                    (trip, seq),
                ).fetchone()[0]

            self.assertEqual(active('single', 2), 'G1211')
            self.assertEqual([active('dual', s) for s in (1, 2, 3)], ['G2412', 'G2409', 'G2409'])
            self.assertEqual([active('triple', s) for s in (1, 2, 3)], ['C6084', 'C6081', 'C6086'])
            self.assertEqual([active('switchback', s) for s in (1, 2, 3)], ['Z55', 'Z58', 'Z55'])

    def test_import_trip_numbers_rejects_bad_references(self):
        for payload, pattern in [
            ('trip_id,start_sequence,train_number\nT,1,G1\nT,9,G2\n', 'Unmatched'),
            ('trip_id,start_sequence,train_number\nT,1,G2\n', 'Initial'),
        ]:
            with closing(sqlite3.connect(':memory:')) as db:
                db.executescript("""
                    CREATE TABLE trips(id TEXT PRIMARY KEY, number TEXT COLLATE NOCASE);
                    CREATE TABLE times(trip TEXT, seq INTEGER, PRIMARY KEY(trip, seq));
                    INSERT INTO trips VALUES ('T', 'G1');
                    INSERT INTO times VALUES ('T', 1), ('T', 2);
                """)
                pack = self.root / 'bad-numbers.zip'
                with zipfile.ZipFile(pack, 'w') as archive:
                    archive.writestr('train_numbers.txt', payload)
                with zipfile.ZipFile(pack) as archive:
                    with self.assertRaisesRegex(ValueError, pattern):
                        import_trip_numbers(db, archive)

    def test_overnight_arrivals_require_a_unique_day_offset(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE times(trip, seq, arrival, departure)')
            db.executemany('INSERT INTO times VALUES (?, ?, ?, ?)', [
                ('wrapped', 1, '22:29:00', '22:35:00'),
                ('wrapped', 2, '47:59:00', '24:10:00'),
                ('wrapped', 3, '26:48:00', '26:58:00'),
                ('invalid', 1, '22:29:00', '22:35:00'),
                ('invalid', 2, '24:14:00', '24:10:00'),
                ('invalid', 3, '26:48:00', '26:58:00'),
                ('ambiguous', 1, '22:29:00', '22:35:00'),
                ('ambiguous', 2, '71:59:00', '49:10:00'),
                ('ambiguous', 3, '50:48:00', '50:58:00'),
            ])
            self.assertEqual(repair_overnight_arrivals(db), 1)
            self.assertEqual(repair_overnight_arrivals(db), 0)
            self.assertEqual(db.execute('SELECT arrival FROM times WHERE seq=2 ORDER BY trip').fetchall(),
                             [('71:59:00',), ('24:14:00',), ('23:59:00',)])

    def test_normalize_terminal_departures_clamps_only_final_stop(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE times(trip, seq, arrival, departure)')
            db.executemany('INSERT INTO times VALUES (?, ?, ?, ?)', [
                ('term_bug', 1, '10:00:00', '10:00:00'),
                ('term_bug', 2, '22:53:00', '17:05:00'),
                ('mid_bug', 1, '10:00:00', '10:00:00'),
                ('mid_bug', 2, '12:10:00', '12:05:00'),
                ('mid_bug', 3, '14:00:00', '14:00:00'),
                ('ok_trip', 1, '08:00:00', '08:00:00'),
                ('ok_trip', 2, '09:30:00', '09:30:00'),
            ])
            self.assertEqual(normalize_terminal_departures(db), 1)
            self.assertEqual(normalize_terminal_departures(db), 0)
            self.assertEqual(
                db.execute("SELECT seq, arrival, departure FROM times WHERE trip='term_bug' ORDER BY seq").fetchall(),
                [(1, '10:00:00', '10:00:00'), (2, '22:53:00', '22:53:00')],
            )
            self.assertEqual(
                db.execute("SELECT arrival, departure FROM times WHERE trip='mid_bug' AND seq=2").fetchone(),
                ('12:10:00', '12:05:00'),
            )

    def test_osm_line_name_cleaning_and_canonical_matching(self):
        self.assertEqual(clean_line_name('京沪高速线（上行）'), '京沪高速线')
        self.assertEqual(clean_line_name('台灣高速鐵路(南向)'), '台灣高速鐵路')
        self.assertEqual(clean_line_name('縱貫線(北上)'), '縱貫線')
        self.assertEqual(clean_line_name('縱貫線 (南下)'), '縱貫線')
        canonical = {'京沪高速线', '沪宁城际线', '青藏线', '兰新线'}
        self.assertEqual(canonicalize_name('京沪高铁', canonical), '京沪高速线')
        self.assertEqual(canonicalize_name('沪宁城际铁路', canonical), '沪宁城际线')
        self.assertEqual(canonicalize_name('青藏铁路', canonical), '青藏线')
        primary, lines = pick_primary_name(
            {'name:zh': '京沪高铁（下行）'},
            [('京沪高速铁路', True, True, 500), ('沪昆高速线', True, True, 400)],
            canonical,
        )
        self.assertEqual(primary, '京沪高速线')
        self.assertIn('京沪高速线', lines)
