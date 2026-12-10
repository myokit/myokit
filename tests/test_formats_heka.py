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


S1 = ('Constant, duration fixed at 0.01, value fixed at 0.0.',
      'Constant, duration fixed at 0.01,'
      ' value increase from -0.04 with step 0.01.',
      'Constant, duration fixed at 0.01, value fixed at 0.01, not stored.',
      'Constant, duration fixed at 0.01, value fixed at 0.0.')


class HekaTestSuite:
    """
    Tests the HEKA format reader using a specially designed set of "pulses" and
    protocols.
    """
    path = None

    def check_root(self, root, version_str, time_str, tz_str):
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

    def check_against_reference(self, series, iseries, tol=2e-4, vclamp=True):
        """ Compare with reference file created with original software """

        path = self.path.parent / f'{self.path.stem}_series_{iseries + 1}.zip'
        d = myokit.DataLog.load(path).npview()
        fs = [1e12, 1e3] if vclamp else [1e3, 1e12]
        for i, sweep in enumerate(series):
            for j, trace in enumerate(sweep):
                x = (d[f'ch{j}', i] - trace.values()) * fs[j]
                self.assertLess(np.max(np.abs(x)), 2e-4)

        ta = d.time()
        tb = trace.times()
        # Remove silly offsets if present
        tb -= tb[0]
        self.assertLess(np.max(np.abs(ta - tb)), 1e-15)

    def check_stim_properties(
            self, stimulus, label, sampling_interval,
            sweep_count, sweep_interval, sweep_durations, sweep_samples,
            all_segments_stored=True, supported_channel=0):
        """ Check the main properties of a stimulus (sweep count etc). """
        if not isinstance(sweep_durations, collections.abc.Sequence):
            sweep_durations = [sweep_durations] * sweep_count
        if not isinstance(sweep_samples, collections.abc.Sequence):
            sweep_samples = [sweep_samples] * sweep_count

        self.assertEqual(stimulus.label(), label)
        self.assertEqual(stimulus.sampling_interval(), sampling_interval)
        self.assertEqual(stimulus.sweep_count(), sweep_count)
        self.assertEqual(stimulus.sweep_interval(), sweep_interval)
        self.assertEqual(list(stimulus.sweep_durations()), sweep_durations)
        self.assertEqual(list(stimulus.sweep_samples()), sweep_samples)
        self.assertEqual(stimulus.all_segments_stored(), all_segments_stored)
        if supported_channel is None:
            self.assertIsNone(stimulus.supported_channel())
        else:
            self.assertIs(
                stimulus.supported_channel(), stimulus[supported_channel])


class HekTestSet1(HekaTestSuite, unittest.TestCase):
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
            'UTC')

    def test_group(self):
        # There should only be one group (checked by check_root)
        self.check_group(self.root[0], 'E-261', 261)

    def test_run1(self):
        # Tests the first series in the file.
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
        iseries = 0
        series = self.root[0].series('unit-test-1', iseries)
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

        # Numerically check against reference
        self.check_against_reference(series, iseries)

        # Check reading of stimulus
        stimulus = series.stimulus()
        self.check_stim_properties(stimulus, 'unit-test-1', 25e-6, 3, 0.1,
                                   0.04, 1200, all_segments_stored=False)
        channel = stimulus.supported_channel()
        self.assertTrue(channel.supported())
        self.assertEqual(channel.support_str(), 'Supported')
        self.assertEqual(channel.amplifier_mode(), heka.AmplifierMode.VC)
        self.assertEqual(channel.unit(), myokit.units.V)
        self.assertEqual(channel.zero_segment(), 0)

        self.assertEqual(len(channel), len(S1))
        for i, ref in enumerate(S1):
            with self.subTest(segment=1 + i):
                self.assertEqual(str(channel[i]), ref)

        ##############

        #print(series.da_protocol())


        # Check interpretation of stimulus


        import matplotlib.pyplot as plt
        fig = plt.figure()
        ax = fig.add_subplot()

        ts, vs = series.channel(1)
        for t, v in zip(ts, vs):
            ax.plot(t, v, 'k')
            print(v)

        ts, vs = stimulus.reconstruction()
        for t, v in zip(ts, vs):
            ax.plot(t, v, 'x')
            pass
        plt.show()


        #for ssweep, csweep in zip(series, channel):
        #    print(ssweep[1].values())
        #    print()




        #self.check_stim_values(channel, series, 1)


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
        iseries = 1
        series = self.root[0].series('unit-test-1', iseries)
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

        # Numerically check against reference
        self.check_against_reference(series, iseries)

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
        iseries = 2
        series = self.root[0].series('unit-test-1', iseries)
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

    def test_run4(self):
        # Tests the fourth series in the file. Changes listed below
        #
        #  PGF     : unit-test-1
        #  Rs comp : 15%, tau 5 us  (prediction at same)
        #  Cs comp : On, auto range 1000pF
        #  F1      : Bessel 30 kHz (set by Rs tau)
        #

        # Series
        iseries = 3
        series = self.root[0].series('unit-test-1', iseries)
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

        # Numerically check against reference
        self.check_against_reference(series, iseries)

    def test_run5(self):
        # Tests the fith series in the file. Changes listed below
        #
        #  PGF     : unit-test-1
        #  Rs comp : 5%, tau 2 us  (prediction at same)
        #  F1      : HQ 30 kHz (set by Rs tau)
        #  Fs      : Fast
        #

        # Series
        iseries = 4
        series = self.root[0].series('unit-test-1', iseries)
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

        # Numerically check against reference
        self.check_against_reference(series, iseries)



        '''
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
