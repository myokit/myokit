#!/usr/bin/env python3
#
# Tests the HEKA format module.
#
# This file is part of Myokit.
# See https://github.com/myokit/myokit for copyright, sharing, and licensing.
#
import datetime
import unittest

#import numpy as np
from shared import DIR_DATA, WarningCollector

import myokit
import myokit.formats
import myokit.formats.heka as heka


class HekaTestSuite:
    """
    Tests the HEKA format reader using a specially designed set of "pulses" and
    protocols.
    """
    path_dat = None
    path_mat = None

    def check_root(self, root, version_str, time_str, tz_str):
        """
        Checks the methods of the PatchMasterFile (i.e. info stored in the
        "root" of the tree.
        """

        # Test path
        self.assertEqual(root.path(), str(self.path_dat))
        with WarningCollector() as c:
            self.assertEqual(root.filename(), self.path_dat.name)
        self.assertIn('eprecated', c.text())

        # Test version
        self.assertEqual(root.version(), version_str)

        # Test time
        self.assertIsInstance(root.time(), datetime.datetime)
        self.assertEqual(str(root.time()), time_str)
        self.assertEqual(str(root.time().tzinfo), tz_str)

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

        # Test complete_series iterator
        #TODO: Changing-duration segment is not read correctly
        #for x in group.complete_series():
        #    print(x)
        # Error in test file
        #x = list(group.series())
        #y = list(group.complete_series())
        #self.assertEqual(x, y)

    def check_series(
            self, series, label, ns, time_str, tz_str='UTC',
            channel_names=('Imon-1', 'Vmon-1'),
            channel_units=(myokit.units.A, myokit.units.V),
            da_names=('Stim-DA', ),
            da_units=(myokit.units.V, ),
            complete=True,
            equal_length_sweeps=True):
        """
        Checks meta data of a series, assuming 2 traces by default.
        """

        # Label, ns, string
        self.assertEqual(series.label(), label)
        self.assertEqual(series.sweep_count(), ns)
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
        self.assertEqual(len(series), ns)

    def check_sweep(self, sweep, time_str, label='', nc=2):
        """ Checks meta-data of a sweep. """

        self.assertEqual(str(sweep.time()), time_str)
        self.assertEqual(sweep.label(), label)
        self.assertEqual(len(sweep), nc)

        # TODO sweep.duration()

    def assertFlequal(self, a, b):
        if not myokit.float.eq(a, b):
            raise AssertionError(f'{a} != {b}')

    def check_amp_state(
            self, state, c_fast, c_fast1, c_fast2, c_fast3, c_slow,
            rs, rs_alpha, rs_beta=None,
            vc_gain=1, cc_gain=1, v_hold=0, i_hold=0, v_off=0, v_ljp=0,
            c_fast_on=True, c_slow_on=True, c_slow_range=heka.CSlowRange.pF100,
            c_slow_auto=(5, 10, 8),
            rs_on=True, rs_tau=0.1,
            f1=heka.Filter1Setting.BESSEL_10K,
            f1_str='Bessel 10 kHz',
            f2_type=heka.Filter2Type.BESSEL,
            f2_combi=1, # TODO
            f2_solo=1,  # TODO
            f2_str='',  # TODO
            fs=heka.StimulusFilterSetting.BW20,
            fs_str='Bessel 20 us (on)',
            ):
        """ Checks an AmplifierState against known values. """

        # Set beta to alpha unless specified
        if rs_beta is None:
            rs_beta = rs_alpha

        self.assertEqual(state.current_gain(), vc_gain)
        self.assertEqual(state.current_clamp_stimulus_gain(), cc_gain)

        self.assertEqual(state.v_hold(), v_hold)
        self.assertEqual(state.v_off(), v_off)
        self.assertEqual(state.ljp(), v_ljp)
        self.assertEqual(state.i_hold(), i_hold)

        self.assertEqual(state.c_fast_enabled(), c_fast_on)
        self.assertEqual(state.c_fast(), c_fast)
        self.assertEqual(state.c_fast_detailed(), (c_fast1, c_fast2, c_fast3))

        self.assertEqual(state.c_slow(), c_slow)
        self.assertEqual(state.c_slow_enabled(), c_slow_on)
        self.assertEqual(state.c_slow_range(), c_slow_range)
        self.assertEqual(state.c_slow_auto_settings(), c_slow_auto)

        self.assertEqual(state.r_series(), rs)
        self.assertEqual(state.r_series_fraction(), 0)
        self.assertEqual(state.r_series_enabled(), rs_on)
        self.assertEqual(state.r_series_tau(), rs_tau)
        # TODO prediction

        self.assertEqual(state.filter1(), f1)
        self.assertEqual(state.filter1_str(), f1_str)
        self.assertEqual(state.filter2(), (f2_type, f2_combi, f2_solo))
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
        # TODO prediction

        eq &= a.filter1_str() == b.filter1_str()
        eq &= a.filter2_str() == b.filter2_str()
        eq &= a.stimulus_filter_str() == b.stimulus_filter_str()

        if eq:
            raise AssertionError('Amplifier states not different')

    def check_trace(
            self, trace, label, value_unit, n_samples, duration,
            c_slow, r_seal, r_series, r_pipette):
        """ Checks meta data for a trace. """

        self.assertEqual(trace.label(), label)
        self.assertEqual(trace.value_unit(), value_unit)
        self.assertEqual(trace.count_samples(), n_samples)
        self.assertFlequal(trace.duration(), duration)

        self.assertFlequal(trace.c_slow(), c_slow)
        self.assertFlequal(trace.r_series(), r_series)
        self.assertFlequal(trace.r_seal(), r_seal)
        self.assertFlequal(trace.r_pipette(), r_pipette)




class HekTestSet1(HekaTestSuite, unittest.TestCase):
    """
    First run of the suite, on the double amp in Utrecht.

    System: OS X El Capitan 10.11.6, iMac 27" mid 2010, 3.2 GHz Intel Core i3
    Amp: Double patch clamp EPC 10 plus

    Values validated against those shown in Parameters window.
    """
    path_dat = DIR_DATA / 'heka' / '20261204_04.dat'
    path_mat = DIR_DATA / 'heka' / '20261204_04.mat'

    @classmethod
    def setUpClass(cls):
        cls.root = heka.PatchMasterFile(cls.path_dat)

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
            'UTC')

    def test_group(self):
        # There should only be one group (checked by check_root)
        self.check_group(self.root[0], 'E-261', 261)

    def test_run1(self):

        # Series
        series = self.root[0].series('unit-test-1', 0)
        self.check_series(series, 'unit-test-1', 3,
                          '2026-12-04 11:32:54.080843+00:00')

        # Amplifier states
        kw = dict(
            vc_gain=0.5,
            c_fast=0.00956867964291454,
            c_fast1=0.00478433982145727,
            c_fast2=0.00478433982145727,
            c_fast3=2.0000019949504804,
            c_slow=50,
            c_slow_on=False,
            c_slow_range=heka.CSlowRange.OFF,
            rs=20.00158481169077,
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
            for j, (trace, label, unit) in enumerate(zip(sweep, labels,units)):
                with self.subTest(series=i, sweep=j):
                    self.check_trace(
                        trace, label, unit, n_samples=1200, duration=0.03,
                        c_slow=0,                    # Confirmed value
                        r_series=20.00158481169077,  # Confirmed value
                        r_seal=92.34098484513366,    # Confirmed value
                        r_pipette=0,                 # Confirmed value
                    )



        '''

        # Test run2
        s = group.series('unit-test-1', 1)
        self.assertEqual(str(s), 'unit-test-1 (3 sweeps)')

        # Test run3
        s = group.series('unit-test-1', 2)
        self.assertEqual(str(s), 'unit-test-1 (3 sweeps)')

        # Test run4
        s = group.series('unit-test-1', 3)
        self.assertEqual(str(s), 'unit-test-1 (3 sweeps)')

        # Test run5
        s = group.series('unit-test-1', 4)
        self.assertEqual(str(s), 'unit-test-1 (3 sweeps)')

        # Test run6: CC
        s = group.series('unit-test-2', 0)
        self.assertEqual(str(s), 'unit-test-2 (1 sweeps)')

        # Test run7:
        s = group.series('unit-test-3', 0)
        self.assertEqual(str(s), 'unit-test-3 (4 sweeps)')

        # Test run8: Crazy protocol
        s = group.series('unit-test-4', 0)
        self.assertEqual(str(s), 'unit-test-4 (8 sweeps)')

        # Test run9: Incomplete run
        s = group.series('unit-test-5', 0)
        self.assertEqual(str(s), 'unit-test-5 (partial: 1 out of 10 sweeps)')






    '''


if __name__ == '__main__':
    unittest.main()
