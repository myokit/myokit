#!/usr/bin/env python3
#
# Tests the HEKA format module.
#
# This file is part of Myokit.
# See https://github.com/myokit/myokit for copyright, sharing, and licensing.
#
import collections.abc
import datetime
import unittest

import numpy as np
from shared import DIR_DATA, WarningCollector

import myokit
import myokit.formats
import myokit.formats.heka as heka

cs = 'Constant segment with duration'
rs = 'Ramp segment with duration'
ss = 'Sine wave segment with duration'
S1 = (f'{cs} 0.01 and value 0.0',
      f'{cs} 0.01 and value increase(-0.04, d=0.01)',
      f'{cs} 0.01 and value 0.01 (Not stored)',
      f'{cs} 0.01 and value 0.0')

S2 = (f'{cs} 0.01 and value 0.0',
      f'{cs} 0.01 and value 0.01',
      f'{cs} 0.01 and value 0.0')

S3 = (f'{cs} 0.01 and value 0.0',
      f'{cs} 0.01 and value increase(0.01, f=1.1)',
      f'{cs} 0.01 and value increase_rev(0.01, f=0.9)',
      f'{cs} increase_log(0.01, d=0.01, f=1.0) and value 0.005',
      f'{cs} 0.01 and value 0.0')

S4 = (f'{cs} 0.01 and value 0.0',
      f'{rs} 0.01 and value 0.001',
      f'{cs} 0.01 and value increase_rev(0.0, d=0.001)',
      f'{cs} 0.01 and value interleave(0.0, d=0.002)',
      f'{cs} 0.01 and value interleave_rev(0.0, d=0.002)',
      f'{cs} 0.01 and value interleave_rev(0.0, d=0.001)',
      f'{cs} 0.01 and value alternate(0.0, d=0.001)',
      f'{cs} 0.01 and value alternate(0.0, d=0.003)',
      f'{cs} 0.01 and value toggle_increment(0.0, d=0.001)',
      f'{cs} 0.01 and value toggle_increment(0.0, d=0.002)',
      f'{ss} 0.03 and value increase_rev(0.02, d=0.001)',
      'Continuous segment with duration 0.01 and value 0.001')

P3 = '''
[[protocol]]
# Level  Start    Length   Period   Multiplier
0.0      0.0      10.0     0.0      0
10.0     10.0     10.0     0.0      0
7.29     20.0     10.0     0.0      0
5.0      30.0     10.0     0.0      0
0.0      40.0     10.0     0.0      0
0.0      500.0    10.0     0.0      0
11.0     510.0    10.0     0.0      0
8.1      520.0    10.0     0.0      0
5.0      530.0    20.0     0.0      0
0.0      550.0    10.0     0.0      0
0.0      1000.0   10.0     0.0      0
12.1     1010.0   10.0     0.0      0
9.0      1020.0   10.0     0.0      0
5.0      1030.0   30.0     0.0      0
0.0      1060.0   10.0     0.0      0
0.0      1500.0   10.0     0.0      0
13.31    1510.0   10.0     0.0      0
10.0     1520.0   10.0     0.0      0
5.0      1530.0   40.0     0.0      0
0.0      1570.0   10.0     0.0      0
'''.strip()


class PatchMasterFileTest(unittest.TestCase):
    """
    Basic test for patchmaster file. This test focusses more on the API and
    less on the data, for which there are separate test cases below.
    """
    path = DIR_DATA / 'heka' / '20261204_04.dat'
    root = None

    @classmethod
    def setUpClass(cls):
        cls.root = heka.PatchMasterFile(cls.path)

    @classmethod
    def tearDownClass(cls):
        if cls.root is not None:
            cls.root.close()

    def assertArqual(self, a, b, tol=0):
        a, b = np.asarray(a), np.asarray(b)
        if tol == 0:
            self.assertEqual(np.max(np.abs(a - b)), 0)
        else:
            self.assertLess(np.max(np.abs(a - b)), tol)

    def test_open(self):

        # Test basic opening
        f = heka.PatchMasterFile(self.path)
        self.assertEqual(f.path(), str(self.path))
        self.assertFalse(f._handle.closed)
        f.close()
        self.assertTrue(f._handle.closed)

        # Test opening as context manager
        with heka.PatchMasterFile(self.path) as f:
            self.assertEqual(f.path(), str(self.path))
            self.assertFalse(f._handle.closed)
        self.assertTrue(f._handle.closed)

        # Deprecated argument
        with WarningCollector() as c:
            with heka.PatchMasterFile(filepath=self.path) as f:
                self.assertEqual(f.path(), str(self.path))
        self.assertEqual(c.count(), 1)
        self.assertIn('"filepath" is deprecated', c.text())

        self.assertRaisesRegex(
            ValueError, 'should not be set when "path" is set',
            heka.PatchMasterFile, self.path, filepath=self.path)

    def test_get_group(self):
        # Tests loading groups (E-xxx) from the main root or pulsed file
        root = self.root

        # Get via PatchMasterFile sequence interface
        g = root[0]
        self.assertIs(next(iter(root)), g)

        # Get via PulsedFile inherited TreeNode sequence inteface
        p = root.pulsed_tree()
        self.assertIs(p[0], g)
        self.assertIs(next(iter(p)), g)

        # Get by name
        self.assertIs(root.group(g.label()), g)
        self.assertRaisesRegex(KeyError, 'Group not found: X', root.group, 'X')

    def test_get_series(self):
        # Tests loading Series from a Group
        g = self.root[0]

        # Test direct access and sequence access
        self.assertEqual(len(g), 9)
        self.assertIs(g[0], g.series('unit-test-1', 0))
        self.assertIs(g[4], g.series('unit-test-1', 4))
        self.assertIs(g[5], g.series('unit-test-2', 0))
        self.assertIs(g[8], g.series('unit-test-5', 0))
        self.assertIs(g[0], g.series('unit-test-1', 0, complete_only=True))
        self.assertIs(g[4], g.series('unit-test-1', 4, complete_only=True))
        self.assertIs(g[5], g.series('unit-test-2', 0, complete_only=True))
        self.assertRaisesRegex(
            KeyError, 'but is not complete',
            g.series, 'unit-test-5', 0, True)
        self.assertRaisesRegex(
            KeyError, 'Unable to find the requested series.',
            g.series, 'unit-test-6', 0)
        self.assertRaisesRegex(
            KeyError, 'Unable to find the requested series.',
            g.series, 'unit-test-1', 6)
        self.assertRaisesRegex(
            KeyError, 'Unable to find the requested series.',
            g.series, 'unit-test-1', -1)

        # Test complete_series()
        self.assertEqual(list(g.complete_series()), g[0:8])

    def test_get_series_data(self):
        # Tests loading data from a Series or Trace
        s = self.root[0][0]

        # Access to data via channel() method
        with WarningCollector() as c:
            ts0, vs0 = s.channel(0)
            ts1, vs1 = s.channel(1)
        self.assertIn('not stored', c.text())

        # Channels have same number of sweeps
        n = s.sweep_count()
        self.assertEqual(len(ts0), n)
        self.assertEqual(len(ts1), n)
        self.assertEqual(len(vs0), n)
        self.assertEqual(len(vs1), n)

        # Equal length sweeps
        self.assertTrue(s.equal_length_sweeps())
        m = len(ts0[0])
        for i, (t0, v0, t1, v1) in enumerate(zip(ts0, vs0, ts1, vs1)):
            with self.subTest(sweep=i):
                self.assertEqual(len(t0), m)
                self.assertEqual(len(v0), m)
                self.assertEqual(len(t1), m)
                self.assertEqual(len(v1), m)
                # Times should match too
                self.assertArqual(t0 - t0[0], t1 - t1[0], 1e-18)

        # Regularly spaced time
        dt = np.mean(ts0[0][1:] - ts0[0][:-1])
        for i, (t0, t1) in enumerate(zip(ts0, ts1)):
            with self.subTest(sweep=i):
                self.assertEqual(np.mean(t0[1:] - t0[:-1]), dt)

        # Start times can be up to half a dt out
        self.assertLess(np.abs(ts0[0][0]), dt * 0.5001)

        # Timer start times are more fun
        with WarningCollector() as c:
            ts2, vs2 = s.channel(0, use_real_start_times=True)
        self.assertIn('not stored', c.text())
        self.assertEqual(ts2[0][0], ts0[0][0])
        self.assertNotEqual(ts2[1][0], ts0[1][0])
        self.assertNotEqual(ts2[2][0], ts0[2][0])
        for i, t2 in enumerate(ts2):
            with self.subTest(sweep=i):
                self.assertAlmostEqual(
                    np.mean(t2[1:] - t2[:-1]), dt, delta=1e-18)

        # Same data accessed via trace: offsets to sweeps not provided
        with WarningCollector() as c:
            for i, sw in enumerate(s):
                with self.subTest(sweep=i):
                    t2 = sw[0].times()
                    self.assertAlmostEqual(
                        np.mean(t2[1:] - t2[:-1]), dt, delta=1e-18)
                    self.assertArqual(vs0[i], sw[0].values())
        self.assertIn('not stored', c.text())

        # Zero-segment correction: Hard to test, zero in all test files!
        for i, sweep in enumerate(s):
            for j, trace in enumerate(sweep):
                with self.subTest(sweep=i, trace=j):
                    self.assertEqual(trace.zero_segment_offset(), 0)
        with WarningCollector() as c:
            ts0, vs0 = s.channel(
                1, join_sweeps=True, ignore_zero_segment=True)
            ts1, vs1 = s.channel(
                1, join_sweeps=True, ignore_zero_segment=False)
            self.assertArqual(ts0, ts1)
            # If not zero, next test would have to change
            self.assertArqual(vs0, vs1)
        self.assertIn('not stored', c.text())

        # Access by name
        names = s.channel_names()
        self.assertEqual(len(names), 2)
        self.assertEqual(s.channel_count(), 2)
        with WarningCollector() as c:
            ts0, vs0 = s.channel(0, join_sweeps=True)
            ts1, vs1 = s.channel(names[0], join_sweeps=True)
            self.assertArqual(vs0, vs1)
            ts0, vs0 = s.channel(1, join_sweeps=True)
            ts1, vs1 = s.channel(names[1], join_sweeps=True)
            self.assertArqual(vs0, vs1)
        self.assertIn('not stored', c.text())

        # Access to names and units
        self.assertEqual(s.channel_names(0), names[0])
        self.assertEqual(s.channel_names(1), names[1])
        self.assertRaises(IndexError, s.channel_names, 2)
        units = s.channel_units()
        self.assertEqual(len(units), 2)
        self.assertEqual(s.channel_units(0), units[0])
        self.assertEqual(s.channel_units(1), units[1])
        self.assertRaises(IndexError, s.channel_units, 2)

        # Not mutable
        names[1] = names[1] + 'hiya'
        units[1] = None
        self.assertNotEqual(s.channel_names(1), names[1])
        self.assertNotEqual(s.channel_units(1), units[1])

    def test_get_da(self):
        # Test loading DA reconstructions
        s = self.root[0][0]

        # Access to names and units
        names = s.da_names()
        self.assertEqual(len(names), 1)
        self.assertEqual(s.da_count(), 1)
        self.assertEqual(s.da_names(0), names[0])
        self.assertRaises(IndexError, s.da_names, 1)
        units = s.da_units()
        self.assertEqual(len(units), 1)
        self.assertEqual(s.da_units(0), units[0])
        self.assertRaises(IndexError, s.da_units, 1)

        # Not mutable
        names[0] = names[0] + 'hiya'
        units[0] = None
        self.assertNotEqual(s.da_names(0), names[0])
        self.assertNotEqual(s.da_units(0), units[0])

        # da() just reroutes to stimulus.reconstruction
        with WarningCollector() as c:
            ts0, vs0 = s.da(0, join_sweeps=True)
            ts1, vs1 = s.da(s.da_names()[0], join_sweeps=True)
            ts2, vs2 = s.stimulus().reconstruction(join_sweeps=True)
        self.assertIn('protocol omits these', c.text())
        self.assertArqual(ts0, ts2)
        self.assertArqual(vs0, vs2)
        self.assertArqual(ts1, ts2)
        self.assertArqual(vs1, vs2)

        # Reconstruction via stimulus
        st = s.stimulus()
        kw = dict(join_sweeps=True)
        with WarningCollector() as c:
            self.assertArqual(st.reconstruction(**kw)[1], vs0)
            self.assertArqual(st.reconstruction(0, **kw)[1], vs0)
            self.assertArqual(st.reconstruction(st[0], **kw)[1], vs0)
        self.assertIn('protocol omits these', c.text())
        self.assertRaisesRegex(
            ValueError, 'Channel from wrong stimulus',
            st.reconstruction, self.root[0][1].stimulus()[0])

        # Test on multi-sweep case with sweep_interval == 0
        # with WarningCollector() as c:
        #    ts0, vs0 = self.root[0][8].da(0, join_sweeps=True)
        # No supported one in tests

    def test_log(self):
        # Test DataLog generation.
        s = self.root[0][0]

        # Plain version
        with WarningCollector() as c:
            log = s.log()
        self.assertIn('applied but not stored', c.text())
        self.assertEqual(len(log), 10)
        self.assertIn('time', log)
        self.assertIn('0.0.channel', log)
        self.assertIn('0.1.channel', log)
        self.assertIn('1.0.channel', log)
        self.assertIn('1.1.channel', log)
        self.assertIn('2.0.channel', log)
        self.assertIn('2.1.channel', log)
        self.assertIn('0.0.da', log)
        self.assertIn('1.0.da', log)
        self.assertIn('2.0.da', log)

        with WarningCollector() as c:
            self.assertArqual(log.time(), s[0][0].times())
            ts, ds = s.da(0)
            self.assertArqual(log['channel', 0, 0], s[0][0].values())
            self.assertArqual(log['channel', 0, 1], s[0][1].values())
            self.assertArqual(log['channel', 1, 0], s[1][0].values())
            self.assertArqual(log['channel', 1, 1], s[1][1].values())
            self.assertArqual(log['channel', 2, 0], s[2][0].values())
            self.assertArqual(log['channel', 2, 1], s[2][1].values())
            self.assertArqual(log['da', 0, 0], ds[0])
            self.assertArqual(log['da', 1, 0], ds[1])
            self.assertArqual(log['da', 2, 0], ds[2])
        self.assertIn('applied but not stored', c.text())

        # Native names
        with WarningCollector() as c:
            log = s.log(use_names=True)
            self.assertEqual(len(log), 10)
            self.assertArqual(log.time(), s[0][0].times())
            self.assertArqual(log['Imon-1', 0], s[0][0].values())
            self.assertArqual(log['Vmon-1', 0], s[0][1].values())
            self.assertArqual(log['Imon-1', 1], s[1][0].values())
            self.assertArqual(log['Vmon-1', 1], s[1][1].values())
            self.assertArqual(log['Imon-1', 2], s[2][0].values())
            self.assertArqual(log['Vmon-1', 2], s[2][1].values())
            self.assertArqual(log['Stim-1', 0], ds[0])
            self.assertArqual(log['Stim-1', 1], ds[1])
            self.assertArqual(log['Stim-1', 2], ds[2])
        self.assertIn('applied but not stored', c.text())

        # Joined sweeps
        with WarningCollector() as c:
            log = s.log(join_sweeps=True)
            self.assertEqual(len(log), 4)
            ti, i = s.channel(0, join_sweeps=True)
            tv, v = s.channel(1, join_sweeps=True)
            _, d = s.da(0, join_sweeps=True)
        self.assertArqual(log.time(), ti)
        self.assertArqual(log.time(), tv)
        self.assertArqual(log['channel', 0], i)
        self.assertArqual(log['channel', 1], v)
        self.assertArqual(log['da', 0], d)

        # Real start times - joined sweeps are needed to see the effect
        with WarningCollector() as c:
            log = s.log(join_sweeps=True, use_real_start_times=True)
            ti, i = s.channel(0, join_sweeps=True, use_real_start_times=True)
            tv, v = s.channel(1, join_sweeps=True, use_real_start_times=True)
        self.assertArqual(log.time(), ti)
        self.assertArqual(log.time(), tv)
        self.assertArqual(log['channel', 0], i)
        self.assertArqual(log['channel', 1], v)

        # Test selected meta data properties
        self.assertEqual(log.meta['c_fast_compensation_enabled'], 'true')
        self.assertEqual(log.meta['c_slow_compensation_enabled'], 'false')
        self.assertEqual(log.meta['r_series_compensation_enabled'], 'false')
        self.assertEqual(log.meta['n_da_channels'], '1')
        self.assertNotIn('protocol', log.meta)

        with WarningCollector() as c:
            log = self.root[0][1].log()
        self.assertEqual(log.meta['c_fast_compensation_enabled'], 'true')
        self.assertEqual(log.meta['c_slow_compensation_enabled'], 'true')
        self.assertEqual(log.meta['r_series_compensation_enabled'], 'true')
        self.assertEqual(log.meta['n_da_channels'], '1')
        self.assertNotIn('protocol', log.meta)

        with WarningCollector() as c:
            log = self.root[0][6].log()
        self.assertEqual(log.meta['c_fast_compensation_enabled'], 'true')
        self.assertEqual(log.meta['c_slow_compensation_enabled'], 'true')
        self.assertEqual(log.meta['r_series_compensation_enabled'], 'false')
        self.assertEqual(log.meta['n_da_channels'], '1')
        self.assertIn('protocol', log.meta)

        with WarningCollector() as c:
            log = self.root[0][7].log()
        self.assertEqual(log.meta['c_fast_compensation_enabled'], 'true')
        self.assertEqual(log.meta['c_slow_compensation_enabled'], 'true')
        self.assertEqual(log.meta['r_series_compensation_enabled'], 'false')
        self.assertNotIn('n_da_channels', log.meta)

    def test_get_protocol(self):
        # Tests access to protocol methods (not the actual output, that happens
        # below)
        s = self.root[0][5]

        # Protocol via series
        p = s.da_protocol(0)
        self.assertIsInstance(p, myokit.Protocol)
        self.assertEqual(s.da_protocol(s.da_names()[0]), p)
        self.assertEqual(s.stimulus().protocol(), p)

        # Protocol via stimulus
        st = s.stimulus()
        self.assertEqual(st.protocol(), p)
        self.assertEqual(st.protocol(0), p)
        self.assertEqual(st.protocol(st[0]), p)
        self.assertRaisesRegex(
            ValueError, 'Channel from wrong stimulus',
            st.protocol, self.root[0][0].stimulus()[0])

    def test_meta_str(self):
        # Tests the meta_str() output against stored references

        # 0: No compensations (except cfast)
        # 4: Compensations enabled
        self.maxDiff = 5000
        for i in (0, 4):
            with self.subTest(series=i):
                # No compensations
                s = self.root[0][i]
                m0 = s.meta_str(verbose=True)
                p = DIR_DATA / 'heka' / f'meta_str_{i}.txt'
                # with open(p, 'w') as f: f.write(m0)
                m1 = p.read_text()

                # Cut out line containing absolute path to test file
                m0, m1 = m0.splitlines(), m1.splitlines()
                self.assertIn(str(self.path), m0[2])
                del m0[2], m1[2]
                m0, m1 = '\n'.join(m0), '\n'.join(m1)
                self.assertEqual(m0, m1)

    def test_sweep(self):
        # Test less popular sweep methods
        sw = self.root[0][0][0]
        self.assertIsInstance(sw.time(), datetime.datetime)
        self.assertEqual(sw.label(), '')
        self.assertAlmostEqual(sw.duration(), 0.03, delta=1e-17)
        self.assertIsInstance(sw[0], heka.Trace)

    def test_trace(self):
        # Test less popular Trace methods
        tr = self.root[0][0][0][0]
        self.assertEqual(tr.time_unit(), myokit.units.s)

    def test_stimulus(self):
        # Test less popular Stimulus methods
        st = self.root[0][0].stimulus()
        self.assertEqual(str(st), 'Stimulus "unit-test-1"')
        self.assertEqual(st.ad_channels(), [st[0], st[1]])
        self.assertEqual(st.da_channels(), [st[0]])

    def test_stimulus_channel(self):
        # Test less popular StimulusChannel methods
        st = self.root[0][0].stimulus()[0]
        self.assertEqual(
            str(st), 'StimulusChannel in voltage clamp mode and units [V]')

    def test_segment_info(self):
        # Tests segment value/duration info methods
        # (not used in reconstruction)
        s = self.root[0][0].stimulus()[0][0]
        self.assertEqual(s.duration_base(), 0.01)
        self.assertEqual(s.duration_delta(), 0)
        self.assertEqual(s.duration_factor(), 1)
        self.assertEqual(
            s.duration_increment_mode(), heka.SegmentIncrement.INCREASE_L)
        self.assertEqual(s.value_base(), 0)
        self.assertEqual(s.value_delta(), 0)
        self.assertEqual(s.value_factor(), 1)
        self.assertEqual(
            s.value_increment_mode(), heka.SegmentIncrement.INCREASE)

    def test_increments(self):
        # Test the segment increments

        m = heka.SegmentIncrement.INCREASE
        self.assertEqual(str(m), 'increase')
        self.assertEqual(list(m.indices(10)), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
        self.assertEqual(list(m.values(5, 10, 10, 1)), [10, 20, 30, 40, 50])
        self.assertEqual(list(m.values(5, 10, -10, 1)), [10, 0, -10, -20, -30])
        self.assertEqual(list(m.values(5, 2, 0, 2)), [2, 4, 8, 16, 32])
        self.assertEqual(list(m.values(5, 64, 0, 0.5)), [64, 32, 16, 8, 4])
        self.assertEqual(list(m.values(5, 3, 1, 3)), [3, 10, 29, 84, 247])
        self.assertArqual(
            m.values(5, -6, 2, 1.2), [-6, -5.2, -4.64, -4.368, -4.4416], 1e-14)

        m = heka.SegmentIncrement.INCREASE_L
        self.assertEqual(str(m), 'increase_log')
        self.assertEqual(list(m.indices(10)), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
        self.assertEqual(list(m.values(5, 10, 10, 1)), [10, 20, 30, 40, 50])
        self.assertArqual(
            m.values(5, -60, 20, 1.2), [-60, -40, -36, -31.2, -25.44], 1e-14)

        m = heka.SegmentIncrement.INCREASE_R
        self.assertEqual(str(m), 'increase_rev')
        self.assertEqual(list(m.indices(10)), [9, 8, 7, 6, 5, 4, 3, 2, 1, 0])
        self.assertArqual(
            m.values(5, -6, 2, 1.2), [-4.4416, -4.368, -4.64, -5.2, -6], 1e-14)

        m = heka.SegmentIncrement.INCREASE_LR
        self.assertEqual(str(m), 'increase_log_rev')
        self.assertEqual(list(m.indices(10)), [9, 8, 7, 6, 5, 4, 3, 2, 1, 0])
        self.assertArqual(
            m.values(5, -60, 20, 1.2), [-25.44, -31.2, -36, -40, -60], 1e-14)

        m = heka.SegmentIncrement.INTERLEAVE
        self.assertEqual(str(m), 'interleave')
        self.assertEqual(list(m.indices(9)), [0, 2, 1, 4, 3, 6, 5, 8, 7])
        self.assertEqual(list(m.indices(10)), [0, 2, 1, 4, 3, 6, 5, 8, 7, 9])
        self.assertEqual(list(m.values(5, -6, 1, 1)), [-6, -4, -5, -2, -3])
        self.assertArqual(
            m.values(5, -6, 2, 1.2), [-6, -4.64, -5.2, -4.4416, -4.368], 1e-14)

        m = heka.SegmentIncrement.INTERLEAVE_L
        self.assertEqual(str(m), 'interleave_log')
        self.assertEqual(list(m.indices(9)), [0, 2, 1, 4, 3, 6, 5, 8, 7])
        self.assertEqual(list(m.indices(10)), [0, 2, 1, 4, 3, 6, 5, 8, 7, 9])
        self.assertArqual(
            m.values(5, -60, 20, 1.2), [-60, -36, -40, -25.44, -31.2], 1e-14)

        m = heka.SegmentIncrement.INTERLEAVE_R
        self.assertEqual(str(m), 'interleave_rev')
        self.assertEqual(list(m.indices(9)), [7, 8, 5, 6, 3, 4, 1, 2, 0])
        self.assertEqual(list(m.indices(10)), [9, 7, 8, 5, 6, 3, 4, 1, 2, 0])
        self.assertArqual(
            m.values(5, -6, 2, 1.2), [-4.368, -4.4416, -5.2, -4.64, -6], 1e-14)

        m = heka.SegmentIncrement.INTERLEAVE_LR
        self.assertEqual(str(m), 'interleave_log_rev')
        self.assertEqual(list(m.indices(9)), [7, 8, 5, 6, 3, 4, 1, 2, 0])
        self.assertEqual(list(m.indices(10)), [9, 7, 8, 5, 6, 3, 4, 1, 2, 0])
        self.assertArqual(
            m.values(5, -60, 20, 1.2), [-31.2, -25.44, -40, -36, -60], 1e-14)

        m = heka.SegmentIncrement.ALTERNATE
        self.assertEqual(str(m), 'alternate')
        self.assertEqual(list(m.indices(9)), [0, 8, 1, 7, 2, 6, 3, 5, 4])
        self.assertEqual(list(m.indices(10)), [0, 9, 1, 8, 2, 7, 3, 6, 4, 5])
        self.assertEqual(list(m.values(5, -6, 2, 1)), [-6, 2, -4, 0, -2])

        m = heka.SegmentIncrement.ALTERNATE_L
        self.assertEqual(str(m), 'alternate_log')
        self.assertEqual(list(m.indices(9)), [0, 8, 1, 7, 2, 6, 3, 5, 4])
        self.assertEqual(list(m.indices(10)), [0, 9, 1, 8, 2, 7, 3, 6, 4, 5])
        self.assertArqual(
            m.values(5, -60, 20, 1.2), [-60, -25.44, -40, -31.2, -36], 1e-14)

        m = heka.SegmentIncrement.TOGGLE_INCREMENT
        self.assertEqual(str(m), 'toggle_increment')
        self.assertEqual(
            list(m.indices(10)), [0, 1, -1, 2, -2, 3, -3, 4, -4, 5])
        self.assertEqual(list(m.values(10, -60, 10, 1)),
                         [-60, -50, -70, -40, -80, -30, -90, -20, -100, -10])

        m = heka.SegmentIncrement.TOGGLE_POTENTIAL
        self.assertEqual(str(m), 'toggle_potential')
        with WarningCollector() as c:
            self.assertEqual(list(m.indices(6)), [0, 1, 0, 1, 0, 1])
            self.assertEqual(list(m.indices(7)), [0, 1, 0, 1, 0, 1, 0])
            self.assertEqual(list(m.values(4, -6, 2, 1)), [-6, -4, -6, -4])
            self.assertRaisesRegex(
                NotImplementedError, 'Unexpected factor != 1',
                m.values, 4, -6, 2, 2)
        self.assertIn('Untested increment mode', c.text())

    def test_completion_checks(self):
        # Checks series is_complete checks

        s = self.root[0][0]
        self.assertTrue(s.is_complete())
        self.assertEqual(s.is_complete_str(), 'All sweeps ran and completed')

        s = self.root[0][8]
        self.assertFalse(s.is_complete())
        self.assertEqual(s.is_complete_str(), 'Ran 8 out of 10 sweeps')

        # TODO Test file without stimulus, if possible
        # TODO Test file with unfinished sweep, if possible

    def test_enums(self):
        # Test the logic-free enums

        F = heka.Filter1Setting
        self.assertEqual(str(F.BESSEL_100K), 'Bessel 100 kHz')
        self.assertEqual(str(F.BESSEL_30K), 'Bessel 30 kHz')
        self.assertEqual(str(F.BESSEL_10K),  'Bessel 10 kHz')
        self.assertEqual(str(F.HQ_30K),  'HQ 30 kHz')

        self.assertEqual(F.BESSEL_100K.frequency(), 100)
        self.assertEqual(F.BESSEL_30K.frequency(), 30)
        self.assertEqual(F.BESSEL_10K.frequency(), 10)
        self.assertEqual(F.HQ_30K.frequency(), 30)

        F = heka.Filter2Type
        self.assertEqual(str(F.BESSEL), 'Bessel')
        self.assertEqual(str(F.BUTTERWORTH), 'Butterworth')
        self.assertEqual(str(F.BYPASS), 'Bypass')

        C = heka.CSlowRange
        self.assertEqual(str(C.OFF), 'Off')
        self.assertEqual(str(C.pF30), '30 pF')
        self.assertEqual(str(C.pF100), '100 pF')
        self.assertEqual(str(C.pF1000), '1000 pF')

        # Amplifier mode
        A = heka.AmplifierMode
        self.assertEqual(str(A.ANY), 'any')
        self.assertEqual(str(A.VC), 'voltage clamp')
        self.assertEqual(str(A.CC), 'current clamp')

        # Segment types
        S = heka.SegmentClass
        self.assertEqual(str(S.CONSTANT), 'Constant')
        self.assertEqual(str(S.RAMP), 'Ramp')
        self.assertEqual(str(S.CONTINUOUS), 'Continuous')
        self.assertEqual(str(S.SINE), 'Sine wave')
        self.assertEqual(str(S.SQUAREWAVE), 'Square wave')
        self.assertEqual(str(S.CHIRPWAVE), 'Chirp wave')

        # Segment storage
        S = heka.SegmentStorage
        self.assertEqual(str(S.STORED), 'Stored')
        self.assertEqual(str(S.NOT_STORED), 'Not stored')
        self.assertEqual(
            str(S.FIRST), 'Not stored, applied only on first sweep')
        self.assertEqual(
            str(S.LAST), 'Not stored, applied only on last sweep')

    def test_importer_interface(self):
        # Tests the HEKA importer

        i = myokit.formats.importer('heka')
        self.assertFalse(i.supports_model())
        self.assertTrue(i.supports_protocol())
        p = i.protocol(self.path, 'E-261', 5)
        self.assertEqual(p, self.root[0][5].da_protocol(0))
        self.assertRaisesRegex(
            ValueError, 'A group and series are required.',
            i.protocol, self.path, 'E-261')
        self.assertRaisesRegex(
            ValueError, 'A group and series are required.',
            i.protocol, self.path, series=5)


class HekaTestSuite:
    """
    Tests the HEKA format reader using a specially designed set of "pulses" and
    protocols.
    """
    path = None

    def check_root(self, root, version_str, time_str, tz_str, amp_name):
        """
        Checks the methods of the PatchMasterFile (i.e. info stored in the
        "root" of the tree.
        """

        # Test path
        self.assertEqual(root.path(), str(self.path))
        with WarningCollector() as c:
            self.assertEqual(root.filename(), self.path.name)
        self.assertIn('eprecated', c.text())

        # Test version
        self.assertEqual(root.version(), version_str)

        # Test time
        self.assertIsInstance(root.time(), datetime.datetime)
        self.assertEqual(str(root.time()), time_str)
        self.assertEqual(str(root.time().tzinfo), tz_str)

        # Test properties in bundle files
        p = root.pulsed_tree()
        self.assertEqual(p.version(), version_str)
        a = root.amplifier_tree()
        self.assertEqual(a.version(), version_str)
        self.assertEqual(a.name(), amp_name)
        s = root.stimulus_tree()
        self.assertEqual(s.version(), version_str)

        # Test iterator interface
        self.assertEqual(len(root), 1)
        i = 0
        for x in root:
            self.assertIs(x, root[i])
            i += 1
        self.assertEqual(i, 1)

    def check_group(self, group, label, number):
        """
        Checks meta data of the single group, and access to 9 series.
        """

        self.assertEqual(group.label(), label)
        self.assertEqual(group.number(), number)
        self.assertEqual(str(group), f'{label} (9 series)')

        # Test iterator interface
        self.assertEqual(len(group), 9)
        i = 0
        for x in group:
            self.assertIs(x, group[i])
            i += 1
        self.assertEqual(i, 9)

    def check_series(
            self, series, label, ns, time_str, tz_str='UTC',
            channel_names=('Imon-1', 'Vmon-1'),
            channel_units=(myokit.units.A, myokit.units.V),
            da_names=('Stim-1', ),
            da_units=(myokit.units.V, ),
            complete=True,
            equal_length_sweeps=True):
        """
        Checks meta data of a series, assuming 2 traces by default.
        """

        # Label, ns, string
        self.assertEqual(series.label(), label)
        self.assertEqual(series.sweep_count(), ns)
        if complete:
            self.assertEqual(str(series), f'{label} ({ns} sweeps)')

        # Test time
        self.assertIsInstance(series.time(), datetime.datetime)
        self.assertEqual(str(series.time()), time_str)
        self.assertEqual(str(series.time().tzinfo), tz_str)

        # Test channel access
        assert len(channel_names) == len(channel_units)
        self.assertEqual(series.channel_count(), len(channel_names))
        self.assertEqual(series.channel_names(), list(channel_names))
        self.assertEqual(series.channel_units(), list(channel_units))
        self.assertIs(series.time_unit(), myokit.units.s)

        self.assertEqual(series.da_count(), len(da_names))
        self.assertEqual(series.da_names(), list(da_names))
        self.assertEqual(series.da_units(), list(da_units))

        # Test iterator interface (partially, is handled by treenode)
        self.assertEqual(series.is_complete(), complete)
        self.assertEqual(series.equal_length_sweeps(), equal_length_sweeps)
        if complete:
            self.assertEqual(len(series), ns)

    def check_sweep(self, sweep, time_str, label='', nc=2):
        """ Checks meta-data of a sweep. """

        self.assertEqual(str(sweep.time()), time_str)
        self.assertEqual(sweep.label(), label)
        self.assertEqual(len(sweep), nc)

    def assertFlequal(self, a, b):
        if not myokit.float.eq(a, b):
            raise AssertionError(f'{a} != {b}')

    def check_amp_state(
            self, state, c_fast, c_fast1, c_fast2, c_fast3, c_slow,
            rs, rs_alpha, rs_beta=None,
            vc_gain=1, cc_gain=1, v_hold=0, i_hold=0, v_off=0, v_ljp=0,
            c_fast_on=True, c_slow_on=True, c_slow_range=heka.CSlowRange.pF100,
            c_slow_pulse=(5, 10, 8),
            rs_on=True, rs_tau=0.1,
            f1=heka.Filter1Setting.BESSEL_10K,
            f1_str='Bessel 10 kHz',
            f2_type=heka.Filter2Type.BESSEL,
            f2_combi=2.9,
            f2_solo=3.030218661045474,
            f2_str='Bessel 2.9 kHz combined, 3.03 kHz f2-only',
            fs=heka.StimulusFilterSetting.BW20,
            fs_str='Bessel 20 us (on)',
            ):
        """ Checks an AmplifierState against known values. """

        # Set beta to alpha unless specified
        if rs_beta is None:
            rs_beta = rs_alpha

        self.assertFlequal(state.current_gain(), vc_gain)
        self.assertFlequal(state.current_clamp_stimulus_gain(), cc_gain)

        self.assertFlequal(state.v_hold(), v_hold)
        self.assertFlequal(state.v_off(), v_off)
        self.assertFlequal(state.ljp(), v_ljp)
        self.assertFlequal(state.i_hold(), i_hold)

        self.assertEqual(state.c_fast_enabled(), c_fast_on)
        self.assertFlequal(state.c_fast(), c_fast)
        self.assertFlequal(state.c_fast_detailed()[0], c_fast1)
        self.assertFlequal(state.c_fast_detailed()[1], c_fast2)
        self.assertFlequal(state.c_fast_detailed()[2], c_fast3)

        self.assertFlequal(state.c_slow(), c_slow)
        self.assertEqual(state.c_slow_enabled(), c_slow_on)
        self.assertEqual(state.c_slow_range(), c_slow_range)
        self.assertFlequal(state.c_slow_auto_settings()[0], c_slow_pulse[0])
        self.assertFlequal(state.c_slow_auto_settings()[1], c_slow_pulse[1])
        self.assertFlequal(state.c_slow_auto_settings()[2], c_slow_pulse[2])

        self.assertFlequal(state.r_series(), rs)
        self.assertFlequal(state.r_series_fraction(), rs_alpha)
        self.assertEqual(state.r_series_enabled(), rs_on)
        self.assertFlequal(state.r_series_tau(), rs_tau)

        self.assertEqual(state.filter1(), f1)
        self.assertEqual(state.filter1_str(), f1_str)
        self.assertFlequal(state.filter2()[0], f2_type)
        self.assertFlequal(state.filter2()[1], f2_combi)
        self.assertFlequal(state.filter2()[2], f2_solo)
        self.assertEqual(state.filter2_str(), f2_str)
        self.assertEqual(state.stimulus_filter(), fs)
        self.assertEqual(state.stimulus_filter_str(), fs_str)

    def assertAmpStatesDifferent(self, a, b):
        """ Custom assertion to compare two amplifier states. """

        eq = True
        eq &= a.current_gain() == b.current_gain()
        eq &= (a.current_clamp_stimulus_gain()
               == b.current_clamp_stimulus_gain())

        eq &= a.i_hold() == b.i_hold()
        eq &= a.v_hold() == b.v_hold()
        eq &= a.v_off() == b.v_off()
        eq &= a.ljp() == b.ljp()

        eq &= a.c_fast_enabled() == b.c_fast_enabled()
        eq &= a.c_fast_detailed() == b.c_fast_detailed()
        eq &= a.c_slow() == b.c_slow()
        eq &= a.c_slow_range() == b.c_slow_range()
        eq &= a.c_slow_auto_settings() == b.c_slow_auto_settings()

        eq &= a.r_series() == b.r_series()
        eq &= a.r_series_fraction() == b.r_series_fraction()
        eq &= a.r_series_tau() == b.r_series_tau()

        eq &= a.filter1_str() == b.filter1_str()
        eq &= a.filter2_str() == b.filter2_str()
        eq &= a.stimulus_filter_str() == b.stimulus_filter_str()

        if eq:
            raise AssertionError('Amplifier states not different')

    def check_trace(self, trace, label, value_unit, n_samples, duration,
                    c_slow, r_seal, r_series, r_pipette):
        """ Checks meta data for a trace. """

        self.assertEqual(trace.label(), label)
        self.assertEqual(trace.value_unit(), value_unit)
        self.assertEqual(trace.sample_count(), n_samples)
        self.assertFlequal(trace.duration(), duration)

        self.assertFlequal(trace.c_slow(), c_slow)
        self.assertFlequal(trace.r_series(), r_series)
        self.assertFlequal(trace.r_seal(), r_seal)
        self.assertFlequal(trace.r_pipette(), r_pipette)

    def check_against_reference(self, series, istatic, tol=2e-4, vclamp=True):
        """ Compare with reference file created with original software """

        path = self.path.parent / f'{self.path.stem}_series_{istatic}.zip'
        d = myokit.DataLog.load(path).npview()
        fs = [1e12, 1e3] if vclamp else [1e3, 1e12]
        for i, sweep in enumerate(series):
            for j, trace in enumerate(sweep):
                ref = d[f'ch{j}', i]
                val = trace.values()

                if False:
                    import matplotlib.pyplot as plt
                    plt.figure()
                    plt.plot(trace.times(), val, label='loaded')
                    plt.plot(d.time(), ref, '--', label='reference')
                    plt.legend()
                    plt.show()

                # Loaded nans from matlab import? Then adjust sweep size
                if len(ref) != len(val):
                    ref = ref[~np.isnan(ref)]

                x = (ref - trace.values()) * fs[j]
                # print(np.max(abs(x)))
                self.assertLess(np.max(np.abs(x)), 2e-4)

        ta = d.time()
        tb = trace.times()
        self.assertLess(np.max(np.abs(ta - tb)), 1e-15)

    def check_stim_properties(
            self, stimulus, label, sampling_interval,
            sweep_count, sweep_interval, sweep_samples, sweep_durations,
            all_segments_stored=True, n_da_channels=1):
        """ Check the main properties of a stimulus (sweep count etc). """
        if not isinstance(sweep_samples, collections.abc.Sequence):
            sweep_samples = np.array([sweep_samples] * sweep_count)
        if not isinstance(sweep_durations, collections.abc.Sequence):
            sweep_durations = np.array([sweep_durations] * sweep_count)

        self.assertEqual(stimulus.label(), label)
        self.assertEqual(stimulus.sampling_interval(), sampling_interval)
        self.assertEqual(stimulus.sweep_count(), sweep_count)
        self.assertEqual(stimulus.sweep_interval(), sweep_interval)
        self.assertEqual(
            list(stimulus.sweep_sample_counts()), list(sweep_samples))
        self.assertLess(
            np.max(stimulus.sweep_durations() - sweep_durations), 1e-12)
        self.assertEqual(stimulus.all_segments_stored(), all_segments_stored)
        self.assertEqual(len(stimulus.da_channels()), n_da_channels)

    def check_stim_reconstruction(self, series, channel_id, stimulus, npad=5):
        """
        Checks a reconstruction against a measured protocol.

        Arguments:

        ``series``
            The series to obtain a channel from.
        ``channel_id``
            The channel id in the series.
        ``stimulus``
            The stimulus to obtain a reconstruction from.
        ``npad``
            The number of samples around transitions to ignore

        """
        t0, v0 = series.channel(channel_id, join_sweeps=True)
        t1, v1 = stimulus.reconstruction(join_sweeps=True)

        # Check sample counts
        self.assertEqual(len(t0), len(v0))
        self.assertEqual(len(t1), len(v1))
        self.assertEqual(len(t0), len(t1))

        # Remove hardware timing offset in data, if present
        t0 -= t0[0]

        # Check times
        self.assertLess(np.max(np.abs(t0 - t1)), 1e-15)

        # Filter out major transitions
        dv = v1[1:] - v1[:-1]
        fil = np.append(np.abs(dv) > np.mean(dv), False)
        for i in 1 + np.where(fil)[0]:
            fil[i - npad: i + npad] = True  # Add padding
        fil = ~fil

        # Convert units
        if series.channel_units(channel_id) == myokit.units.A:
            # For whatever reason, reconstruction is in nA
            # Convert original to nA too, because similar scale to mV
            v0 *= 1e9

        # Plot
        if False:
            import matplotlib.pyplot as plt
            fig = plt.figure(figsize=(12, 9))
            ax1 = fig.add_subplot(3, 1, 1)
            ax1.plot(t0, v0, 'k')
            ax1.plot(t1, v1, 'x')
            ax2 = fig.add_subplot(3, 1, 2)
            ax2.plot(t0, v0 - v1)
            ax3 = fig.add_subplot(3, 1, 3)
            ax3.plot(t1[fil], v0[fil] - v1[fil])
            ax3.set_xlim(ax2.get_xlim())
            plt.show()

        # Check values
        self.assertLess(np.max(np.abs(v0[fil] - v1[fil])), 0.0005)  # 1/2 mV


class HekaTestSet1(HekaTestSuite, unittest.TestCase):
    """
    First run of the suite, on the double amp in Utrecht.

    System: OS X El Capitan 10.11.6, iMac 27" mid 2010, 3.2 GHz Intel Core i3
    Amp: Double patch clamp EPC 10 plus

    Values validated against those shown in Parameters window.
    """
    path = DIR_DATA / 'heka' / '20261204_04.dat'
    root = None

    @classmethod
    def setUpClass(cls):
        cls.root = heka.PatchMasterFile(cls.path)

    @classmethod
    def tearDownClass(cls):
        if cls.root is not None:
            cls.root.close()
        else:
            assert False, 'file not opened by unit test'

    def test_root(self):
        self.check_root(
            self.root,
            'v2x90.2, 22-Nov-2016',
            '2026-12-04 11:14:41.630226+00:00',
            'UTC',
            'EPC10_Plus')

    def test_group(self):
        # There should only be one group (checked by check_root)
        self.check_group(self.root[0], 'E-261', 261)

    def test_run1(self):
        # Tests the first series in the file,.
        #
        #  PGF     : unit-test-1
        #  Gain    : 0.5 mV/pA
        #  CC-gain : 1.0 pA/mV
        #  Rs      : 20 MOhm
        #  Rs comp : off
        #  Cs      : 50 pF
        #  Cs comp : off
        #  Cf      : Close to zero
        #  LJP     : 0 mV
        #  Vzero   : 0 mV
        #  Vhold   : 0 mV
        #  F1      : Bessel 100 kHz
        #  F2      : Butterworth 10kHz
        #  Fs      : 20 us
        #

        # Series
        series = self.root[0].series('unit-test-1', 0)
        self.check_series(series, 'unit-test-1', 3,
                          '2026-12-04 11:32:54.080843+00:00')

        # Amplifier states
        rs = 20.00158481169077
        cs = 50
        kw = dict(
            vc_gain=0.5,
            c_fast=0.00956867964291454,
            c_fast1=0.00478433982145727,
            c_fast2=0.00478433982145727,
            c_fast3=2.0000019949504804,
            c_slow=cs,
            c_slow_on=False,
            c_slow_range=heka.CSlowRange.OFF,
            rs=rs,
            rs_on=False,
            rs_tau=0,
            rs_alpha=0,
            f1=heka.Filter1Setting.BESSEL_100K,
            f1_str='Bessel 100 kHz',
            f2_type=heka.Filter2Type.BUTTERWORTH,
            f2_combi=10,
            f2_solo=10.050378152592119,
            f2_str='Butterworth 10 kHz combined, 10.05 kHz f2-only',
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:32:54.080843+00:00')
        self.check_sweep(series[1], '2026-12-04 11:32:54.184926+00:00')
        self.check_sweep(series[2], '2026-12-04 11:32:54.293859+00:00')

        # Traces, meta data
        labels = ['Imon-1', 'Vmon-1']
        units = [myokit.units.A, myokit.units.V]
        for i, sweep in enumerate(series):
            for j, (tr, label, unit) in enumerate(zip(sweep, labels, units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        tr, label, unit, n_samples=1200, duration=0.03,
                        c_slow=0, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        with WarningCollector() as c:
            self.check_against_reference(series, istatic=1)
        self.assertEqual(c.count(), 1)
        self.assertIn('not stored', c.text())

        # Check reading of stimulus
        stimulus = series.stimulus()
        self.check_stim_properties(stimulus, 'unit-test-1', 25e-6, 3, 0.1,
                                   1200, 0.04, all_segments_stored=False)
        channel = stimulus.da_channels()[0]
        self.assertTrue(channel.supported())
        self.assertEqual(channel.support_str(), 'Supported')
        self.assertEqual(channel.amplifier_mode(), heka.AmplifierMode.VC)
        self.assertEqual(channel.unit(), myokit.units.V)
        self.assertEqual(channel.zero_segment(), 0)

        self.assertEqual(len(channel), len(S1))
        for i, ref in enumerate(S1):
            with self.subTest(segment=1 + i):
                self.assertEqual(str(channel[i]), ref)

        # Check reconstructed V against recorded V
        with WarningCollector() as c:
            self.check_stim_reconstruction(series, 1, stimulus)
        self.assertGreater(c.count(), 1)
        self.assertIn('not stored', c.text())

        # Can't get protocol
        self.assertRaisesRegex(
            NotImplementedError, 'segments that are applied but not stored',
            series.da_protocol, 0)

    def test_run2(self):
        # Tests the second series in the file. Changes listed below
        #
        #  PGF     : unit-test-1
        #  Gain    : 5 mV/pA
        #  LJP     : 1.2 mV
        #  Vzero   : -3.4 mV
        #  Rs      : 27 MOhm
        #  Rs comp : 70%, tau 100 us  (but prediction at 40)
        #  Cs      : 15 pF
        #  Cs comp : On, auto range 30pF
        #  F1      : Bessel 10 kHz (set by Rs tau)
        #  F2      : Bessel 5 kHz
        #  Modified C-slow auto pulse settings: 6, 9, 4
        #

        # Series
        series = self.root[0].series('unit-test-1', 1)
        self.check_series(series, 'unit-test-1', 3,
                          '2026-12-04 11:33:30.702964+00:00')

        # Amplifier states
        rs = 27.00187050455457
        cs = 14.983847497876173
        kw = dict(
            vc_gain=5,
            v_off=-3.399999999999986,
            v_ljp=1.2,
            c_fast=0.00956867964291454,
            c_fast1=0.00478433982145727,
            c_fast2=0.00478433982145727,
            c_fast3=2.0000019949504804,
            c_slow=cs,
            c_slow_range=heka.CSlowRange.pF30,
            c_slow_pulse=(6, 9, 4),
            rs=rs,
            rs_tau=100,
            # Reported as 0.4 in PatchMaster too. Not sure if protocol wrong or
            # if stored wrong.
            rs_alpha=0.4,
            f1=heka.Filter1Setting.BESSEL_10K,
            f1_str='Bessel 10 kHz',
            f2_type=heka.Filter2Type.BESSEL,
            f2_combi=5,
            f2_solo=5.773502691896256,
            f2_str='Bessel 5 kHz combined, 5.77 kHz f2-only',
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:33:30.702964+00:00')
        self.check_sweep(series[1], '2026-12-04 11:33:30.807083+00:00')
        self.check_sweep(series[2], '2026-12-04 11:33:30.911294+00:00')

        # Traces, meta data
        labels = ['Imon-1', 'Vmon-1']
        units = [myokit.units.A, myokit.units.V]
        for i, sweep in enumerate(series):
            for j, (trace, label, unit) in enumerate(zip(sweep, labels,units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        trace, label, unit, n_samples=1200, duration=0.03,
                        c_slow=cs, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        with WarningCollector() as c:
            self.check_against_reference(series, istatic=2)
        self.assertEqual(c.count(), 1)
        self.assertIn('not stored', c.text())

    def test_run3(self):
        # Tests the third series in the file. Changes listed below
        #
        #  PGF     : unit-test-1
        #  Rs      : 30.8 MOhm
        #  Rs comp : 30%, tau 10 us  (prediction at same)
        #  Cs      : 56 pF
        #  Cs comp : On, auto range 100pF
        #  F1      : Bessel 10 kHz (set by Rs tau)
        #  F2      : Bessel 2.9 kHz
        #

        # Series
        series = self.root[0].series('unit-test-1', 2)
        self.check_series(series, 'unit-test-1', 3,
                          '2026-12-04 11:34:25.986433+00:00')

        # Amplifier states
        rs = 30.798668960544276
        cs = 56.13071275851399
        kw = dict(
            vc_gain=5,
            c_fast=3.2287840309115485,
            c_fast1=2.807762126623309,
            c_fast2=0.4210219042882397,
            c_fast3=7.500007310533873,
            c_slow=cs,
            c_slow_range=heka.CSlowRange.pF100,
            rs=rs,
            rs_tau=10,
            rs_alpha=0.2997473798469743,
            f1=heka.Filter1Setting.BESSEL_10K,
            f1_str='Bessel 10 kHz',
            f2_type=heka.Filter2Type.BESSEL,
            f2_combi=2.9,
            f2_solo=3.030218661045474,
            f2_str='Bessel 2.9 kHz combined, 3.03 kHz f2-only',
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:34:25.986433+00:00')
        self.check_sweep(series[1], '2026-12-04 11:34:26.090317+00:00')
        self.check_sweep(series[2], '2026-12-04 11:34:26.194353+00:00')

        # Traces, meta data
        labels = ['Imon-1', 'Vmon-1']
        units = [myokit.units.A, myokit.units.V]
        for i, sweep in enumerate(series):
            for j, (trace, label, unit) in enumerate(zip(sweep, labels,units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        trace, label, unit, n_samples=1200, duration=0.03,
                        c_slow=cs, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        with WarningCollector() as c:
            self.check_against_reference(series, istatic=3)
        self.assertEqual(c.count(), 1)
        self.assertIn('not stored', c.text())

    def test_run4(self):
        # Tests the fourth series in the file. Changes listed below
        #
        #  PGF     : unit-test-1
        #  Rs comp : 15%, tau 5 us  (prediction at same)
        #  Cs comp : On, auto range 1000pF
        #  F1      : Bessel 30 kHz (set by Rs tau)
        #

        # Series
        series = self.root[0].series('unit-test-1', 3)
        self.check_series(series, 'unit-test-1', 3,
                          '2026-12-04 11:35:45.671772+00:00')

        # Amplifier states
        rs = 30.80602244897537
        cs = 56.124020557866054
        kw = dict(
            vc_gain=5,
            c_fast=3.2287840309115485,
            c_fast1=2.807762126623309,
            c_fast2=0.4210219042882397,
            c_fast3=7.500007310533873,
            c_slow=cs,
            c_slow_range=heka.CSlowRange.pF1000,
            rs=rs,
            rs_tau=5,
            rs_alpha=0.14983791463160054,
            f1=heka.Filter1Setting.BESSEL_30K,
            f1_str='Bessel 30 kHz',
            f2_type=heka.Filter2Type.BESSEL,
            f2_combi=2.899999999999999,
            f2_solo=2.9136451490143345,
            f2_str='Bessel 2.9 kHz combined, 2.91 kHz f2-only',
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:35:45.671772+00:00')
        self.check_sweep(series[1], '2026-12-04 11:35:45.775809+00:00')
        self.check_sweep(series[2], '2026-12-04 11:35:45.879590+00:00')

        # Traces, meta data
        labels = ['Imon-1', 'Vmon-1']
        units = [myokit.units.A, myokit.units.V]
        for i, sweep in enumerate(series):
            for j, (trace, label, unit) in enumerate(zip(sweep, labels,units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        trace, label, unit, n_samples=1200, duration=0.03,
                        c_slow=cs, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        with WarningCollector() as c:
            self.check_against_reference(series, istatic=4)
        self.assertEqual(c.count(), 1)
        self.assertIn('not stored', c.text())

    def test_run5(self):
        # Tests the fith series in the file. Changes listed below
        #
        #  PGF     : unit-test-1
        #  Rs comp : 5%, tau 2 us  (prediction at same)
        #  F1      : HQ 30 kHz (set by Rs tau)
        #  Fs      : Fast
        #

        # Series
        series = self.root[0].series('unit-test-1', 4)
        self.check_series(series, 'unit-test-1', 3,
                          '2026-12-04 11:35:57.620459+00:00')

        # Amplifier states
        rs = 30.80602244897537
        cs = 56.124020557866054
        kw = dict(
            vc_gain=5,
            c_fast=3.2287840309115485,
            c_fast1=2.807762126623309,
            c_fast2=0.4210219042882397,
            c_fast3=7.500007310533873,
            c_slow=cs,
            c_slow_range=heka.CSlowRange.pF1000,
            rs=rs,
            rs_tau=2,
            rs_alpha=0.049698714258996225,
            f1=heka.Filter1Setting.HQ_30K,
            f1_str='HQ 30 kHz',
            f2_type=heka.Filter2Type.BESSEL,
            f2_combi=2.899999999999999,
            f2_solo=2.9136451490143345,
            f2_str='Bessel 2.9 kHz combined, 2.91 kHz f2-only',
            fs=heka.StimulusFilterSetting.BW2,
            fs_str='Bessel 2 us (off)'
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:35:57.620459+00:00')
        self.check_sweep(series[1], '2026-12-04 11:35:57.724830+00:00')
        self.check_sweep(series[2], '2026-12-04 11:35:57.829061+00:00')

        # Traces, meta data
        labels = ['Imon-1', 'Vmon-1']
        units = [myokit.units.A, myokit.units.V]
        for i, sweep in enumerate(series):
            for j, (trace, label, unit) in enumerate(zip(sweep, labels,units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        trace, label, unit, n_samples=1200, duration=0.03,
                        c_slow=cs, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        with WarningCollector() as c:
            self.check_against_reference(series, istatic=5)
        self.assertEqual(c.count(), 1)
        self.assertIn('not stored', c.text())

    def test_run6(self):
        #  Check unit-test-2, Current clamp

        # Series
        series = self.root[0].series('unit-test-2', 0)

        self.check_series(
            series, 'unit-test-2', 1,
            '2026-12-04 11:36:15.890344+00:00',
            channel_names=('Vmon-1', 'Imon-1'),
            channel_units=(myokit.units.V, myokit.units.A),
            da_names=('Stim-1',),
            da_units=(myokit.units.nA,))

        # Amplifier states
        rs = 30.814035731633744
        cs = 56.124020557866054
        kw = dict(
            vc_gain=5.0,
            c_fast=3.23074155322939,
            c_fast1=2.807765067680587,
            c_fast2=0.4229764855488028,
            c_fast3=7.500007310533873,
            c_slow=cs,
            c_slow_on=False,
            c_slow_range=heka.CSlowRange.OFF,
            rs=rs,
            rs_on=False,
            rs_tau=0,
            rs_alpha=0,
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:36:15.890344+00:00')

        # Traces, meta data
        labels = ['Vmon-1', 'Imon-1']
        units = [myokit.units.V, myokit.units.A]
        for i, sweep in enumerate(series):
            for j, (tr, label, unit) in enumerate(zip(sweep, labels, units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        tr, label, unit, n_samples=600, duration=0.03,
                        c_slow=0, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        self.check_against_reference(series, istatic=6, vclamp=False)

        # Check reading of stimulus
        stimulus = series.stimulus()
        self.check_stim_properties(
            stimulus, 'unit-test-2', 50e-6, 1, 0, 600, 0.03)
        channel = stimulus.da_channels()[0]
        self.assertTrue(channel.supported())
        self.assertEqual(channel.support_str(), 'Supported')
        self.assertEqual(channel.amplifier_mode(), heka.AmplifierMode.CC)
        self.assertEqual(channel.unit(), myokit.units.nA)
        self.assertEqual(channel.zero_segment(), 0)

        self.assertEqual(len(channel), len(S2))
        for i, ref in enumerate(S2):
            with self.subTest(segment=1 + i):
                self.assertEqual(str(channel[i]), ref)

        # Check reconstructed V against recorded V
        self.check_stim_reconstruction(series, 1, stimulus)

    def test_run7(self):
        #  Check unit-test-3, Variable durations

        # Series
        series = self.root[0].series('unit-test-3', 0)

        self.check_series(
            series, 'unit-test-3', 4,
            '2026-12-04 11:36:33.702997+00:00',
            equal_length_sweeps=False)

        # Amplifier states
        rs = 30.80602244897537
        cs = 56.124020557866054
        kw = dict(
            vc_gain=5.0,
            c_fast=3.2287840309115485,
            c_fast1=2.807762126623309,
            c_fast2=0.4210219042882397,
            c_fast3=7.500007310533873,
            c_slow=cs,
            c_slow_range=heka.CSlowRange.pF1000,
            rs=rs,
            rs_on=False,
            rs_tau=0,
            rs_alpha=0,
        )
        self.check_amp_state(series.amplifier_state(), **kw)

        # Check first in multi-amp array matches
        multiple = series.amplifier_states()
        self.assertEqual(len(multiple), 2)
        with self.subTest(amplifier_states_index=0):
            self.check_amp_state(multiple[0], **kw)

        # Check second does not
        self.assertAmpStatesDifferent(*multiple)

        # Sweeps (meta data)
        self.check_sweep(series[0], '2026-12-04 11:36:33.702997+00:00')
        self.check_sweep(series[1], '2026-12-04 11:36:34.209510+00:00')
        self.check_sweep(series[2], '2026-12-04 11:36:34.715926+00:00')
        self.check_sweep(series[3], '2026-12-04 11:36:35.222716+00:00')

        # Traces, meta data
        labels = ['Imon-1', 'Vmon-1']
        units = [myokit.units.A, myokit.units.V]
        ns = [50, 60, 70, 80]
        ts = [0.05, 0.06, 0.07, 0.08]
        for i, sweep in enumerate(series):
            for j, (tr, label, unit) in enumerate(zip(sweep, labels, units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        tr, label, unit, n_samples=ns[i], duration=ts[i],
                        c_slow=cs, r_series=rs,
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )

        # Numerically check against static reference
        self.check_against_reference(series, istatic=7)

        # Check reading of stimulus
        stimulus = series.stimulus()
        self.check_stim_properties(
            stimulus, 'unit-test-3', 1e-3, 4, 0.5, ns, ts)
        channel = stimulus.da_channels()[0]
        self.assertTrue(channel.supported())
        self.assertEqual(channel.support_str(), 'Supported')
        self.assertEqual(channel.amplifier_mode(), heka.AmplifierMode.VC)
        self.assertEqual(channel.unit(), myokit.units.V)
        self.assertEqual(channel.zero_segment(), 0)

        self.assertEqual(len(channel), len(S3))
        for i, ref in enumerate(S3):
            with self.subTest(segment=1 + i):
                self.assertEqual(str(channel[i]), ref)

        # Check reconstructed V against recorded V
        self.check_stim_reconstruction(series, 1, stimulus)

        # Check protocol against static version
        p = series.da_protocol(0)
        self.assertIsInstance(p, myokit.Protocol)
        self.assertEqual(p.code(), P3)

    def test_run8(self):
        #  Check unit-test-8, Increments

        # Series
        series = self.root[0].series('unit-test-4', 0)
        self.check_series(
            series, 'unit-test-4', 8,
            '2026-12-04 11:36:55.888227+00:00',
            da_names=[], da_units=[])

        # Check reading of stimulus
        stimulus = series.stimulus()
        self.check_stim_properties(
            stimulus, 'unit-test-4', 1e-3, 8, 0.2, 140, .14)
        channel = stimulus.da_channels()[0]
        self.assertFalse(channel.supported())
        self.assertIn('Ramp', channel.support_str())
        self.assertEqual(channel.amplifier_mode(), heka.AmplifierMode.VC)
        self.assertEqual(channel.unit(), myokit.units.V)
        self.assertEqual(channel.zero_segment(), 0)

        self.assertEqual(len(channel), len(S4))
        for i, ref in enumerate(S4):
            #with self.subTest(segment=1 + i):
            self.assertEqual(str(channel[i]), ref)

        # Numerically check against static reference
        self.check_against_reference(series, istatic=8)

    def test_run9(self):
        #  Check unit-test-9, Incomplete

        # Series
        series = self.root[0].series('unit-test-5', 0)
        self.check_series(
            series, 'unit-test-5', 8,
            '2026-12-04 11:37:27.162555+00:00',
            complete=False, da_names=[], da_units=[])
        self.assertEqual(
            str(series), 'unit-test-5 (partial: 8 out of 10 sweeps)')
        self.assertEqual(len(series), 8)

        # Numerically check against static reference
        self.check_against_reference(series, istatic=9)


if __name__ == '__main__':
    unittest.main()
