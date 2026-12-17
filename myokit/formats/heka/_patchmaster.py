#
# This module reads files in HEKA Patchmaster format.
#
# Notes:
#  - HEKA publishes a lot of information about its file format on its FTP
#    server: server.hekahome.de
#    This can be accessed using name and password "anonymous".
#    Unfortunately, it describes all of the fields and gives their names, but
#    gives very little guidance on how to interpret them.
#  - However, PatchMaster is quite "close to the bone", so a lot can be learned
#    from the manual. In particular:
#      - Section 10.9. Channel Settings for DA Output and AD Input
#      - Section 10.10. Segments
#      - Chapter 14. Parameters Window
#  - At the moment, the code interprets "BYTE" in HEKA terms as a "signed char"
#    or 'b': https://docs.python.org/3/library/struct.html#format-characters
#    However, for most fields unsigned would have been more sensible, so maybe
#    it's that?
#  - Series resistance prediction percentage is not stored separately in the
#    Patchmaster file. In addition, the value stored seems to be either
#    percentage compensation or prediction, without much consistency.
#  - There are several protocol options, mostly aimed at spectoscropy, which
#    are not supported (sine, square, and chirp wave)
#
# This file is part of Myokit.
# See https://github.com/myokit/myokit for copyright, sharing, and licensing.
#
import datetime
import enum
import pathlib
import struct
import warnings

import numpy as np

import myokit


#
# From DataFile_v9.txt
# (* BundleHeader   = RECORD *)
# oSignature        =   0;    (* ARRAY[0..7] OF CHAR *)
# oVersion          =   8;    (* ARRAY[0..31] OF CHAR *)
# oTime             =  40;    (* LONGREAL *)
# oItems            =  48;    (* INT32 *)
# oIsLittleEndian   =  52;    (* BOOLEAN *)
# oReserved         =  53;    (* ARRAY[0..10] OF CHAR *)
# oBundleItems      =  64;    (* ARRAY[0..11] OF BundleItem *)
# BundleHeaderSize  = 256;      (* = 32 * 8 *)
#
# (* BundleItem     = RECORD *)
# oStart            =   0;    (* INT32 *)
# oLength           =   4;    (* INT32 *)
# oExtension        =   8;    (* ARRAY[0..7] OF CHAR *)
# BundleItemSize    =  16;      (* = 2 * 8 *)
#
# See also Manual 14.1.1 Root
#
class PatchMasterFile:
    """
    Provides read-only access to data stored in HEKA PatchMaster ("bundle")
    files (``.dat``), stored at ``path``.

    Data loading is "lazy", meaning that data is only read when requested. This
    means the file stays open, and so :meth:`close()` must be called after
    using a `PatchMasterFile`. To ensure this happens, use ``with``::

        with PatchMasterFile('my-file.dat') as f:
            for group in f:
                print(group.label)

    Each file contains a hierarchy of :class:`Group`, :class:`Series`,
    :class:`Sweep` and :class:`Trace` objects. For example, each "group" might
    represent a single cell, and each "series" will be a protocol (called a
    "stimulus") run on that cell. Groups are named by the user. Series are
    named after the "stimulus" they run. Sweeps are usually unnamed (although
    they do have a ``label`` property), and traces (channels) are named by the
    user.

    To access groups, index them by integer, or use the :meth:`group` method to
    find the first group with a given label::

        with PatchMasterFile('my-file.dat') as f:
            group_0 = f[0]
            group_x = f.group('Experiment X')

    Series, sweeps, and traces are accessed with integers::

        with PatchMasterFile('my-file.dat') as f:
            group = f.group('Experiment X')
            series = group[0]
            sweep = series[0]
            trace = sweep[0]

    Each object in the hierarchy can be iterated over::

        with PatchMasterFile('my-file.dat') as f:
            for group in f:
                for series in group:
                    for sweep in series:
                        for trace in sweep:
                            ...

    To see only completed series (where all sweeps were run to finish), use::

        with PatchMasterFile('my-file.dat') as f:
            for group in f:
                for series in group.complete_series():
                    ...

    The :class:`Series` class implements the
    :class:`myokit.formats.SweepSource` interface::

        with PatchMasterFile('my-file.dat') as f:
            for group in f:
                for series in group.complete_series():
                    log = series.log()

    """
    def __init__(self, path=None, *, filepath=None):

        # Arg "filepath" is deprecated since 2026-10-30
        # When removing, remove =None too, as path can no longer be None.
        if filepath is not None:
            if path is None:
                warnings.warn(
                    'The PatchMasterFile argument "filepath" is deprecated.'
                    ' Please use "path" instead.')
                path = filepath
            else:
                raise ValueError(
                    'The PatchMasterFile argument "filepath" is a deprecated'
                    ' alias of "path" and should not be set when "path" is'
                    ' set.')
        self._path = pathlib.Path(path).absolute()

        # File format version
        self._version = None

        # File handle
        self._handle = f = open(self._path, 'rb')  # noqa: SIM115

        # Check that this is a "bundle" file.
        sig = f.read(8).decode(_ENC)
        if sig[:4] != 'DAT2':  # pragma: no cover
            if sig[:4] == 'DATA ':
                raise NotImplementedError(
                    'Older version not supported.')
            elif sig[:4] == 'DAT1':
                raise NotImplementedError(
                    'Only bundle files are supported.')
            raise NotImplementedError(
                'Older version or not recognized as HEKA PatchMaster'
                ' format.')

        # Read remaining bundle header

        # Version number and software time
        self._version = f.read(32).decode(_ENC)
        try:
            self._version = self._version[:self._version.index('\x00')]
        except ValueError:  # pragma: no cover
            pass

        if not self._version.startswith('v2x'):  # pragma: no cover
            warnings.warn(
                f'Untested PatchMaster format version {self._version}.')

        # Endianness
        f.seek(52)
        is_little_endian = struct.unpack('?', f.read(1))
        r = EndianAwareReader(f, is_little_endian)

        # Last time this file was opened for modification
        f.seek(40)
        self._time = r.time()

        # Number of valid bundle items
        # Note: Unsigned would make more sense?
        n_items = r.read('i')[0]    # noqa: F841

        # Skip endianness and "reserved" bits
        f.seek(12, 1)  # 1 = offset from current position

        # Read bundle items
        self._items = {
            '.dat': None,  # Raw data file
            '.pul': None,  # Pulsed Tree file --> Acquisition parameters
                           # and pointer to raw data.
            '.pgf': None,  # Stimulus template Tree file --> Information on the
                           # stimulus protocols.
            '.sol': None,  # Solutions Tree file
            '.onl': None,  # Analysis Tree file
            '.mth': None,  # Method file
            '.mrk': None,  # Marker file
            '.amp': None,  # Amplifier (when multiple amplifiers are used)
            '.txt': None,  # Notebook
        }
        self._f_onl = None    # Analysis file
        for i in range(12):
            start = r.read('i')[0]  # Again, unsigned would make sense
            size = r.read('i')[0]
            ext = r.str(8)
            if size == 0:
                continue

            try:
                item = self._items.get(ext)
            except KeyError:        # pragma: no cover
                raise NotImplementedError(
                    f'Unsupported bundle item: {ext}')
            if item is not None:    # pragma: no cover
                raise ValueError(
                    'Invalid or unsupported file. Bundle item appears more'
                    f' than once: {ext}')
            self._items[ext] = (start, size)

        # Read amplifier tree
        self._amp_tree = None
        if self._items['.amp'] is not None:
            f.seek(self._items['.amp'][0])
            self._amp_tree = TreeNode.read(
                self, f, (AmplifierFile, AmplifierSeries, AmplifierStateRecord)
            )

        # Read stimulus tree
        f.seek(self._items['.pgf'][0])
        self._stimulus_tree = TreeNode.read(
            self, f, (StimulusFile, Stimulus, StimulusChannel, Segment))

        # Read pulsed tree
        f.seek(self._items['.pul'][0])
        self._pulsed_tree = TreeNode.read(
            self, f, (PulsedFile, Group, Series, Sweep, Trace))

    def __enter__(self):
        return self

    def __exit__(self, type, value, tb):
        self._handle.close()

    def __iter__(self):
        return iter(self._pulsed_tree)

    def __len__(self):
        return len(self._pulsed_tree)

    def __getitem__(self, subscript):
        return self._pulsed_tree.__getitem__(subscript)

    def amplifier_tree(self):
        """
        Returns this file's amplifier tree (an :class:`AmplifierFile` object),
        or None.
        """
        return self._amp_tree

    def close(self):
        """
        Closes this file: no new data can be read once this has been called.
        """
        self._handle.close()

    def filename(self):
        """ Deprecated method: Returns this PatchMasterFile's filename. """
        # Deprecated since 2026-10-30
        warnings.warn(
            'The method PatchMasterFile.filename is deprecated and will be'
            ' removed in future versions of Myokit.')
        return self._path.name

    def group(self, label):
        """ Returns the first :class`Group` matching the given ``label``. """
        for g in self:
            if g.label() == label:
                return g
        raise KeyError(f'Group not found: {label}')

    def path(self):
        """ Returns the path to this PatchMaster file, as a string. """
        return str(self._path)

    def pulsed_tree(self):
        """
        Returns this file's "pulsed file" tree (a :class:`PulsedFile` object).

        Instead of using this method, its children can be accessed directly by
        iterating over this :class:`PatchMasterFile` instead.
        """
        return self._pulsed_tree

    def stimulus_tree(self):
        """
        Returns this file's stimulus tree (a :class:`StimulusFile` object).
        """
        return self._stimulus_tree

    def time(self):
        """
        Returns the time this file was last opened for modification, as a
        ``datetime``.
        """
        return self._time

    def version(self):
        """ Returns this file's version number (as a string). """
        return self._version


class EndianAwareReader:
    """
    Used by :class:`PatchmasterFile` and its supporting classes when reading
    from an open file handle that may be either big or little endian.

    This class may be useful when extending the patchmaster file reading, or to
    read other HEKA formats. To read a patchmaster file, use the
    ``PatchMasterFile`` class.
    """

    def __init__(self, handle, is_little_endian):
        self._f = handle
        self._e = '<' if is_little_endian else '>'

    def read(self, form):
        """ Read and unpack using the struct format ``form``. """
        return struct.unpack(
            self._e + form, self._f.read(struct.calcsize(form)))

    def read1(self, form):
        """
        Returns the first item from a call to ``read(form)``.

        This is useful for the many cases where a single number is read.
        """
        return self.read(form)[0]

    def str(self, size):
        """ Read and unpack a string of at most length ``size``. """
        b = struct.unpack(f'{size}s', self._f.read(size))[0]
        b = b.decode(_ENC)
        try:
            return b[:b.index('\x00')]
        except ValueError:  # pragma: no cover
            return b

    def time(self):
        """
        Reads a time in HEKA's seconds-since-1990 format, converts it, and
        returns a ``datetime`` object.
        """
        t = struct.unpack(f'{self._e}d', self._f.read(8))[0]
        return datetime.datetime.fromtimestamp(t + _ts_1990, tz=_tz)


class TreeNode:
    """
    Base class for objects within a PatchMaster file that form a tree.

    This class may be useful when extending the patchmaster file reading, or to
    read other HEKA formats. To read a patchmaster file, use the
    ``PatchMasterFile`` class.

    For subclasses:

    When reading a file, :class:`TreeNode` objects will be created by (1)
    calling the constructor with a ``parent`` but no children. (2) Calling the
    method :meth:`_read_properties` which should read record properties from
    the open file handle and update the ``TreeNode`` accordingly. (3) Calling
    the method :meth:`_read_finalize`, which can handle any actions that
    require children to have been added.
    """
    def __init__(self, parent):
        self._parent = parent
        self._children = []
        try:
            self._pmfile = parent._pmfile
        except AttributeError:
            self._pmfile = parent

    def __len__(self):
        return len(self._children)

    def __getitem__(self, key):
        return self._children[key]

    def __iter__(self):
        return iter(self._children)

    def parent(self):
        """ Returns this tree TreeNode's parent. """
        return self._parent

    @staticmethod
    def read(pfile, handle, levels):
        """
        Reads a full HEKA "Tree" structure.

        Arguments:

        ``pfile``
            A :class:`PatchMasterFile`.
        ``handle``
            An file handle, open at the tree root.
        ``levels``
            The classes to use for each tree level.

        Returns a TreeNode representing the tree's root.
        """
        # Get endianness
        m = handle.read(4).decode(_ENC)
        if m == 'Tree':  # pragma: no cover
            is_little_endian = False
        elif m == 'eerT':
            is_little_endian = True
        else:  # pragma: no cover
            raise ValueError(
                'Invalid or unsupported file: Unable to read tree.')
        reader = EndianAwareReader(handle, is_little_endian)

        # Number of levels in this tree
        n = reader.read1('i')
        sizes = reader.read(n * 'i')
        assert n == len(levels), 'Unexpected number of levels in tree'

        # Go!
        return TreeNode._read(pfile, handle, reader, levels, sizes)

    @staticmethod
    def _read(parent, handle, reader, levels, sizes, depth=0):
        """
        Recursively reads a node and its children.

        Arguments:

        ``parent``
            The parent node to the one being read. For the root object,
            ``parent`` is the :class:`PatchMasterFile`.
        ``handle``
            A file handle, open at the record contents.
        ``reader``
            A :class:`Reader` object using the handle.
        ``levels``
            A list of classes to use for each level. The current level is
            ``levels[depth]``.
        ``sizes``
            A list of record contents sizes. The current record size is
            ``sizes[depth]``.
        ``depth``
            The current level being read.

        """
        # Create node
        node = levels[depth](parent)

        # Read properties
        pos = handle.tell()
        node._read_properties(handle, reader)

        # Add kids
        handle.seek(pos + sizes[depth])
        n = reader.read1('i')
        for i in range(n):
            node._children.append(TreeNode._read(
                node, handle, reader, levels, sizes, depth + 1))

        # Finalize and return
        node._read_finalize()
        return node

    def _read_properties(self, handle, reader):
        """
        Reads information from the file ``handle``, open at this node's record
        start, and sets any properties not relating to the node's children.

        For arguments meanings, see :meth:`_read`.
        """

    def _read_finalize(self):
        """
        Performs any initialization actions that require children to have
        already been set.
        """


#
# From PulsedFile_v9.txt
# RoVersion            =   0; (* INT32 *)
# RoMark               =   4; (* INT32 *)
# RoVersionName        =   8; (* String32Type *)
# RoAuxFileName        =  40; (* String80Type *)
# RoRootText           = 120; (* String400Type *)
# RoStartTime          = 520; (* LONGREAL *)
# RoMaxSamples         = 528; (* INT32 *)
# RoCRC                = 532; (* CARD32 *)
# RoFeatures           = 536; (* SET16 *)
#   RoFiller1         = 538; (* INT16 *)
#   RoFiller2         = 540; (* INT32 *)
# RoTcEnumerator       = 544; (* ARRAY[0..Max_TcKind_M1] OF INT16 *)
# RoTcKind             = 608; (* ARRAY[0..Max_TcKind_M1] OF INT8 *)
# RootRecSize          = 640;      (* = 80 * 8 *)
#
# See also manual 14.1.1 Root
#
class PulsedFile(TreeNode):
    """
    Represents the "pulsed file" section of a PatchMaster bundle (.pul).

    Each ``PulsedFile`` contains zero or more :class:`Group` objects.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._version = None
        self._time = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        start = handle.tell()
        handle.seek(start + 8)
        self._version = reader.str(32)

    def version(self):
        """
        Returns a (hard-to-parse) string representation of this file's
        PatchMaster format version.
        """
        return self._version


#
# From PulsedFile_v9.txt
# GrMark               =   0; (* INT32 *)
# GrLabel              =   4; (* String32Size *)
# GrText               =  36; (* String80Size *)
# GrExperimentNumber   = 116; (* INT32 *)
# GrGroupCount         = 120; (* INT32 *)
# GrCRC                = 124; (* CARD32 *)
# GrMatrixWidth        = 128; (* LONGREAL *)        For imaging
# GrMatrixHeight       = 136; (* LONGREAL *)        For imaging
# GroupRecSize         = 144;      (* = 18 * 8 *)
#
# See also manual 14.1.2 Group
#
class Group(TreeNode):
    """
    A PatchMaster group containing zero or more :class:`Series` objects.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._label = None
        self._number = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        mark = reader.read1('i')    # noqa: F841
        self._label = reader.str(32)
        text = reader.str(80)       # noqa: F841
        self._number = reader.read1('i')

    def __str__(self):
        return f'{self._label} ({len(self)} series)'

    def complete_series(self):
        """
        Returns an iterator over this group's complete series.

        See :meth:`Series.is_complete()`.
        """
        return filter(lambda series: series.is_complete(), self)

    def label(self):
        """ Returns this group's string label. """
        return self._label

    def number(self):
        """ Returns this group's number (an integer index). """
        return self._number

    def series(self, label, n=0, complete_only=False):
        """
        Returns the first series with the given ``label``.

        If ``n`` is specified it returns the n+1th such series (i.e. the first
        for n=0, the second for n=1, etc.).
        """
        i = 0
        for series in self:
            if series.label() == label:
                if i == n:
                    if complete_only and not series.is_complete():
                        raise KeyError(
                            'Unable to find the requested series: A series was'
                            ' found but is not complete.')
                    return series
                i += 1
        raise KeyError('Unable to find the requested series.')


#
# From PulsedFile_v9.txt
# (* SeriesRecord      = RECORD *)
# SeMark               =   0; (* INT32 *)
# SeLabel              =   4; (* String32Type *)
# SeComment            =  36; (* String80Type *)
# SeSeriesCount        = 116; (* INT32 *)
# SeNumberSweeps       = 120; (* INT32 *)
# SeAmplStateOffset    = 124; (* INT32 *)
# SeAmplStateSeries    = 128; (* INT32 *)
# SeMethodTag          = 132; (* INT32 *)
# SeTime               = 136; (* LONGREAL *)
# SePageWidth          = 144; (* LONGREAL *)
# SeSwUserParamDescr   = 152; (* ARRAY[0..3] OF UserParamDescrType = 4*40 *)
# SeMethodName         = 312; (* String32Type *)
# SeSeUserParams1      = 344; (* ARRAY[0..3] OF LONGREAL *)
# SeLockInParams       = 376; (* SeLockInSize = 96, see "Pulsed.de" *)
# SeAmplifierState     = 472; (* AmplifierStateSize = 400 *)
# SeUsername           = 872; (* String80Type *)
# SeSeUserParamDescr1  = 952; (* ARRAY[0..3] OF UserParamDescrType = 4*40 *)
#   SeFiller1         = 1112; (* INT32 *)
# SeCRC                = 1116; (* CARD32 *)
# SeSeUserParams2      = 1120; (* ARRAY[0..3] OF LONGREAL *)
# SeSeUserParamDescr2  = 1152; (* ARRAY[0..3] OF UserParamDescrType = 4*40 *)
# SeScanParams         = 1312; (* ScanParamsSize = 96 *)
# SeriesRecSize        = 1408;     (* = 176 * 8 *)
#
# See also manual 14.1.3 Series
#
class Series(TreeNode, myokit.formats.SweepSource):
    """
    A PatchMaster "series", containing zero or more :class:`Sweep` objects.

    The data in a :class:`Series` can be obtained from its child :class:`Sweep`
    and :class:`Trace` objects, or via the unified
    :class:`SweepSource <myokit.formats.SweepSource>` interface.

    An example of native access::

        for sweep in series:
            for trace in sweep:
                time, data = trace.times(), trace.values()

    An example using the :class:`SweepSource <myokit.formats.SweepSource>`
    interface::

        log = series.log(join_sweeps=False, use_names=False)
        time = log.time()
        data = log['0.0.channel']

    Meta data is stored in two places in each series:

        1. In the individual :class:`Trace` objects. This is somewhat
           counterintuitive as some of these properties (e.g.
           :meth:Trace.r_pipette()`) were set before a series was acquired and
           do not change between channels or sweeps.
        2. In the series' :class:`AmplifierState`, which can be accessed via
           the :meth:`amplifier_state()` method.

    A summary of the meta data can be obtained using the
    :class:`SweepSource <myokit.formats.SweepSource>` method
    :meth:`meta_str()`.
    """
    def __init__(self, parent):
        super().__init__(parent)

        self._label = None
        self._time = None

        # Channel names and units (from this series)
        self._channel_names = None
        self._channel_units = None

        # Supported DA channels (from the stimulus)
        self._da_channels = None
        self._da_names = None
        self._da_units = None

        # Info from stimulus
        self._stimulus = None
        self._intended_sweep_count = None
        self._all_segments_stored = None
        self._sweep_starts_s = None  # Intended starts

        # Info from sweeps
        self._sweep_starts_r = None  # Timed starts

        # Info from amplifier
        self._amplifier_state = None      # Local amplifier state
        self._amplifier_states = None     # List of externally stored states
        self._amplifier_state_id = None   # Index of states in .amp file

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        i = handle.tell()
        handle.seek(i + 4)      # SeLabel
        self._label = reader.str(32)
        handle.seek(i + 136)    # SeTime
        self._time = reader.time()

        # Read amplifier state, if present
        handle.seek(i + 124)    # SeAmplStateOffset = 124; (* INT32 *)
        offset = reader.read1('i')
        handle.seek(i + 128)    # SeAmplStateSeries = 128; (* INT32 *)
        self._amplifier_state_id = reader.read1('i') - 1
        if offset == 472:
            handle.seek(i + 472)    # SeAmplifierState = 472; (* Size = 400 *)
            self._amplifier_state = AmplifierState(handle, reader)
        elif offset != 0:  # pragma: no cover
            raise NotImplementedError(
                'Unexpected amplifier state offset: expecting 472 (information'
                ' stored with Series) or 0 (information stored in .amp file).')

        # Read user parameters
        # handle.seek(i + 344)    # SeSeUserParams1 = 344; (* 4 x LONGREAL *)
        # p = reader.read('dddd')
        # handle.seek(i + 1120)    # SeSeUserParams2 = 1120; (* 4x LONGREAL *)
        # p += reader.read('dddd')
        # All zero!

    def _read_finalize(self):
        # See TreeNode._read_finalize

        # Recorded channels - read from Trace, not from Stimulus
        if len(self) == 0 or len(self[0]) == 0:  # pragma: no cover
            self._channel_names = []
            self._channel_units = []
        else:
            self._channel_names = [c.label() for c in self[0]]
            self._channel_units = [c.value_unit() for c in self[0]]

            # Get intended sweep count
            tree = self._pmfile.stimulus_tree()
            self._stimulus = tree[self[0]._stimulus_id]
            self._intended_sweep_count = self._stimulus.sweep_count()

            # Derive sweep starts from stimulus info
            self._sweep_starts_s = self._stimulus.sweep_starts()

            # Get sweep starts based on time
            t0 = self[0].time()
            self._sweep_starts_r = [
                (s.time() - t0).total_seconds() for s in self]

        # (Supported) DA channels - read from Stimulus
        self._da_channels = self._stimulus.da_channels(supported_only=True)
        self._da_names = [
            f'Stim-{1 + i}' for i in range(len(self._da_channels))]
        self._da_units = [c.unit() for c in self._da_channels]

        # Amplifier states (if stored in .amp file)
        if self._amplifier_state_id >= 0:
            tree = self._pmfile.amplifier_tree()
            self._amplifier_states = [
                r.amplifier_state() for r in tree[self._amplifier_state_id]]

        # Times are only accurate if all segments are stored
        self._all_segments_stored = self._stimulus.all_segments_stored()

    def __str__(self):
        if len(self) == self._intended_sweep_count:
            return f'{self._label} ({len(self)} sweeps)'
        return (f'{self._label} (partial: {len(self)} out of'
                f' {self._intended_sweep_count} sweeps)')

    def amplifier_state(self):
        """
        Returns this series's :class:`AmplifierState`, containing meta data
        about the recording stored locally with this Series.

        Will return ``None`` if multiple amplifiers were used.
        """
        return self._amplifier_state

    def amplifier_states(self):
        """
        Returns an array of :class:`AmplifierState` objects, if multiple
        amplifiers were used.

        Will return ``None`` if a single amplifier state was used.
        """
        return self._amplifier_states

    def channel(self, channel_id, join_sweeps=False,
                use_real_start_times=False, ignore_zero_segment=True):
        """
        Implementation of :meth:`myokit.formats.SweepSource.channel()`.

        Sweep starts in the Patchmaster format can be derived from the stimulus
        information (the intended start) or from the logged system time at the
        start of each sweep. Ideally these should be the same. By default the
        intended start times are used, but this can be changed to the system
        clock derived times by setting ``use_real_start_times=True``.

        PatchMaster stimuli can specify a segment to use as the "zero segment".
        Current measured in the latter part of this segment is measured and can
        then be subtracted from the total signal. By default, this class does
        not perform this zeroing, but this can be applied by setting
        ``ignore_zero_segment`` to ``False``.
        """
        # Check channel id
        if isinstance(channel_id, str):
            channel_id = self._channel_names.index(channel_id)
        else:
            self._channel_names[channel_id]  # IndexError/TypeError to user

        # Get sweep starts
        offsets = self._sweep_starts_s
        if use_real_start_times:
            offsets = self._sweep_starts_r

        # Gather data and return
        time, data = [], []
        for sweep, offset in zip(self, offsets):
            time.append(offset + sweep[channel_id].times())
            data.append(sweep[channel_id].values(ignore_zero_segment))
        if join_sweeps:
            return (np.concatenate(time), np.concatenate(data))
        return time, data

    def channel_count(self):
        # Docstring in SweepSource
        return len(self._channel_names)

    def channel_names(self, index=None):
        # Docstring in SweepSource
        if index is None:
            return list(self._channel_names)
        return self._channel_names[index]

    def channel_units(self, index=None):
        # Docstring in SweepSource
        if index is None:
            return list(self._channel_units)
        return self._channel_units[index]

    def da(self, output_id, join_sweeps=False):
        """
        Implementation of :meth:`myokit.formats.SweepSource.da()`.

        The argument ``output_id`` should be a string from the list returned by
        :meth:`da_channels()` or an integer index into that list. This means
        that if there are no supported DA channels calling e.g.
        ``da(output_id=0)`` will raise an ``IndexError``.

        Unsupported channels can still be accessed through this series
        :class:`Stimulus`, which uses PatchMaster's native indexing instead of
        the ``da_channels`` based access this method provides.
        """
        # Get channel object based on _da_names index/names
        if isinstance(output_id, str):
            output_id = self._da_names.index(output_id)
        channel = self._da_channels[output_id]

        return self._stimulus.reconstruction(channel, join_sweeps)

    def da_count(self):
        # Docstring in SweepSource
        return len(self._da_names)

    def da_names(self, index=None):
        # Docstring in SweepSource
        if index is None:
            return list(self._da_names)
        return self._da_names[index]

    def da_protocol(self, output_id):
        # Get channel object based on _da_names index/names
        if isinstance(output_id, str):
            output_id = self._da_names.index(output_id)
        channel = self._da_channels[output_id]

        return self._stimulus.protocol(
            channel, tu='ms', vu='mV', cu='pA', n_digits=9)

    def da_units(self, index=None):
        # Docstring in SweepSource
        if index is None:
            return list(self._da_units)
        return self._da_units[index]

    def equal_length_sweeps(self):
        """
        Returns ``True`` if all of this series' recorded sweeps contain the
        same number of data points.

        This method is based on the number of data points returned by
        :meth:`channel()`. As a result, it will return ``True`` if there are
        equal numbers of data points logged, even if there are unstored
        segments in the used :class:`Stimulus` that cause the true applied
        sweeps to have had different durations.

        See meth:`myokit.formats.SweepSource.equal_length_sweeps()`.
        """
        # Get length of any trace
        n = 0
        for sweep in self:
            for trace in sweep:
                if len(trace):
                    n = len(trace)
                    break
        if n == 0:  # pragma: no cover
            return True

        # Check all traces
        for sweep in self:
            for trace in sweep:
                if len(trace) != n:
                    return False

        return True

    def is_complete(self):
        """
        Checks whether this series was run to completion, returning ``True``,
        ``False`` or ``None`` if unknown.

        The check is performed by comparing the number of recorded sweeps with
        the number of expected sweeps, and the number of samples per sweep with
        the number expected.

        If the stimulus does not contain a DA channel, ``None`` is returned.
        This is an experimental feature.
        """
        if len(self) != self._intended_sweep_count:
            return False

        try:
            n_samples = self._stimulus.sweep_sample_counts()
        except NoDAChannelError:  # pragma: no cover
            # TODO Can this happen?
            return None
            for sweep, expected in zip(self, n_samples):
                for ch in sweep:
                    if len(ch) != expected:
                        # TODO Can this happen?
                        # 2026-12-15: I think so, there is a "Save after Break"
                        # option in the manual that determines what happens to
                        # the sweep when break is pressed, with what looks like
                        # the default option of throwing out the data.
                        return False

        return True

    def is_complete_str(self):
        """ Returns a string based on :meth:`is_complete()`. """
        complete = self.is_complete()
        if complete is None:  # pragma: no cover
            return 'Unknown'
        if complete:
            return 'All sweeps ran and completed'
        if self._intended_sweep_count == len(self):  # pragma: no cover
            return 'Final sweep incomplete'
        return f'Ran {len(self)} out of {self._intended_sweep_count} sweeps'

    def label(self):
        """ Returns this series's label. """
        return self._label

    def log(self, join_sweeps=False, use_names=False, include_da=True,
            use_real_start_times=False, ignore_zero_segment=True):
        """
        Implementation of :meth:`myokit.formats.SweepSource.log()`.

        A D/A reconstruction will be included if ``include_da`` is set to
        ``True`` and the stimulus type is supported. If all segments of the
        stimulus are stored a protocol will also be added to the log meta data.

        Sweep starts in the Patchmaster format can be derived from the stimulus
        information (the intended start) or from the logged system time at the
        start of each sweep. This method uses the intended start times, but
        this can be changed by setting ``use_real_start_times=True``.

        PatchMaster stimuli can specify a segment to use as the "zero segment".
        Current measured in the latter part of this segment is measured and can
        then be subtracted from the total signal. By default, this class does
        not perform this zeroing, but this can be applied by setting
        ``ignore_zero_segment`` to ``False``.
        """
        # Create log
        log = myokit.DataLog()
        ns = len(self)
        if ns == 0:  # pragma: no cover
            return log

        # Get channel names
        channel_names = self._channel_names
        da_names = self._da_names
        if not use_names:
            channel_names = [f'{i}.channel' for i in range(len(channel_names))]
            da_names = [f'{i}.da' for i in range(len(da_names))]

        # Don't include DA if...
        if include_da and len(self._da_channels) == 0:
            # No supported channels available
            include_da = False

        # Populate log
        log.set_time_key('time')
        if join_sweeps:
            # Join sweeps
            offsets = (self._sweep_starts_r if use_real_start_times
                       else self._sweep_starts_s)
            log['time'] = np.concatenate(
                [offset + s[0].times() for s, offset in zip(self, offsets)])
            log.cmeta['time']['unit'] = myokit.units.s
            for c, name in enumerate(channel_names):
                log[name] = np.concatenate(
                    [sweep[c].values(ignore_zero_segment) for sweep in self])
                log.cmeta[name]['original_name'] = self._channel_names[c]
                log.cmeta[name]['unit'] = self._channel_units[c]
            if include_da:
                for i, name in enumerate(da_names):
                    log[name] = self.da(i, join_sweeps=True)[1]
                    log.cmeta[name]['original_name'] = self._da_names[i]
                    log.cmeta[name]['unit'] = self._da_units[i]

        else:
            # Individual sweeps
            log['time'] = self[0][0].times()
            log.cmeta['time']['unit'] = myokit.units.s
            for i, sweep in enumerate(self):
                for j, name in enumerate(channel_names):
                    name = f'{i}.{name}'
                    log[name] = sweep[j].values(ignore_zero_segment)
                    log.cmeta[name]['original_name'] = self._channel_names[j]
                    log.cmeta[name]['unit'] = self._channel_units[j]
            if include_da:
                for j, da_name in enumerate(da_names):
                    _, vs = self.da(j, join_sweeps=False)
                    for i, sweep in enumerate(self):
                        name = f'{i}.{da_name}'
                        log[name] = vs[i]
                        log.cmeta[name]['original_name'] = self._da_names[j]
                        log.cmeta[name]['unit'] = self._da_units[j]

        # Add meta data
        log.meta['time'] = self._time.strftime(myokit.DATE_FORMAT)
        t = self[0][0] if len(self) and len(self[0]) else None
        if t is not None:
            log.meta['r_pipette_MOhm'] = t.r_pipette()
            log.meta['r_seal_MOhm'] = t.r_seal()
        a = self.amplifier_state()
        amps = [a] if a is not None else self.amplifier_states()
        for k, a in enumerate(amps):
            pre = '' if len(amps) == 1 else f'amp{1 + k}_'
            log.meta[f'{pre}current_gain_mV_per_pA'] = a.current_gain()
            log.meta[f'{pre}filter1'] = a.filter1_str()
            log.meta[f'{pre}filter2'] = a.filter2_str()
            log.meta[f'{pre}filter1_kHz'] = a.filter1().frequency()
            log.meta[f'{pre}filter2_kHz'] = a.filter2()[2]
            log.meta[f'{pre}stimulus_filter'] = a.stimulus_filter_str()
            log.meta[f'{pre}ljp_correction_mV'] = a.ljp()
            log.meta[f'{pre}voltage_offset_mV'] = a.v_off()
            log.meta[f'{pre}holding_potential_mV'] = a.v_hold()
            if a.c_fast_enabled():
                log.meta[f'{pre}c_fast_compensation_enabled'] = 'true'
                log.meta[f'{pre}c_fast_pF'] = a.c_fast()
                cf = a.c_fast_detailed()
                log.meta[f'{pre}c_fast_amp1_pF'] = cf[0]
                log.meta[f'{pre}c_fast_amp2_pF'] = cf[1]
                log.meta[f'{pre}c_fast_tau2_us'] = cf[2]
            else:  # pragma: no cover
                log.meta[f'{pre}c_fast_compensation_enabled'] = 'false'
            log.meta[f'{pre}c_slow_pF'] = a.c_slow()
            if a.c_slow_enabled():
                log.meta[f'{pre}c_slow_compensation_enabled'] = 'true'
                log.meta[f'{pre}c_slow_range'] = a.c_slow_range()
                css = a.c_slow_auto_settings()
                log.meta[f'{pre}c_slow_auto_amplitude_mV'] = css[0]
                log.meta[f'{pre}c_slow_auto_cycles'] = css[1]
                log.meta[f'{pre}c_slow_auto_timeout'] = css[2]
            else:
                log.meta[f'{pre}c_slow_compensation_enabled'] = 'false'
            log.meta[f'{pre}r_series_MOhm'] = a.r_series()
            if a.r_series_enabled():
                log.meta[f'{pre}r_series_compensation_enabled'] = 'true'
                log.meta[f'{pre}r_series_compensation_percent'] = round(
                    a.r_series_fraction() * 100, 1)
                log.meta[f'{pre}r_series_compensation_tau_us'] = \
                    a.r_series_tau()
            else:
                log.meta[f'{pre}r_series_compensation_enabled'] = 'false'
            log.meta[f'{pre}current_clamp_holding_current_pA'] = a.i_hold()
            log.meta[f'{pre}current_clamp_stimulus_gain'] = \
                a.current_clamp_stimulus_gain()

        # Add protocol information to meta data
        stimulus = self.stimulus()
        log.meta['sampling_interval_ms'] = stimulus.sampling_interval() * 1000
        log.meta['sweep_count'] = stimulus.sweep_count()
        if include_da:
            log.meta['n_da_channels'] = len(self._da_channels)
            if self._stimulus.all_segments_stored():
                if len(self._da_channels) == 1:
                    c = self._da_channels[0]
                    log.meta['amplifier_mode'] = str(c.amplifier_mode())
                    log.meta['protocol'] = c.parent().protocol(c).code()
                else:  # pragma: no cover
                    for i, c in enumerate(self._da_channels):
                        log.meta[f'amplifier_mode_{1 + i}'] = \
                            str(c.amplifier_mode())
                        log.meta[f'protocol_{1 + i}'] = \
                            c.parent().protocol(c).code()

        # Add completion status
        log.meta['completed'] = self.is_complete_str()

        return log

    def meta_str(self, verbose=False):
        # Docstring in SweepSource
        out = []

        # Basic info
        out.append(f'Series {self._label}')
        out.append(f'  in {self._parent.label()}')
        out.append(f'     {self._pmfile.path()}')
        out.append(f'     version {self._pmfile.version()}')
        out.append(f'Recorded on {self._time}')
        out.append(f'{len(self)} sweeps, {len(self._channel_names)} channels')
        out.append(self.is_complete_str())

        # Info from amplifier state
        a = self.amplifier_state()
        amps = [a] if a is not None else self.amplifier_states()
        for k, a in enumerate(amps):
            out.append(f'Information from amplifier state {1 + k}:')
            out.append(f'  Current gain: {a.current_gain()} mV/pA')
            out.append(f'  Filter 1: {a.filter1_str()}')
            out.append(f'  Filter 2: {a.filter2_str()}')
            out.append(f'  Stimulus filter: {a.stimulus_filter_str()}')
            # Voltage info
            out.append(f'  Holding potential: {a.v_hold()} mV')
            if a.ljp():  # pragma: no cover
                out.append(f'  LJP correction: {round(a.ljp(), 4)} mV')
            else:
                out.append('  LJP correction: no correction')
            out.append(f'  Voltage offset: {a.v_off()} mV')
            # C fast
            if a.c_fast_enabled():
                out.append(f'  C fast compensation: {a.c_fast()} pF,')
                cf = a.c_fast_detailed()
                out.append(f'  C fast (amp1, amp2, tau2): {cf[0]} pF, {cf[1]}'
                           f' pF, {cf[2]} us')
            else:  # pragma: no cover
                out.append('  C fast compensation: not enabled')
            # C slow
            if a.c_slow_enabled():
                out.append(f'  C slow compensation: {a.c_slow()} pF')
                amp, cyc, tim = a.c_slow_auto_settings()
                out.append(f'  C slow auto settings: amplitude {amp} mV,'
                           f' cycles {cyc}, timeout {tim} s')
            else:
                out.append('  C slow compensation: not enabled')
            # Rs comp
            out.append(f'  R series: {a.r_series()} MOhm')
            if a.r_series_enabled():
                p = round(a.r_series_fraction() * 100, 1)
                q = round(a.r_series_tau(), 1)
                out.append(f'  R series compensation: {p} %, {q} us')
            else:
                out.append('  R series compensation: not enabled')
            # Current-clamp info
            out.append(f'  Current clamp holding current: {a.i_hold()} pA')
            out.append('  Current clamp stimulus gain:'
                       f' {a.current_clamp_stimulus_gain()} pA/mV')

        # Info from first trace
        if len(self) and len(self[0]):
            t = self[0][0]
            out.append('Information from first trace:')
            out.append(f'  Sample count: {t.sample_count()}')
            out.append(f'  Pipette resistance: {t.r_pipette()} MOhm')
            out.append(f'  Seal resistance: {t.r_seal()} MOhm')
            out.append(f'  Series resistance: {t.r_series()} MOhm')
            out.append(f'  C slow: {t.c_slow()} pF')

        # Sweeps and channels
        if verbose:
            out.append('-' * 60)
            for i, sweep in enumerate(self):
                out.append(f'Sweep {i}, label: "{sweep.label()}", recorded on'
                           f' {sweep.time()}')
                if i == 0:
                    for j, trace in enumerate(self[0]):
                        out.append(f'  Trace {j}, label: "{trace.label()}",'
                                   f' in {trace.time_unit()} and'
                                   f' {trace.value_unit()}')

        # Stimulus
        if verbose:
            stim = self._stimulus
            out.append('-' * 60)
            out.append(f'Stimulus "{stim.label()}"')
            out.append(f'  {stim.sweep_count()} sweeps')
            out.append('  Delay between sweeps:'
                       f' {stim.sweep_interval() * 1000} ms')
            out.append('  Sampling interval:'
                       f' {stim.sampling_interval() * 1000} ms')
            for i, ch in enumerate(stim):
                out.append(f'  Channel {i}, in {ch.unit()}, amplifier in'
                           f' {ch.amplifier_mode()} mode')
                out.append(f'  Stimulus reconstruction: {ch.support_str()}')
                z = ch.zero_segment() or '0 (disabled)'
                out.append(f'  Zero segment: {z}')
                for j, seg in enumerate(ch):
                    out.append(f'   {j}: {seg}')

        return '\n'.join(out)

    def stimulus(self):
        """ Returns the :class:`Stimulus` linked to this series. """
        return self._stimulus

    def sweep_count(self):
        # Docstring in SweepSource
        return len(self)

    def time(self):
        """ Returns the time this series was recorded as a ``datetime``. """
        return self._time

    def time_unit(self):
        # Docstring in SweepSource
        return myokit.units.s


#
# From PulsedFile_v9.txt
# (* SweepRecord      = RECORD *)
# SwMark              =   0; (* INT32 *)
# SwLabel             =   4; (* String32Type *)
# SwAuxDataFileOffset =  36; (* INT32 *)
# SwStimCount         =  40; (* INT32 *)
# SwSweepCount        =  44; (* INT32 *)
# SwTime              =  48; (* LONGREAL *)
# SwTimer             =  56; (* LONGREAL *)
# SwSwUserParams      =  64; (* ARRAY[0..3] OF LONGREAL *)
# SwTemperature       =  96; (* LONGREAL *)    From an external device
# SwOldIntSol         = 104; (* INT32 *)
# SwOldExtSol         = 108; (* INT32 *)
# SwDigitalIn         = 112; (* SET16 *)
# SwSweepKind         = 114; (* SET16 *)
# SwDigitalOut        = 116; (* SET16 *)
#   SwFiller1         = 118; (* INT16 *)
# SwSwMarkers         = 120; (* ARRAY[0..3] OF LONGREAL, see SwMarkersNo *)
#   SwFiller2         = 152; (* INT32 *)
# SwCRC               = 156; (* CARD32 *)
# SwSwHolding         = 160; (* ARRAY[0..15] OF LONGREAL, see SwHoldingNo *)
# SweepRecSize        = 288;      (* = 36 * 8 *)
#
# See also manual 14.1.4 Sweep
#
class Sweep(TreeNode):
    """
    A sweep, containing zero or more :class:`Trace` objects.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._label = None
        self._time = None

        # Seconds since first sweep, based on self._time, set by parent series
        self._time_since_first = None

        self._stimulus_id = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        i = handle.tell()
        handle.seek(i + 4)  # SwLabel = 4; (* String32Type *)
        self._label = reader.str(32)
        handle.seek(i + 40)     # SwStimCount = 40; (* INT32 *)
        self._stimulus_id = reader.read1('i') - 1
        handle.seek(i + 48)     # SwTime = 48; (* LONGREAL *)
        self._time = reader.time()

    def duration(self):
        """
        Returns the maximum :meth:`Trace.duration` for all this sweep's traces
        (channels).
        """
        return max(trace.duration() for trace in self)

    def label(self):
        """ Returns this sweep's string label. """
        return self._label

    def time(self):
        """ Returns the time this sweep was recorded as a ``datetime``. """
        return self._time


#
# From PulsedFile_v9.txt
# (* TraceRecord       = RECORD *)
# TrMark               =   0; (* INT32 *)
# TrLabel              =   4; (* String32Type *)
# TrTraceID            =  36; (* INT32 *)
# TrData               =  40; (* INT32 *)
# TrDataPoints         =  44; (* INT32 *)
# TrInternalSolution   =  48; (* INT32 *)
# TrAverageCount       =  52; (* INT32 *)
# TrLeakID             =  56; (* INT32 *)
# TrLeakTraces         =  60; (* INT32 *)
# TrDataKind           =  64; (* SET16 *)
# TrUseXStart          =  66; (* BOOLEAN *)
# TrTcKind             =  67; (* BYTE *)
# TrRecordingMode      =  68; (* BYTE *)
# TrAmplIndex          =  69; (* CHAR *)
# TrDataFormat         =  70; (* BYTE *)
# TrDataAbscissa       =  71; (* BYTE *)
# TrDataScaler         =  72; (* LONGREAL *)
# TrTimeOffset         =  80; (* LONGREAL *)
# TrZeroData           =  88; (* LONGREAL *)
# TrYUnit              =  96; (* String8Type *)
# TrXInterval          = 104; (* LONGREAL *)
# TrXStart             = 112; (* LONGREAL *)
# TrXUnit              = 120; (* String8Type *)
# TrYRange             = 128; (* LONGREAL *)
# TrYOffset            = 136; (* LONGREAL *)
# TrBandwidth          = 144; (* LONGREAL *)
# TrPipetteResistance  = 152; (* LONGREAL *)
# TrCellPotential      = 160; (* LONGREAL *)
# TrSealResistance     = 168; (* LONGREAL *)
# TrCSlow              = 176; (* LONGREAL *)
# TrGSeries            = 184; (* LONGREAL *)
# TrRsValue            = 192; (* LONGREAL *)
# TrGLeak              = 200; (* LONGREAL *)
# TrMConductance       = 208; (* LONGREAL *)
# TrLinkDAChannel      = 216; (* INT32 *)
# TrValidYrange        = 220; (* BOOLEAN *)
# TrAdcMode            = 221; (* CHAR *)
# TrAdcChannel         = 222; (* INT16 *)
# TrYmin               = 224; (* LONGREAL *)
# TrYmax               = 232; (* LONGREAL *)
# TrSourceChannel      = 240; (* INT32 *)
# TrExternalSolution   = 244; (* INT32 *)
# TrCM                 = 248; (* LONGREAL *)
# TrGM                 = 256; (* LONGREAL *)
# TrPhase              = 264; (* LONGREAL *)
# TrDataCRC            = 272; (* CARD32 *)
# TrCRC                = 276; (* CARD32 *)
# TrGS                 = 280; (* LONGREAL *)
# TrSelfChannel        = 288; (* INT32 *)
# TrInterleaveSize     = 292; (* INT32 *)
# TrInterleaveSkip     = 296; (* INT32 *)
# TrImageIndex         = 300; (* INT32 *)
# TrTrMarkers          = 304; (* ARRAY[0..9] OF LONGREAL *)
# TrSECM_X             = 384; (* LONGREAL *)
# TrSECM_Y             = 392; (* LONGREAL *)
# TrSECM_Z             = 400; (* LONGREAL *)
# TrTrHolding          = 408; (* LONGREAL *)
# TrTcEnumerator       = 416; (* INT32 *)
# TrXTrace             = 420; (* INT32 *)
# TrIntSolValue        = 424; (* LONGREAL *)
# TrExtSolValue        = 432; (* LONGREAL *)
# TrIntSolName         = 440; (* String32Size *)
# TrExtSolName         = 472; (* String32Size *)
# TrDataPedestal       = 504; (* LONGREAL *)
# TraceRecSize         = 512;      (* = 64 * 8 *)
#
# See also manual 14.1.5 Trace
#
class Trace(TreeNode):
    """
    A trace from a :class:`Sweep`.

    Data can be accessed via :meth:`values`. Before calling this method, only
    meta data will be read from disk.

    The number of data points can be accessed with :meth:`sample_count()` or
    ``len(trace)`` (this does not require reading anything from disk).
    """
    def __init__(self, parent):
        super().__init__(parent)

        # Handle, for lazy reading
        self._handle = None

        # Label
        self._label = None

        # Raw data
        self._n = None              # Number of points
        self._data_pos = None       # Data offset (in bytes)
        self._data_type = None      # Data type (struct code)
        self._data_size = None      # Size of a point
        self._data_scale = None     # Scaling from raw to with-unit
        self._data_zero = None      # Value during "zero segment"
        self._data_interleave_size = None  # 0 or more if interleaved
        self._data_interleave_skip = None  # distance to next block

        # Time
        self._t0 = None     # Trace start
        self._dt = None     # Sampling interval

        # Units
        self._data_unit = None

        # Meta data
        self._r_pipette = None
        self._r_seal = None
        self._g_series = None
        self._c_slow = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        self._handle = handle
        i = handle.tell()

        # Label
        handle.seek(i + 4)
        self._label = reader.str(32)

        # Raw data
        handle.seek(i + 40)     # TrData
        self._data_pos = reader.read1('i')
        self._n = reader.read1('i')  # TrDataPoints
        handle.seek(i + 70)     # TrDataFormat
        dtype = int(reader.read1('b'))
        self._data_type = _data_types[dtype]
        self._data_size = _data_sizes[dtype]
        handle.seek(i + 72)     # TrDataScaler
        self._data_scale = reader.read1('d')
        handle.seek(i + 88)     # TrZeroData
        self._data_zero = reader.read1('d')
        handle.seek(i + 292)    # TrInterleaveSize
        self._data_interleave_size = reader.read1('i')
        self._data_interleave_skip = reader.read1('i')

        # Time
        # Note: There is a boolean field TrUseXStart, but scripts online all
        # seem to be ignoring this and the HEKA demo data sets non-zero
        # TrXStart without ever setting TrUseXStart to true.
        # Note: TrTimeOffset and TrXStart are tiny, and do not include sweep
        # durations or the sweep interval, see .times() below. This can be
        # verified by looking at Time Offset and X-Start in the Trace Items
        # parameter window.
        handle.seek(i + 80)     # TrTimeOffset
        self._t0 = reader.read1('d')
        handle.seek(i + 104)    # TrXInterval
        self._dt = reader.read1('d')
        handle.seek(i + 112)    # TrXStart
        self._t0 += reader.read1('d')

        # Units
        handle.seek(i + 96)     # TrYUnit
        self._data_unit = reader.str(8)
        handle.seek(i + 120)    # TrXUnit
        time_unit = reader.str(8)
        assert time_unit == 's'

        # Meta data
        handle.seek(i + 152)  # TrPipetteResistance  = 152; (* LONGREAL *)
        self._r_pipette = reader.read1('d')
        handle.seek(i + 168)  # TrSealResistance     = 168; (* LONGREAL *)
        self._r_seal = reader.read1('d')
        handle.seek(i + 176)  # TrCSlow              = 176; (* LONGREAL *)
        self._c_slow = reader.read1('d')
        handle.seek(i + 184)  # TrGSeries            = 184; (* LONGREAL *)
        self._g_series = reader.read1('d')
        #handle.seek(i + 192)  # TrRsValue            = 192; (* LONGREAL *)
        #self._r_series_comp = reader.read1('d')

        # Convert unit
        self._data_unit = myokit.parse_unit(self._data_unit)

    def __len__(self):
        return self._n

    def c_slow(self):
        """
        Returns the capacitance (pF) compensated by the slow capacitance
        compensation (i.e. the membrane capacitance).
        """
        return self._c_slow * 1e12

    def duration(self):
        """
        Returns the total duration of this trace's recorded data.

        This is calculated as the product of :meth:`sample_count()` and so may
        differ from the durations returned by :meth`Stimulus.sweep_durations`
        or the sweep interval.
        """
        return self._n * self._dt

    def label(self):
        """ Returns this trace's label. """
        return self._label

    def r_seal(self):
        """
        Returns the "seal resistance" (MOhm) that was determined the last time
        that the "amplifier window" was active (so at some indeterminate time
        before the Trace was acquired).

        The values returned by :meth:`r_seal` and :meth:`r_pipette` are the
        same measurement ("R-memb") performed at a different time. The value
        ``r_seal`` is updated whenever the "amplifier window" is active. Using
        a button or a programmed command, the same value can be stored as
        ``r_pipette``, which should be done before breaking the seal.

        "R-memb" is determined either using a test pulse or from the current
        V and I values. If a test pulse is used (the default), this is
        specified as a ``dV`` from the holding potential, and
        ``R-memb = dV / dI`` where ``dV`` is the difference in command
        potential and ``dI`` is the measured difference in current (I during
        the step minus I at holding potential).

        Users should be careful when interpreting this value, as it depends on
        (1) the last time that the amplifier window was active, (2) the test
        pulse settings, (3) the holding potential, (4) any currents active at
        the holding potential or during the step.
        """
        return self._r_seal * 1e-6

    def r_series(self):
        """
        Returns the last (uncompensated) series resistance (MOhm) before
        acquiring the trace.
        """
        return 0 if self._g_series == 0 else 1e-6 / self._g_series

    def r_pipette(self):
        """
        Returns the pipette resistance (MOhm) stored with this Trace, but
        calculated at an earlier point.

        Like the "seal resistance", the "pipette resistance" is a stored
        measurement of what patchmaster calls "R-memb". For details, see
        :meth:`r_seal`.
        """
        return self._r_pipette * 1e-6

    def sample_count(self):
        """ Returns the number of samples in this trace. """
        return self._n

    def times(self):
        """
        Creates and returns a time vector for this trace.

        Times are returned relative to the start of the sweep, ``t0``. This
        may be zero, but can also be a small positive or negative shift due to
        hardware timing and channel synchronisation. To obtain the times
        relative to the *series* start, sweep durations (or the sweep interval)
        must be added manually. A better alternative is to access the data via
        :meth:`Series.channel()`.

        A PatchMaster stimulus can contain segments that are applied but not
        stored. When viewing data, it is customary to omit this data entirely.
        For example, a sequence of segments::

            10ms stored
            5 ms unstored
            10ms stored

        will be displayed as 20ms of stored data, with sampling times ranging
        from 0 to 20ms. Myokit's implementation matches this behavior, but will
        warn when times are requested for a stimulus with unstored segments.
        """
        if not self.parent().parent()._all_segments_stored:
            warnings.warn(
                f'Stimulus "{self.parent().parent().stimulus().label()}"'
                ' contains segments that are applied but not stored. Returned'
                ' trace times may not reflect actual times.')

        # Note, t0 is tiny, not the sweep interval, see above.
        return self._t0 + np.arange(self._n) * self._dt

    def time_unit(self):
        """ Returns a string version of the units on the time axis. """
        return myokit.units.s

    def values(self, ignore_zero_segment=True):
        """
        Reads and returns this trace's data.

        PatchMaster stimuli can specify a segment to use as the "zero segment".
        Current measured in the latter part of this segment is measured and can
        then be subtracted from the total signal. By default, this method does
        not perform this zeroing, but it can be applied by setting
        ``ignore_zero_segment`` to ``False``.
        """
        if self._data_interleave_size == 0 or self._data_interleave_skip == 0:
            # Read continuous data
            d = np.memmap(self._handle, self._data_type, 'r',
                          offset=self._data_pos, shape=(self._n,))
        else:
            # Read interleaved data
            # points_per_block = self._data_interleave_size / self._data_size
            # n_blocks = np.ceil(self._n / points_per_block)
            raise NotImplementedError('Interleaved data is not supported.')

        if ignore_zero_segment:
            return d * self._data_scale
        return d * self._data_scale - self._data_zero

    def value_unit(self):
        """ Returns a string version of the units on the data axis. """
        return self._data_unit

    def zero_segment_offset(self):
        """
        Returns the value that will be subtracted if "Subtract Zero Segment" is
        enabled.
        """
        return self._data_zero


# (* AmplifierState    = RECORD *)
# sStateVersion        = 0;                 (* 8 = SizeStateVersion *)
# sCurrentGain         = 8;                 (* LONGREAL *)
# sF2Bandwidth         = 16;                (* LONGREAL *)
# sF2Frequency         = 24;                (* LONGREAL *)
# sRsValue             = 32;                (* LONGREAL *)
# sRsFraction          = 40;                (* LONGREAL *)
# sGLeak               = 48;                (* LONGREAL *)
# sCFastAmp1           = 56;                (* LONGREAL *)
# sCFastAmp2           = 64;                (* LONGREAL *)
# sCFastTau            = 72;                (* LONGREAL *)
# sCSlow               = 80;                (* LONGREAL *)
# sGSeries             = 88;                (* LONGREAL *)
# sVCStimDacScale      = 96;                (* LONGREAL *)
# sCCStimScale         = 104;               (* LONGREAL *)
# sVHold               = 112;               (* LONGREAL *)
# sLastVHold           = 120;               (* LONGREAL *)
# sVpOffset            = 128;               (* LONGREAL *)
# sVLiquidJunction     = 136;               (* LONGREAL *)
# sCCIHold             = 144;               (* LONGREAL *)
# sCSlowStimVolts      = 152;               (* LONGREAL *)
# sCCTrackVHold        = 160;               (* LONGREAL *)
# sTimeoutCSlow        = 168;               (* LONGREAL *)
# sSearchDelay         = 176;               (* LONGREAL *)
# sMConductance        = 184;               (* LONGREAL *)
# sMCapacitance        = 192;               (* LONGREAL *)
# sSerialNumber        = 200;               (* 8 = SizeSerialNumber *)
#
# sE9Boards            = 208;               (* INT16 *)
# sCSlowCycles         = 210;               (* INT16 *)
# sIMonAdc             = 212;               (* INT16 *)
# sVMonAdc             = 214;               (* INT16 *)
#
# sMuxAdc              = 216;               (* INT16 *)
# sTestDac             = 218;               (* INT16 *)
# sStimDac             = 220;               (* INT16 *)
# sStimDacOffset       = 222;               (* INT16 *)
#
# sMaxDigitalBit       = 224;               (* INT16 *)
# sHasCFastHigh        = 226;               (* BYTE *)
# sCFastHigh           = 227;               (* BYTE *)
# sHasBathSense        = 228;               (* BYTE *)
# sBathSense           = 229;               (* BYTE *)
# sHasF2Bypass         = 230;               (* BYTE *)
# sF2Mode              = 231;               (* BYTE *)
#
# sAmplKind            = 232;               (* BYTE *)
# sIsEpc9N             = 233;               (* BYTE *)
# sADBoard             = 234;               (* BYTE *)
# sBoardVersion        = 235;               (* BYTE *)
# sActiveE9Board       = 236;               (* BYTE *)
# sMode                = 237;               (* BYTE *)
# sRange               = 238;               (* BYTE *)
# sF2Response          = 239;               (* BYTE *)
#
# sRsOn                = 240;               (* BYTE *)
# sCSlowRange          = 241;               (* BYTE *)
# sCCRange             = 242;               (* BYTE *)
# sCCGain              = 243;               (* BYTE *)
# sCSlowToTestDac      = 244;               (* BYTE *)
# sStimPath            = 245;               (* BYTE *)
# sCCTrackTau          = 246;               (* BYTE *)
# sWasClipping         = 247;               (* BYTE *)
#
# sRepetitiveCSlow     = 248;               (* BYTE *)
# sLastCSlowRange      = 249;               (* BYTE *)
#    sOld1             = 250;               (* BYTE *)
# sCanCCFast           = 251;               (* BYTE *)
# sCanLowCCRange       = 252;               (* BYTE *)
# sCanHighCCRange      = 253;               (* BYTE *)
# sCanCCTracking       = 254;               (* BYTE *)
# sHasVmonPath         = 255;               (* BYTE *)
#
# sHasNewCCMode        = 256;               (* BYTE *)
# sSelector            = 257;               (* CHAR *)
# sHoldInverted        = 258;               (* BYTE *)
# sAutoCFast           = 259;               (* BYTE *)
# sAutoCSlow           = 260;               (* BYTE *)
# sHasVmonX100         = 261;               (* BYTE *)
# sTestDacOn           = 262;               (* BYTE *)
# sQMuxAdcOn           = 263;               (* BYTE *)
#
# sImon1Bandwidth      = 264;               (* LONGREAL *)
# sStimScale           = 272;               (* LONGREAL *)
#
# sGain                = 280;               (* BYTE *)
# sFilter1             = 281;               (* BYTE *)
# sStimFilterOn        = 282;               (* BYTE *)
# sRsSlow              = 283;               (* BYTE *)
#    sOld2             = 284;               (* BYTE *)
# sCCCFastOn           = 285;               (* BYTE *)
# sCCFastSpeed         = 286;               (* BYTE *)
# sF2Source            = 287;               (* BYTE *)
#
# sTestRange           = 288;               (* BYTE *)
# sTestDacPath         = 289;               (* BYTE *)
# sMuxChannel          = 290;               (* BYTE *)
# sMuxGain64           = 291;               (* BYTE *)
# sVmonX100            = 292;               (* BYTE *)
# sIsQuadro            = 293;               (* BYTE *)
# sF1Mode              = 294;               (* BYTE *)
#    sOld3             = 295;               (* BYTE *)
#
# sStimFilterHz        = 296;               (* LONGREAL *)
# 2024-11-07 HEKA support says that sStimFilterHz is "antiquated", and this
# value (10kHz=off or 100kHz=on) should be ignored.
#
# sRsTau               = 304;               (* LONGREAL *)
# sDacToAdcDelay       = 312;               (* LONGREAL *)
# sInputFilterTau      = 320;               (* LONGREAL *)
# sOutputFilterTau     = 328;               (* LONGREAL *)
# sVmonFactor          = 336;               (* LONGREAL *)
# sCalibDate           = 344;               (* 16 = SizeCalibDate *)
# sVmonOffset          = 360;               (* LONGREAL *)
#
# sEEPROMKind          = 368;               (* BYTE *)
# sVrefX2              = 369;               (* BYTE *)
# sHasVrefX2AndF2Vmon  = 370;               (* BYTE *)
#    sSpare1           = 371;               (* BYTE *)
#    sSpare2           = 372;               (* BYTE *)
#    sSpare3           = 373;               (* BYTE *)
#    sSpare4           = 374;               (* BYTE *)
#    sSpare5           = 375;               (* BYTE *)
#
# sCCStimDacScale      = 376;               (* LONGREAL *)
# sVmonFiltBandwidth   = 384;               (* LONGREAL *)
# sVmonFiltFrequency   = 392;               (* LONGREAL *)
# AmplifierStateSize   = 400;                  (* = 50 * 8 *)
#
# NOTE: Not to be confused with AmplStateRecord, which can contain an
# AmplifierState.
#
class AmplifierState:
    """
    Describes the state of an amplifier used by PatchMaster.

    This "state" contains lots of valuable meta data about the fast and slow
    capacitance correction, the series resistance compensation (and/or
    prediction, but see below!), the filtering, the gain, and voltage offset
    corrections (zeroing and online LJP).
    """
    def __init__(self, handle, reader):

        # Read properties
        i = handle.tell()

        # Current gain (the "gain" in VC mode) (V/A)
        handle.seek(i + 8)      # sCurrentGain = 8;  (* LONGREAL *)
        self._current_gain = reader.read1('d')

        # Holding potential and offsets
        handle.seek(i + 112)  # sVHold = 112; (* LONGREAL *)
        self._vhold = reader.read1('d')
        handle.seek(i + 128)  # sVpOffset = 128; (* LONGREAL *)
        self._voff = reader.read1('d')
        handle.seek(i + 136)  # sVLiquidJunction = 136; (* LONGREAL *)
        self._ljp = reader.read1('d')

        # Current clamp settings
        handle.seek(i + 144)  # sCCIHold = 144; (* LONGREAL *)
        self._ihold = reader.read1('d')
        # Stimulus scaling in current clamp mode (a byte / enum)
        handle.seek(i + 243)    # sCCGain = 243; (* BYTE *)
        self._cc_gain = reader.read1('b')

        # Series resistance and compensation
        handle.seek(i + 40)     # sRsFraction = 40; (* LONGREAL *)
        self._rs_fraction = reader.read1('d')
        handle.seek(i + 88)    # sGSeries = 88; (* LONGREAL *)
        self._g_series = reader.read1('d')
        handle.seek(i + 240)    # sRsOn = 240; (* BYTE *)
        self._rs_enabled = bool(reader.read1('b'))
        handle.seek(i + 304)  # sRsTau = 304; (* LONGREAL *)
        self._rs_tau = reader.read1('d')

        # Fast capacitance correction
        handle.seek(i + 56)    # sCFastAmp1 = 56; (* LONGREAL *)
        self._cf_amp1 = reader.read1('d')
        handle.seek(i + 64)    # sCFastAmp2 = 64; (* LONGREAL *)
        self._cf_amp2 = reader.read1('d')
        handle.seek(i + 72)    # sCFastTau = 72; (* LONGREAL *)
        self._cf_tau2 = reader.read1('d')
        #handle.seek(i + 285)   # sCCCFastOn = 285; (* BYTE *)
        #self._cf_enabled = bool(reader.read1('b'))

        # Slow capacitance correction
        handle.seek(i + 80)    # sCSlow = 80; (* LONGREAL *)
        self._cs = reader.read1('d')
        handle.seek(i + 241)   # sCSlowRange = 241; (* BYTE *)
        self._cs_range = CSlowRange(reader.read1('b'))

        # Auto CSlow settings. See 4.9 "EPC 10 USB Menu" in the manual.
        handle.seek(i + 152)    # sCSlowStimVolts = 152; (* LONGREAL *)
        self._cs_auto_stim = reader.read1('d')
        handle.seek(i + 168)    # sTimeoutCSlow = 168; (* LONGREAL *)
        self._cs_auto_timeout = reader.read1('d')
        handle.seek(i + 210)    # sCSlowCycles = 210; (* INT16 *)
        self._cs_auto_cycles = reader.read1('h')

        # Filter 1
        # Set with a byte that controls type and frequency
        handle.seek(i + 281)  # sFilter1 = 281; (* BYTE *)
        self._filter1 = Filter1Setting(reader.read1('b'))

        # Filter 2
        # Set with a type and a separate frequency. The user setting for Filter
        # 2 is the combined bandwidth of Filter 1 and Filter 2.
        handle.seek(i + 239)  # sF2Response = 239; (* BYTE *)
        self._filter2_type = Filter2Type(reader.read1('b'))
        if self._filter2_type is Filter2Type.BYPASS:  # pragma: no cover
            self._filter2_freq_solo = 0
        else:
            handle.seek(i + 24)  # sF2Frequency = 24; (* LONGREAL *)
            self._filter2_freq_solo = reader.read1('d') * 1e-3
        handle.seek(i + 16)  # sF2Bandwidth = 16; (* LONGREAL *)
        self._filter2_freq_both = reader.read1('d') * 1e-3

        # Stimulus filter
        handle.seek(i + 282)  # sStimFilterOn = 282; (* BYTE *)
        self._stimulus_filter = StimulusFilterSetting(reader.read1('b'))

        # Suspect this indicates external filter 2
        #handle.seek(i + 287)  # sF2Source = 287; (* BYTE *)
        #self._temp['sF2Source'] = reader.read1('b')
        # Don't know what Mode does.
        #handle.seek(i + 231)  # sF2Mode = 231; (* BYTE *)
        #self._temp['sF2Mode'] = reader.read1('b')

        #self._temp = {}
        #handle.seek(i + 320)  # sInputFilterTau = 320; (* LONGREAL *)
        #print('InputFilterTau', reader.read1('d'))
        #self._temp['sInputFilterTau'] = reader.read1('d')
        #handle.seek(i + 328)  # sOutputFilterTau = 328; (* LONGREAL *)
        #print('OutputFilterTau', reader.read1('d'))
        #self._temp['sOutputFilterTau'] = reader.read1('d')
        #handle.seek(i + 384)  # sVmonFiltBandwidth = 384; (* LONGREAL *)
        #self._temp['sVmonFiltBandwidth'] = reader.read1('d')
        #handle.seek(i + 392)  # sVmonFiltFrequency = 392; (* LONGREAL *)
        #self._temp['sVmonFiltFrequency'] = reader.read1('d')
        #print(self._temp)
        #handle.seek(i + 264)  # sImon1Bandwidth = 264; (* LONGREAL *)
        #self._temp['sImon1Bandwidth'] = reader.read1('d')

        #handle.seek(i + 242)  # sCCRange = 242; (* BYTE *)
        #print('CC range', reader.read1('b'))
        #handle.seek(i + 285)  # sCCCFastOn = 285; (* BYTE *)
        #print('CC fast on', reader.read1('b'))
        #handle.seek(i + 286)  # sCCFastSpeed = 286; (* BYTE *)
        #print('CC fast speed', reader.read1('b'))
        #handle.seek(i + 376)  # sCCStimDacScale = 376; (* LONGREAL *)
        #print('CC stim dac scale', reader.read1('d'))
        #handle.seek(i + 160)  # sCCTrackVHold = 160; (* LONGREAL *)
        #print('CCTrackVHold', reader.read1('d'))

    def c_fast(self):
        """
        Return the capacitance (pF) used in fast capacitance correction.

        HEKA amplifiers use a two-component fast capacitance cancellation, with
        an instantaneous part (component 1) and a delayed part (component 2).
        This method returns the sum of both values. Individual values can be
        obtained from :meth:`c_fast_detailed`.
        """
        # The total fast capacitance correction is a sum of two capacitances.
        # See the EPC-10 manual for details.
        return (self._cf_amp1 + self._cf_amp2) * 1e12

    def c_fast_detailed(self):
        """
        Returns the detailed fast capacitance correction values:
        ``(c_fast1, c_fast2, tau_fast2)`` in (pF, pF, us).

        Here ``c_fast1`` is the capacitance (pF) of the instantaneous component
        of cancellation, ``c_fast2`` is the capacitance (pF) of the delayed
        cancellation, and ``tau_fast2`` is a "tau value" (in microseconds)
        pertaining to the delayed component (the equivalent value for the
        instantaneous component is 0).
        """
        # The total fast capacitance correction is a sum of two capacitances.
        # See the EPC-10 manual for details.
        return (
            self._cf_amp1 * 1e12, self._cf_amp2 * 1e12, self._cf_tau2 * 1e6)

    def c_fast_enabled(self):
        """
        Returns ``True`` if the fast capacitance compensation is set to a
        non-zero capacitance.
        """
        return (self._cf_amp1 + self._cf_amp2) > 0

    def c_slow(self):
        """
        Returns the capacitance (cF) used in slow capacitance correction.
        """
        return self._cs * 1e12

    def c_slow_auto_settings(self):
        """
        Returns a tuple with the settings used when automatically estimating
        C-slow: Pulse amplitude in mV, number of cycles, Timeout in s.

        The method used is described in [1]. The pulse applied will be
        *centered on the holding potential set when ``AutoCSlow`` is called*,
        and go up and down by the stated amplitude. For example, if the holding
        potential is -60mV and the pulse amplitude is 5mV, it will jump to
        -55mV and -65mV.

        Note that the holding potential at the time of calling ``AutoCSlow`` is
        not stored in the ``.dat`` file: the value returned by
        `:meth:`v_hold()` is set when a series is recorded, and this may have
        changed since the ``AutoCSlow`` call.

        [1] Sigworth, Affolter, Neher (1995) Design of the EPC-9, a
            computer-controlled patch-clamp amplifier. 2. Software.
            Journal of Neuroscience Methods 56, 203-215.

        See :meth:`c_slow`.
        """
        return (self._cs_auto_stim * 1e3, self._cs_auto_cycles,
                self._cs_auto_timeout)

    def c_slow_enabled(self):
        """
        Returns ``True`` if the C-slow range is not set to 'Off'.
        """
        return self._cs_range is not CSlowRange.OFF

    def c_slow_range(self):
        """
        Returns the :class:`CSlowRange` used for slow capacitance correction.
        """
        return self._cs_range

    def current_clamp_stimulus_gain(self):
        """
        Returns the "CC-Gain" setting, in pA/mV.

        For current-clamp measurements, this is one of two values (along with
        the "CC Stim. Scale", which is currently not provided by this class)
        that determines the scaling of applied stimuli.

        **This value is provided for information only**: stimuli returned by
        the :class:`PatchMasterFile` methods are already scaled appropriately.
        """
        gain_values = (0.1, 1, 10, 100)
        try:
            return gain_values[self._cc_gain]
        except IndexError:  # pragma: no cover
            raise NotImplementedError(
                'Unexpected value found for current clamp gain:'
                f' {self._cc_gain}.')

    def current_gain(self):
        """
        The gain setting of the "current monitor" output, in mV/pA.

        For voltage-clamp measurements, this is the main "gain" setting used to
        record currents.

        **This value is provided for information only**: the currents returned
        by the :class:`PatchMasterFile` methods are already scaled
        appropriately. The chosen gain value is mainly interesting because it
        determines the feedback resistor used in the headstage. See the
        Patchmaster and amplifier manuals for details.
        """
        return self._current_gain * 1e-9

    def filter1(self):
        """
        Returns a :class:`Filter1Setting` describing filter 1.

        For more information on Filter 1 and 2, see :class:`Filter1Setting`.
        """
        return self._filter1

    def filter1_str(self):
        """
        Returns a string representing the Filter 1 settings.

        For more information on Filter 1 and 2, see :class:`Filter1Setting`.
        """
        return str(self._filter1)

    def filter2(self):
        """
        Returns a tuple ``(type, f_both, f_solo)`` describing the Filter 2
        settings, where ``type`` is a :class:`Filter2Type`, where ``f_both`` is
        the frequency in kHz of both filters combined, and when ``f_solo`` is
        the frequency in kHz of Filter 2 alone.

        The frequency shown in PatchMaster is that of both filters combined.
        If the "bypass" filter is selected, the frequency settings are unused.
        In this case, ``f_both`` will be the frequency of filter 1 and
        ``f_solo`` will be returned as 0.

        For more information on Filter 1 and 2, see :class:`Filter1Setting`.
        """
        return (
            self._filter2_type,
            self._filter2_freq_both,
            self._filter2_freq_solo,
        )

    def filter2_str(self):
        """
        Returns a string describing Filter 2.

        For more information on Filter 1 and 2, see :class:`Filter1Setting`.
        """
        if self._filter2_type is Filter2Type.BYPASS:
            return str(self._filter2_type)  # pragma: no cover
        fb = round(self._filter2_freq_both, 2)
        fs = round(self._filter2_freq_solo, 2)
        fb = int(fb) if fb == int(fb) else fb
        return f'{self._filter2_type} {fb} kHz combined, {fs} kHz f2-only'

    def i_hold(self):
        """
        Returns the current-clamp holding current, in pA.
        """
        return self._ihold * 1e12

    def ljp(self):
        """
        Returns the liquid junction potential (LJP, in mV) used in the LJP
        correction.

        The LJP is defined as the potential of the bath with respect to the
        pipette (V_bath - V_pipette), and so will typically be a positive
        number. This will be subtracted or added from the measured or applied
        voltage, depending on the selected clamping mode.

        If this is non-zero, then PatchMaster will have corrected recorded Vm's
        before storing, and will have corrected output command potentials
        before applying. No further a posteriori correction is necessary.
        """
        return self._ljp * 1e3

    def r_series(self):
        """
        Returns the last (uncompensated) series resistance (MOhm) before
        acquiring the trace.
        """
        return 1e-6 / self._g_series

    def r_series_enabled(self):
        """
        Returns ``True`` if series resistance compensation was enabled and set
        to a non-zero value.
        """
        return self._rs_enabled and self._rs_fraction > 0

    def r_series_fraction(self):
        """
        Returns the fraction of series resistance that was compensated, or 0 if
        series resistance compensation was not enabled.

        **Use this value with caution**.
        In PatchMaster, the percentage of compensation, alpha, and prediction,
        beta, can be set separately. By default, alpha and beta are the same,
        but if the "prediction" checkbox is selected, they can be set to
        different values (note that the manual describes this incorrectly).
        However, the file format does not have a separate place for storing
        beta, and if alpha and beta differ, it will attempt to store both in
        the same field. **As a result, if you set compensation and prediction
        to different values, :meth:`r_series_fraction` becomes unreliable and
        offline note taking is required.**
        """
        return self._rs_fraction if self._rs_enabled else 0

    def r_series_tau(self):
        """
        Returns the series resistance compensation time constant, in
        microseconds, or 0 if series resistance compensation was not enabled.
        """
        return self._rs_tau * 1e6 if self._rs_enabled else 0

    def stimulus_filter(self):
        """
        Returns a :class:`StimulusFilterSetting` describing the stimulus filter
        settings.

        For more information, see :class:`StimulusFilterSetting`.
        """
        return self._stimulus_filter

    def stimulus_filter_str(self):
        """
        Returns a string describing the stimulus filter settings.

        For more information, see :class:`StimulusFilterSetting`.
        """
        return str(self._stimulus_filter)

    def v_off(self):
        """ Returns the used voltage offset (in mV), also called V0. """
        return self._voff * 1e3

    def v_hold(self):
        """
        Returns the voltage-clamp holding potential (in mV).

        This is the potential last set in the amplifier window, before the
        experiment was run.
        """
        return self._vhold * 1e3


class Filter1Setting(enum.Enum):
    """
    Settings for filter 1, which is applied before filter 2.

    Both filter 1 and filter 2 are hardware filters, implemented on the EPC 9
    and 10. Filter 1 is used in voltage control, while filter 2 is used to
    perform filtering before digitization. Filter 1 is always on, but some
    amplifiers allow filter 2 to be bypassed. The setting for filter 1
    determines both the type of filter (Bessel etc.) and the bandwidth. The
    user setting for filter 2 sets the combined bandwidth of both filters.

    Measurements that passed only through filter 1 can be obtained from
    Imon1, while Imon2 provides output passed through both filters.
    """
    BESSEL_100K = 0
    BESSEL_30K = 1
    BESSEL_10K = 2
    HQ_30K = 3

    def __str__(self):
        if self is Filter1Setting.BESSEL_100K:
            return 'Bessel 100 kHz'
        elif self is Filter1Setting.BESSEL_30K:
            return 'Bessel 30 kHz'
        elif self is Filter1Setting.BESSEL_10K:
            return 'Bessel 10 kHz'
        else:
            return 'HQ 30 kHz'

    def frequency(self):
        """ Returns the cut-off frequency for this filter setting, in kHz. """
        if self is Filter1Setting.BESSEL_100K:
            return 100
        elif self is Filter1Setting.BESSEL_30K:
            return 30
        elif self is Filter1Setting.BESSEL_10K:
            return 10
        else:
            return 30


class Filter2Type(enum.Enum):
    """
    Filter type for filter 2, which is applied after filter 1.

    Unlike Filter 1, this filter can be disabled, and the frequency is set
    separately.

    For more information on the filters, see :class:`Filter1Setting`.
    """
    BESSEL = 0
    BUTTERWORTH = 1
    BYPASS = 2
    #V_BESSEL = 3   Maybe!
    #V_Butterworth = 4  Maybe!

    def __str__(self):
        if self is Filter2Type.BESSEL:
            return 'Bessel'
        elif self is Filter2Type.BUTTERWORTH:
            return 'Butterworth'
        else:
            return 'Bypass'


class CSlowRange(enum.Enum):
    """
    Available options for slow capacitance canceling range.

    This doubles up as the on/off setting for slow capacitance cancellation.
    """
    OFF = 0
    pF30 = 1
    pF100 = 2
    pF1000 = 3

    def __str__(self):
        if self is CSlowRange.OFF:
            return 'Off'
        elif self is CSlowRange.pF30:
            return '30 pF'
        elif self is CSlowRange.pF100:
            return '100 pF'
        else:
            return '1000 pF'


class StimulusFilterSetting(enum.Enum):
    """
    Setting for the stimulus filter: 20 us (on, default), or 2 us (off).

    The stimulus filter is a 2-pole Bessel filter applied over the stimulus
    signal to reduce fast capacitative currents. It is applied to voltages, the
    manual is less clear whether it is applied to currents too.

    The quoted values are stated to be the filter's "rise time", which is the
    time needed for the signal to go from 10% to 90% of its step response.
    However, measurements indicate real rise times are longer (approximately
    40us in the 20us setting), so these values should be treated as nominal
    rather than actual results.
    """
    BW2 = 0
    BW20 = 1

    def __str__(self):
        if self is StimulusFilterSetting.BW2:
            return 'Bessel 2 us (off)'
        else:
            return 'Bessel 20 us (on)'


#
# From StimFile_v9.txt
# (* RootRecord        = RECORD *)
# roVersion            =   0; (* INT32 *)
# roMark               =   4; (* INT32 *)
# roVersionName        =   8; (* String32Type *)
# roMaxSamples         =  40; (* INT32 *)
#    roFiller1         =  44; (* INT32 *)
#                               (* StimParams     = 10  *)
#                               (* StimParamChars = 320 *)
# roParams             =  48; (* ARRAY[0..9] OF LONGREAL *)
# roParamText          = 128; (* ARRAY[0..9],[0..31]OF CHAR *)
# roReserved           = 448; (* String128Type *)
#    roFiller2         = 576; (* INT32 *)
# roCRC                = 580; (* CARD32 *)
# RootRecSize          = 584;      (* = 73 * 8 *)
#
class StimulusFile(TreeNode):
    """
    Represents the "stimulus file" section of a PatchMaster bundle (.pgf).

    Each ``PulsedFile`` contains zero or more :class:`Stimulus` objects.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._version = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        start = handle.tell()
        handle.seek(start + 8)
        self._version = reader.str(32)

    def version(self):
        """
        Returns a (hard-to-parse) string representation of this file's
        PatchMaster format version.
        """
        return self._version


#
# From StimFile_v9.txt
# (* StimulationRecord = RECORD *)
# stMark               =   0; (* INT32 *)
# stEntryName          =   4; (* String32Type *)
# stFileName           =  36; (* String32Type *)
# stAnalName           =  68; (* String32Type *)
# stDataStartSegment   = 100; (* INT32 *)
# stDataStartTime      = 104; (* LONGREAL *)
# stSampleInterval     = 112; (* LONGREAL *)
# stSweepInterval      = 120; (* LONGREAL *)
# stLeakDelay          = 128; (* LONGREAL *)
# stFilterFactor       = 136; (* LONGREAL *)
# stNumberSweeps       = 144; (* INT32 *)
# stNumberLeaks        = 148; (* INT32 *)
# stNumberAverages     = 152; (* INT32 *)
# stActualAdcChannels  = 156; (* INT32 *)
# stActualDacChannels  = 160; (* INT32 *)
# stExtTrigger         = 164; (* BYTE *)
# stNoStartWait        = 165; (* BOOLEAN *)
# stUseScanRates       = 166; (* BOOLEAN *)
# stNoContAq           = 167; (* BOOLEAN *)
# stHasLockIn          = 168; (* BOOLEAN *)
#    stOldStartMacKind = 169; (* CHAR *)
#    stOldEndMacKind   = 170; (* BOOLEAN *)
# stAutoRange          = 171; (* BYTE *)
# stBreakNext          = 172; (* BOOLEAN *)
# stIsExpanded         = 173; (* BOOLEAN *)
# stLeakCompMode       = 174; (* BOOLEAN *)
# stHasChirp           = 175; (* BOOLEAN *)
#    stOldStartMacro   = 176; (* String32Type *)
#    stOldEndMacro     = 208; (* String32Type *)
# sIsGapFree           = 240; (* BOOLEAN *)
# sHandledExternally   = 241; (* BOOLEAN *)
#    stFiller1         = 242; (* BOOLEAN *)
#    stFiller2         = 243; (* BOOLEAN *)
# stCRC                = 244; (* CARD32 *)
# StimulationRecSize   = 248;      (* = 31 * 8 *)
#
class Stimulus(TreeNode):
    """
    Represents a "stimulation" record.

    Each Stimulus is made up of zero or more :class:`StimulusChannel` objects.
    These can be in AD mode, DA mode, or both. Iterating over a
    :class:`Stimulus` will return channels in either mode. To iterate only over
    AD or DA channels, use :meth:`ad_channels()` and :meth:`da_channels`.

    This class is mostly useful to access DA channel information, such as the
    applied stimulus. For the most common stimuli, a reconstruction can be made
    using :meth:`protocol` or :meth:`reconstruction`.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._label = None

        # Sample interval. All Segment durations are an integer multiple of
        # this interval.
        self._dt = None

        # From experimenting with the interface, and from absence of anything
        # to the contrary in the manual, the sweep interval is NOT necessarily
        # an integer multiple of the
        self._sweep_interval = None  # Waiting time between sweeps (s)

        # Number of sweeps in this stimulus (same for each channel)
        self._sweep_count = None

        # Declared number of channels in AD mode or DA mode (each
        # StimulusChannel can be in either mode or both)
        self._n_adc_channels = None
        self._n_dac_channels = None
        self._da_channels = []
        self._ad_channels = []

        # The preferred DA channel, either the first found or the first found
        # with full support.
        self._preferred_da_channel = None

        # Unsupported ramp definitions
        self._use_scan_rates = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        start = handle.tell()

        handle.seek(start + 4)
        self._label = reader.str(32)
        handle.seek(start + 112)  # stSampleInterval = 112; (* LONGREAL *)
        self._dt = reader.read1('d')
        handle.seek(start + 120)  # stSweepInterval = 120; (* LONGREAL *)
        self._sweep_interval = reader.read1('d')
        handle.seek(start + 144)  # stNumberSweeps = 144; (* INT32 *)
        self._sweep_count = reader.read1('i')

        # Filterfactor: Determines desired filtering frequency as a function of
        # sampling rate. Is overruled by autofilter when enabled.
        # handle.seek(start + 136)  # stFilterFactor = 136; (* LONGREAL *)
        # self._filter_factor = reader.read1('d')

        handle.seek(start + 156)  # stActualAdcChannels  = 156; (* INT32 *)
        self._n_adc_channels = reader.read1('i')
        handle.seek(start + 160)  # stActualDacChannels  = 160; (* INT32 *)
        self._n_dac_channels = reader.read1('i')

        # Scan rates can be used to set ramp duration
        handle.seek(start + 166)  # stUseScanRates = 166; (* BOOLEAN *)
        self._use_scan_rates = (reader.read1('b') == 1)

    def _read_finalize(self):
        # See TreeNode._read_finalize

        # Find AD channels
        for c in self:
            if c.ad_enabled():
                self._ad_channels.append(c)
        assert len(self._ad_channels) == self._n_adc_channels

        # Find DA channels
        for c in self:
            if c.da_enabled():
                self._da_channels.append(c)
        assert len(self._da_channels) == self._n_dac_channels

        # Set preferred da channel: use first supported, or simply first
        if self._da_channels:
            self._preferred_da_channel = self._da_channels[0]
            for c in self._da_channels:
                if c.supported():
                    self._preferred_da_channel = c
                    break

    def __str__(self):
        return f'Stimulus "{self._label}"'

    def ad_channels(self):
        """
        Returns a list containing the subset of this Stimulus's channels for
        which AD (recording) is enabled.
        """
        return list(self._ad_channels)

    def da_channels(self, supported_only=False):
        """
        Returns a list containing the subset of this Stimulus's channels for
        which DA (output) is enabled.

        If ``supported_only`` is set, only channels for which reconstruction is
        supported are returned.
        """
        if supported_only:
            return [c for c in self._da_channels if c.supported()]
        return list(self._da_channels)

    def all_segments_stored(self):
        """
        Returns ``True`` if all of this stimulus's segments should be stored.

        A :class:`NoDAChannelError` will be raised if there is no DA channel to
        determine this from.
        """
        if self._preferred_da_channel is None:
            raise NoDAChannelError  # pragma: no cover
        return self._preferred_da_channel.all_segments_stored()

    def label(self):
        """ Returns this stimulus's name. """
        return self._label

    def protocol(self, channel=None, tu='ms', vu='mV', cu='pA', n_digits=9):
        """
        Generates a :class:`myokit.Protocol` corresponding to this stimulus.

        If ``channel`` is ``None``, the channel will be automatically selected.
        In this case, a :class:`NoDAChannelError` is raised if no DA channel is
        found. If set, ``channel`` should be an integer index into this
        Stimulus's channels (using the PatchMasterFile native indexing) or a
        :class:`StimulusChannel` from this Stimulus.

        A ``NotImplementedError`` is raised if unsupported features are used
        in the stimulus, or if the stimulus contains segments that are not
        stored.

        Support notes:

        - Only stimuli with constant segments are supported (so no ramps,
          continuous, etc.)
        - Deriving values from parameters is not supported.
        - File templates are not supported.
        - Constant segments with a zero duration are ignored.

        """
        # Get channel
        if channel is None:
            channel = self._preferred_da_channel
            if channel is None:  # pragma: no cover
                raise NoDAChannelError()
        elif isinstance(channel, StimulusChannel):
            if channel.parent() is not self:
                raise ValueError('Channel from wrong stimulus')
        else:
            channel = self[channel]

        return channel._protocol(
            self._sweep_count, self._sweep_interval, self._dt,
            tu, vu, cu, n_digits)

    def reconstruction(self, channel=None, join_sweeps=False):
        """
        Returns a reconstructed D/A signal corresponding to this stimulus.

        If ``channel`` is ``None``, the channel will be automatically selected.
        In this case, a :class:`NoDAChannelError` is raised if no DA channel is
        found. If set, ``channel`` should be an integer index into this
        Stimulus's channels (using the PatchMasterFile native indexing) or a
        :class:`StimulusChannel` from this Stimulus.

        A ``NotImplementedError`` is raised if unsupported features are used
        in the stimulus.

        Points are only returned at times when recordings were made: times
        between sweeps are not included in the returned output. If this
        stimulus contains segments which are not stored, these are omitted from
        the reconstruction and a warning is raised.
        """
        # Get channel
        if channel is None:
            channel = self._preferred_da_channel
            if channel is None:  # pragma: no cover
                raise NoDAChannelError()
        elif isinstance(channel, StimulusChannel):
            if channel.parent() is not self:
                raise ValueError('Channel from wrong stimulus')
        else:
            channel = self[channel]

        return channel._reconstruction(
            self._sweep_count, self._sweep_interval, self._dt, join_sweeps)

    def sampling_interval(self):
        """ Returns this stimulus's sampling interval (in seconds). """
        return self._dt

    def sweep_count(self):
        """ Returns this stimulus's sweep count. """
        return self._sweep_count

    def sweep_durations(self):
        """
        Returns the (intended) durations of this stimulus's sweeps, as a list
        of times in seconds.

        This method returns the duration of all segments in the sweeps, whether
        they are stored or not. As a result, it may not match
        :meth:`Sweep.duration()`, and is not necessarily equal to the sampling
        interval multiplied by :meth:`sweep_sample_counts`.

        By contrast, the sweep interval does not affect the returned values,
        which only measure combined segment durations.
        """
        if self._preferred_da_channel is None:  # pragma: no cover
            raise NoDAChannelError
        return self._preferred_da_channel._sweep_sample_counts(
            self._sweep_count, self._dt, include_unstored=True) * self._dt

    def sweep_interval(self):
        """
        Returns this stimulus's sweep interval, defined as the interval between
        one sweep _starting_ and the next sweep _starting_.

        Note that the interface also allows you to specify a "sweep delay",
        defined as the interval between one sweep _ending_ and the next sweep
        starting. This is not present in the file, so is presumably translated
        to a sweep interval.
        """
        return self._sweep_interval

    def sweep_sample_counts(self):
        """
        Returns the (intended) number of samples stored during each of this
        stimulus's sweeps.

        No samples will be counted for segments that are not stored.

        A :class:`NoDAChannelError` will be raised if there is no DA channel to
        determine the sample counts from.
        """
        if self._preferred_da_channel is None:  # pragma: no cover
            raise NoDAChannelError
        return self._preferred_da_channel._sweep_sample_counts(
            self._sweep_count, self._dt, include_unstored=False)

    def sweep_starts(self):
        """
        Returns the (aimed for) starting time of all sweeps, relative to the
        first.

        If a sweep interval was specified, this will determine the start times.
        If the sweep interval is zero, the starting times will be determined
        from a DA channel. In this case, a :class:`NoDAChannelError` will be
        raised if there is no DA channel to determine them from.
        """
        if self._sweep_interval == 0:
            if self._preferred_da_channel is None:  # pragma: no cover
                raise NoDAChannelError

            starts = np.zeros(self._sweep_count, dtype=float)
            counts = self._preferred_da_channel._sweep_sample_counts(
                self._sweep_count, self._dt, include_unstored=True)
            starts[1:] = np.cumsum(counts[:-1]) * self._dt

        else:
            starts = np.arange(self._sweep_count) * self._sweep_interval

        return starts


class NoDAChannelError(myokit.MyokitError):
    """
    Raised if a D/A channel is required, but can not be found in a
    :class:`Stimulus`.
    """
    def __init__(self):  # pragma: no cover
        super().__init__('No DA Channel found')


#
# From StimFile_v9.txt
# (* ChannelRecord     = RECORD *)
# chMark               =   0; (* INT32 *)
# chLinkedChannel      =   4; (* INT32 *)
# chCompressionFactor  =   8; (* INT32 *)
# chYUnit              =  12; (* String8Type *)
# chAdcChannel         =  20; (* INT16 *)
# chAdcMode            =  22; (* BYTE *)
# chDoWrite            =  23; (* BOOLEAN *)
# stLeakStore          =  24; (* BYTE *)
# chAmplMode           =  25; (* BYTE *)
# chOwnSegTime         =  26; (* BOOLEAN *)
# chSetLastSegVmemb    =  27; (* BOOLEAN *)
# chDacChannel         =  28; (* INT16 *)
# chDacMode            =  30; (* BYTE *)
# chHasLockInSquare    =  31; (* BYTE *)
# chRelevantXSegment   =  32; (* INT32 *)
# chRelevantYSegment   =  36; (* INT32 *)
# chDacUnit            =  40; (* String8Type *)
# chHolding            =  48; (* LONGREAL *)
# chLeakHolding        =  56; (* LONGREAL *)
# chLeakSize           =  64; (* LONGREAL *)
# chLeakHoldMode       =  72; (* BYTE *)
# chLeakAlternate      =  73; (* BOOLEAN *)
# chAltLeakAveraging   =  74; (* BOOLEAN *)
# chLeakPulseOn        =  75; (* BOOLEAN *)
# chStimToDacID        =  76; (* SET16 *)
# chCompressionMode    =  78; (* SET16 *)
# chCompressionSkip    =  80; (* INT32 *)
# chDacBit             =  84; (* INT16 *)
# chHasLockInSine      =  86; (* BOOLEAN *)
# chBreakMode          =  87; (* BYTE *)
# chZeroSeg            =  88; (* INT32 *)
# chStimSweep          =  92; (* INT32 *)
# chSine_Cycle         =  96; (* LONGREAL *)
# chSine_Amplitude     = 104; (* LONGREAL *)
# chLockIn_VReversal   = 112; (* LONGREAL *)
# chChirp_StartFreq    = 120; (* LONGREAL *)
# chChirp_EndFreq      = 128; (* LONGREAL *)
# chChirp_MinPoints    = 136; (* LONGREAL *)
# chSquare_NegAmpl     = 144; (* LONGREAL *)
# chSquare_DurFactor   = 152; (* LONGREAL *)
# chLockIn_Skip        = 160; (* INT32 *)
# chPhoto_MaxCycles    = 164; (* INT32 *)
# chPhoto_SegmentNo    = 168; (* INT32 *)
# chLockIn_AvgCycles   = 172; (* INT32 *)
# chImaging_RoiNo      = 176; (* INT32 *)
# chChirp_Skip         = 180; (* INT32 *)
# chChirp_Amplitude    = 184; (* LONGREAL *)
# chPhoto_Adapt        = 192; (* BYTE *)
# chSine_Kind          = 193; (* BYTE *)
# chChirp_PreChirp     = 194; (* BYTE *)
# chSine_Source        = 195; (* BYTE *)
# chSquare_NegSource   = 196; (* BYTE *)
# chSquare_PosSource   = 197; (* BYTE *)
# chChirp_Kind         = 198; (* BYTE *)
# chChirp_Source       = 199; (* BYTE *)
# chDacOffset          = 200; (* LONGREAL *)
# chAdcOffset          = 208; (* LONGREAL *)
# chTraceMathFormat    = 216; (* BYTE *)
# chHasChirp           = 217; (* BOOLEAN *)
# chSquare_Kind        = 218; (* BYTE *)
#    chFiller1         = 219; (* ARRAY[0..5] OF CHAR *)
# chSquare_BaseIncr    = 224; (* LONGREAL *)
# chSquare_Cycle       = 232; (* LONGREAL *)
# chSquare_PosAmpl     = 240; (* LONGREAL *)
# chCompressionOffset  = 248; (* INT32 *)
# chPhotoMode          = 252; (* INT32 *)
# chBreakLevel         = 256; (* LONGREAL *)
# chTraceMath          = 264; (* String128Type *)
#    chFiller2         = 392; (* INT32 *)
# chCRC                = 396; (* CARD32 *)
# ChannelRecSize       = 400;     (* = 50 * 8 *)
#
class StimulusChannel(TreeNode):
    """
    Represents a channel inside a :class:`Stimulus`.

    Each ``StimulusChannel`` contains zero or more :class:`StimulusSegment`
    objects.
    """
    def __init__(self, parent):
        super().__init__(parent)

        self._unit = None
        self._amplifier_mode = None

        # Interpretation of "voltage" in segments
        self._v_hold = None
        self._use_stim_scale = None
        self._use_relative = None
        self._use_file_template = None

        # Segment used to determine TrZeroData
        self._zero_segment = None

        # AD and DA modes, assuming non zero means enabled.
        self._ad_enabled = None
        self._da_enabled = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        start = handle.tell()

        handle.seek(start + 22)  # chAdcMode =  22; (* BYTE *)
        self._ad_enabled = (reader.read1('b') != 0)
        handle.seek(start + 25)     # chAmplMode = 25; (* BYTE *)
        self._amplifier_mode = AmplifierMode(reader.read1('b'))
        handle.seek(start + 30)     # chDacMode =  30; (* BYTE *)
        self._da_enabled = (reader.read1('b') != 0)

        handle.seek(start + 40)     # chDacUnit = 40; (* String8Type *)
        self._unit = reader.str(8)
        self._v_hold = reader.read1('d')  # chHolding =  48; (* LONGREAL *)

        handle.seek(start + 76)     # chStimToDacID = 76; (* SET16 *)
        flags = _StimulusChannelDACFlags(reader.read('?' * 16))
        self._use_stim_scale = flags.use_stim_scale
        self._use_relative = flags.use_relative
        self._use_file_template = flags.use_file_template

        handle.seek(start + 88)     # chZeroSeg =  88; (* INT32 *)
        self._zero_segment = reader.read1('i')

        # Convert unit
        if self._unit == 'A':
            # It appears that segments stored as 'A' are in nA
            self._unit = myokit.units.nA
        elif self._unit == 'V':
            self._unit = myokit.units.V
        else:  # pragma: no cover
            self._unit = f'Unsupported units {self._unit}'

    def __str__(self):
        return (f'StimulusChannel in {self._amplifier_mode} mode and units'
                f' {self._unit}')

    def ad_enabled(self):
        """ Return ``True`` if this channel is used for AD (reading). """
        return self._ad_enabled

    def all_segments_stored(self):
        """
        Returns ``True`` if all this channel's segments should be stored.
        """
        return all(s.segment_storage() is SegmentStorage.STORED for s in self)

    def amplifier_mode(self):
        """
        Returns the :class:`AmplifierMode` that this channel was recorded in.
        """
        return self._amplifier_mode

    def da_enabled(self):
        """ Return ``True`` if this channel is used for DA (writing). """
        return self._da_enabled

    def _protocol(self, sweep_count, sweep_interval, sampling_interval,
                  tu='ms', vu='mV', cu='pA', n_digits=9):
        """
        Generates a :class:`myokit.Protocol` corresponding to this channel, or
        raises a ``NotImplementedError`` if unsupported features are required.

        A :class:`NotImplementedError` is raised if the stimulus contains
        segments that are not stored.

        See :meth:`Stimulus.protocol()` for details.
        """
        self._supported()

        # Unstored segments are not supported: These seem like a very bad idea
        # if you want to simulate the experiment.
        if not self.all_segments_stored():
            raise NotImplementedError(
                'Protocol generation is not supported for stimulus'
                f' "{self._parent._label}", which contains segments that are'
                ' applied but not stored.')

        # Get durations and values
        durations = []
        values = []
        for seg in self:
            # Guaranteed to all be stored by check above
            durations.append(seg._sample_counts(
                sweep_count, sampling_interval, True) * sampling_interval)

            # Steps guaranteed to be constant by _supported() call
            values.append(seg._values(
                sweep_count, self._v_hold, self._use_relative))

        # Get unit conversion factors
        tf = float(myokit.Unit.conversion_factor(myokit.units.s, tu))
        if self._unit is myokit.units.V:
            df = float(myokit.Unit.conversion_factor(self._unit, vu))
        else:  # Guaranteed to be nA by _supported() call
            df = float(myokit.Unit.conversion_factor(self._unit, cu))

        # Generate and return
        offset = 0
        p = myokit.Protocol()
        for sweep in range(sweep_count):
            t = offset
            for segment in range(len(self)):
                d = durations[segment][sweep]
                v = values[segment][sweep]
                if d != 0:  # Silently ignore duration=0 steps
                    p.schedule(
                        level=round(v * df, n_digits),
                        start=round(t * tf, n_digits),
                        duration=round(d * tf, n_digits))
                    t += d
            offset = t if sweep_interval == 0 else (1 + sweep) * sweep_interval

        return p

    def _reconstruction(self, sweep_count, sweep_interval, sampling_interval,
                        join_sweeps=False):
        """
        Returns a reconstructed D/A signal corresponding to this stimulus
        channel, with the given number of sweeps.

        Points are only returned for times when recordings were made: times and
        stimulus values applied between sweeps or during "Not stored" segments
        are not included. If this situation is encountered, a warning is
        raised.
        """
        self._supported()

        # Warn about ignored time points, but continue
        if not self.all_segments_stored():
            warnings.warn(
                f'Stimulus "{self._parent._label}" contains segments that are'
                ' applied but not stored. The returned protocol omits these'
                ' and so can not be used to simulate the experiment.')

        # Create per-sweep arrays of times and values
        times = [[] for _ in range(sweep_count)]
        values = [[] for _ in range(sweep_count)]

        # Loop over segments
        offsets = np.zeros(sweep_count, dtype=int)
        for s in self:
            # Note: values() returns values for unstored, but these will be
            # filtered out by combining with _sample_counts (n will be 0)
            vs = s._values(sweep_count, self._v_hold, self._use_relative)
            ns = s._sample_counts(
                sweep_count, sampling_interval, include_unstored=False)
            for st, sv, n, v, offset in zip(times, values, ns, vs, offsets):
                st.append(offset + np.arange(n))

                # TODO: Add non-constant values here
                sv.append(np.ones(n) * v)
            offsets += ns

        # Join segments
        times = [np.concatenate(t) for t in times]
        values = [np.concatenate(v) for v in values]

        # Convert sample counts to times
        if sweep_interval == 0:
            for i in range(1, sweep_count):  # pragma: no cover
                times[i] += (1 + times[i - 1][-1])
            for i in range(sweep_count):
                times[i] = times[i] * sampling_interval
        else:
            for i in range(sweep_count):
                times[i] = i * sweep_interval + times[i] * sampling_interval

        # Join if requested, and return
        if join_sweeps:
            return np.concatenate(times), np.concatenate(values)
        return times, values

    def _supported(self):
        """
        Check for unsupported features and raises a NotImplementedError if they
        are encountered.
        """
        # Scaling has to use the "standard conversion" method
        if not self._use_stim_scale:
            # See "10.9.1 DA output channel settings" in the manual
            raise NotImplementedError(
                'Unsupported feature: non-standard D/A conversion.')

        # File templates are not supported
        if self._use_file_template:
            raise NotImplementedError(
                'Unsupported feature: channel uses a stimulus file.')

        # All segments are constant
        for seg in self:
            if seg.segment_class() is not SegmentClass.CONSTANT:
                raise NotImplementedError(
                    f'Unsupported segment type: {seg.segment_class()}')

        # Units are of a supported type
        if self._unit not in (myokit.units.V, myokit.units.nA):
            raise NotImplementedError(self._unit)

    def supported(self):
        """
        Returns ``True`` if this channel's D/A signal can be reconstructed.
        """
        try:
            self._supported()
        except NotImplementedError:
            return False
        return True

    def support_str(self):
        """
        Returns a string indicating support for this channel.

        Supported channels return ``"Supported"``, unsupported channels return
        a string detailing the reason this channel is not supported.
        """
        try:
            self._supported()
        except NotImplementedError as e:
            return str(e)
        return 'Supported'

    def _sweep_sample_counts(
            self, sweep_count, sampling_interval, include_unstored):
        """
        Returns the (intended) number of samples in each of this channel's
        sweeps.
        """
        return np.sum(np.array([
            s._sample_counts(sweep_count, sampling_interval, include_unstored)
            for s in self]), axis=0)

    def zero_segment(self):
        """
        Returns the index of the segment to use for "zero offset subtraction".

        Counting starts at 1, a zero segment of 0 indicates subtraction is
        disabled.
        """
        return self._zero_segment

    def unit(self):
        """ Returns the units that this channel's output is in. """
        return self._unit


#
# From StimFile_v9.txt
# (* StimToDacID : Specifies how to convert the Segment "Voltage" to the actual
#                  voltage sent to the DAC
#    -> meaning of bits:
#        bit 0 (UseStimScale)    -> use StimScale
#        bit 1 (UseRelative)     -> relative to Vmemb
#        bit 2 (UseFileTemplate) -> use file template
#        bit 3 (UseForLockIn)    -> use for LockIn computation
#        bit 4 (UseForWavelength)
#        bit 5 (UseScaling)
#        bit 6 (UseForChirp)
#        bit 7 (UseForImaging)
#        bit 14 (UseReserved)
#        bit 15 (UseReserved)
# *)
#
class _StimulusChannelDACFlags:
    """
    Takes a ``StimToDacID`` list of bools and sets them as named properties.

    See "10.9.1 DA output channel settings" in the manual.
    """
    def __init__(self, bools):
        self.use_stim_scale = bools[0]      # Apply "standard conversion"
        self.use_relative = bools[1]        # Relative to holding
        self.use_file_template = bools[2]   # Use recorded wave form
        self.use_for_lock_in = bools[3]
        self.use_for_wavelength = bools[4]
        self.use_scaling = bools[5]
        self.use_for_chirp = bools[6]
        self.use_for_imaging = bools[7]


class AmplifierMode(enum.Enum):
    """ Amplifier mode """
    ANY = 0
    VC = 1
    CC = 2
    # IDENSITY = 3

    def __str__(self):
        if self is AmplifierMode.ANY:
            return 'any'
        elif self is AmplifierMode.VC:
            return 'voltage clamp'
        else:
            return 'current clamp'


#
# From StimFile_v9.txt
# (* StimSegmentRecord = RECORD *)
# seMark               =   0; (* INT32 *)
# seClass              =   4; (* BYTE *)
# seStoreKind          =   5; (* BYTE *)
# seVoltageIncMode     =   6; (* BYTE *)
# seDurationIncMode    =   7; (* BYTE *)
# seVoltage            =   8; (* LONGREAL *)
# seVoltageSource      =  16; (* INT32 *)
# seDeltaVFactor       =  20; (* LONGREAL *)
# seDeltaVIncrement    =  28; (* LONGREAL *)
# seDuration           =  36; (* LONGREAL *)
# seDurationSource     =  44; (* INT32 *)
# seDeltaTFactor       =  48; (* LONGREAL *)
# seDeltaTIncrement    =  56; (* LONGREAL *)
#    seFiller1         =  64; (* INT32 *)
# seCRC                =  68; (* CARD32 *)
# seScanRate           =  72; (* LONGREAL *)
# StimSegmentRecSize   =  80;      (* = 10 * 8 *)
#
class Segment(TreeNode):
    """
    Represents a segment of a stimulus.
    """
    def __init__(self, parent):
        super().__init__(parent)

        self._class = None
        self._storage = None

        # Value, usually voltage in V
        self._value_base = None
        self._value_increment = None
        self._value_delta = None
        self._value_factor = None
        self._value_from_holding = False
        self._value_from_parameter = None

        # Duration, in s
        self._duration_base = None
        self._duration_increment = None
        self._duration_delta = None
        self._duration_factor = None
        self._duration_from_holding = False
        self._duration_from_parameter = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties

        start = handle.tell()
        handle.seek(start + 4)
        self._class = SegmentClass(reader.read1('b'))
        self._storage = SegmentStorage(reader.read1('b'))
        self._value_increment = SegmentIncrement(reader.read1('b'))
        self._duration_increment = SegmentIncrement(reader.read1('b'))

        self._value_base = reader.read1('d')
        value_source = reader.read1('i')
        self._value_from_holding = (value_source == 1)
        self._value_from_parameter = (value_source > 1)
        self._value_factor = reader.read1('d')
        self._value_delta = reader.read1('d')

        self._duration_base = reader.read1('d')
        duration_source = reader.read1('i')
        self._duration_from_holding = (duration_source == 1)  # Can't happen ?
        self._duration_from_parameter = (duration_source > 1)
        self._duration_factor = reader.read1('d')
        self._duration_delta = reader.read1('d')

    def __str__(self):
        d = self._str(
            self._duration_base, self._duration_delta,
            self._duration_factor, self._duration_increment,
            self._duration_from_holding, self._duration_from_parameter)
        v = self._str(
            self._value_base, self._value_delta,
            self._value_factor, self._value_increment,
            self._value_from_holding, self._value_from_parameter)
        s = ''
        if self._storage is not SegmentStorage.STORED:
            s = f' ({self._storage})'
        return f'{self._class} segment with duration {d} and value {v}{s}'

    def _str(self, base, delta, factor, mode, from_holding, from_parameter):
        """ Formats a value or duration. """
        if from_holding:  # pragma: no cover
            return 'from holding'
        elif from_parameter:  # pragma: no cover
            return 'from parameter'

        if delta == 0 and factor == 1:
            return f'{base}'
        elif not mode.is_logarithmic():
            if factor == 1:
                return f'{mode}({base}, d={delta})'
            elif delta == 0 and not mode.is_logarithmic():
                return f'{mode}({base}, f={factor})'
        return f'{mode}({base}, d={delta}, f={factor})'

    def duration_base(self):
        """
        Returns the base level (first sweep) duration for this segment, or
        ``None`` if the duration is set from a parameter.
        """
        if (self._duration_from_holding     # pragma: no cover
                or self._duration_from_parameter):
            return None
        return self._duration_base

    def duration_delta(self):
        """
        Returns the duration "delta" for this segment, or 0 if not set.

        The interpretation of the returned value depends on the increment mode
        given by :meth:`duration_increment_mode`.
        """
        return self._duration_delta

    def duration_factor(self):
        """
        Returns the duration "factor" for this segment, or 0 if not set.

        The interpretation of the returned value depends on the increment mode
        given by :meth:`duration_increment_mode`.
        """
        return self._duration_factor

    def duration_increment_mode(self):
        """ Returns the duration ``SegmentIncrement`` for this segment. """
        return self._duration_increment

    def segment_class(self):
        """ Returns this segment's :class:`SegmentClass`. """
        return self._class

    def segment_storage(self):
        """ Returns this segment's :class:`SegmentStorage`. """
        return self._storage

    def value_base(self):
        """
        Returns the base level (first sweep) value for this segment, or
        ``None`` if the value is set from a parameter or from holding.
        """
        if (self._value_from_holding    # pragma: no cover
                or self._value_from_parameter):
            return None
        return self._value_base

    def value_delta(self):
        """
        Returns the value "delta" for this segment, or 0 if not set.

        The interpretation of the returned value depends on the increment mode
        given by :meth:`value_increment_mode`.
        """
        return self._value_delta

    def value_factor(self):
        """
        Returns the value "factor" for this segment, or 0 if not set.

        The interpretation of the returned value depends on the increment mode
        given by :meth:`value_increment_mode`.
        """
        return self._value_factor

    def value_increment_mode(self):
        """ Returns the value ``SegmentIncrement`` for this segment. """
        return self._value_increment

    def _sample_counts(self, sweep_count, sampling_interval, include_unstored):
        """
        Returns the sweep durations as integer multiples of the sampling
        interval.

        For example, in a 3 sweep stimulus with 10ms sweeps and a sampling
        interval of 2ms this will return ``[5, 5, 5]``.

        This method can return the actual duration divided by the sample count,
        if ``include_unstored=True`. Or it can return the number of stored
        samples, if ``include_unstored=False``.

        Arguments:

        ``sweep_count``
            The number of sweeps that will be run.
        ``sampling_interval``
            The sampling interval.
        ``include_unstored``
            Set to ``True`` to return the sample counts if all segments had
            been stored.

        """
        # Setting from parameters is not supported
        if self._duration_from_parameter:  # pragma: no cover
            raise NotImplementedError('Segment duration from parameter.')

        # Setting from holding potential shouldn't be supported
        if self._duration_from_holding:  # pragma: no cover
            raise NotImplementedError('Segment duration from v_hold')

        # Unhandled situation: non-constant single-use segment
        # Manual does not say what happens, not near amp right now to check
        if self._storage in (  # pragma: no cover
                SegmentStorage.FIRST, SegmentStorage.LAST):
            if not (self._duration_delta == 0 and self._duration_factor == 1):
                raise NotImplementedError(
                    f'Unhandled case. Segment with storage {self._strage} has'
                    f' non-constant duration: {self}.')

        # Not-stored and not including unstored? Then return 0
        stored = self._storage is SegmentStorage.STORED
        if not (stored or include_unstored):
            return np.zeros(sweep_count, dtype=int)

        # Get durations, convert to sample counts
        durations = self._duration_increment.values(
            sweep_count,
            self._duration_base,
            self._duration_delta,
            self._duration_factor)
        sample_counts = np.rint(durations / sampling_interval).astype(int)

        # Handle constant-valued FIRST and LAST
        if self._storage is SegmentStorage.FIRST:  # pragma: no cover
            sample_counts[1:] = 0
        elif self._storage is SegmentStorage.LAST:  # pragma: no cover
            sample_counts[:-1] = 0

        return sample_counts

    def _values(self, sweep_count, v_hold, relative):
        """
        Returns the target values of this segment, for the given number of
        sweeps.

        For example, if this is a ``Constant`` segment in a stimulus with 4
        sweeps, and its value increases with 0.02 V per sweep from a base value
        of -0.08 V, the returned values are ``[-0.08, -0.06, -0.04, -0.02]``.

        Values are returned regardless of whether the segment is stored or not.

        If unsupported features are encountered, a ``NotImplementedError`` is
        raised.

        Arguments:

        ``n``
            The number of sweeps
        ``v_hold``
            The holding potential; used if the segment is defined as "at
            holding potential" or if ``relative=True``.
        ``relative``
            Set to ``True`` if this segment's value is set relative to the
            holding potential.

        """
        # Setting from parameters is not supported
        if self._value_from_parameter:
            raise NotImplementedError('Segment value from parameter.')

        # Value from holding potential (can ignore ``relative`` here).
        if self._value_from_holding:  # pragma: no cover
            return np.ones(sweep_count) * v_hold

        # Unhandled situation: non-constant single-use segment
        # Manual does not say what happens, not near amp right now to check
        if self._storage in (  # pragma: no cover
                SegmentStorage.FIRST, SegmentStorage.LAST):
            if not (self._value_delta == 0 and self._value_factor == 1):
                raise NotImplementedError(
                    f'Unhandled case. Segment with storage {self._storage} has'
                    f' non-constant duration: {self}.')

        # Get values, adding holding potential if needed
        values = self._value_increment.values(
            sweep_count,
            self._value_base,
            self._value_delta,
            self._value_factor)
        if relative:  # pragma: no cover
            values += v_hold

        return values


class SegmentClass(enum.Enum):
    """ Type of segment """
    CONSTANT = 0
    RAMP = 1
    CONTINUOUS = 2
    SINE = 3
    SQUAREWAVE = 4
    CHIRPWAVE = 5
    # Photometry wave
    # Imaging wave

    def __str__(self):
        if self is SegmentClass.CONSTANT:
            return 'Constant'
        elif self is SegmentClass.RAMP:
            return 'Ramp'
        elif self is SegmentClass.CONTINUOUS:
            return 'Continuous'
        elif self is SegmentClass.SINE:
            return 'Sine wave'
        elif self is SegmentClass.SQUAREWAVE:
            return 'Square wave'
        else:
            return 'Chirp wave'


class SegmentStorage(enum.Enum):
    """ Segment storage mode """
    NOT_STORED = 0
    STORED = 1

    # The next two determine more than just storage:
    # "First Sweep: These segments are applied only on the first Sweep of the
    #  Series but are not stored."
    # "Last Sweep: These segments are applied only on the last Sweep of the
    #  Series but are not stored."
    FIRST = 2
    LAST = 3

    def __str__(self):
        if self is SegmentStorage.STORED:
            return 'Stored'
        elif self is SegmentStorage.NOT_STORED:
            return 'Not stored'
        elif self is SegmentStorage.FIRST:
            return 'Not stored, applied only on first sweep'
        else:
            return 'Not stored, applied only on last sweep'


class SegmentIncrement(enum.Enum):
    """
    Segment increment mode (for time or voltage).

    In PatchMaster v2x versions, the "Log" modes are enabled by selecting
    "dV * factor" for values, or "dt * factor" for durations.

    Values are calculated either from Equation 1::

        v[i] = b * f**i + d * i

    or, for logarithmic increments with ``f != 1``, from

        v[i = 0] = b
        v[i > 0] = b + d * f**(i - 1)

    Where ``b`` is the specified "base" value, ``d`` is the increment (or
    "delta"), and ``f`` is a factor.

    For n-sweeps, the indices ``i`` will range from ``0`` to ``n - 1``, with an
    ordering specified by the increment type, as detailed below.

    ``INCREASE``
        A simple ordering from 0 to ``n - 1``, with values calculated from
        Equation 1.
        Example indice ordering: ``0, 1, 2, 3, 4...``.
    ``INCREASE_R``
        Like ``INCREASE`` but in reverse: this means it does not start at ``b``
        but ends at it.
        Example indice ordering: ``10, 9, 8, 7, ...``.
    ``INCREASE_L``
        For a factor ``f == 1`` this is the same as ``INCREASE``. For a factor
        ``f != 1`` it uses the indices of ``INCREASE`` but with Equation 2.
    ``INCREASE_LR``
        Like ``INCREASE_L`` but in reverse (again ending at ``b``).
    ``INTERLEAVE``
        Like ``INCREASE`` but with a "three steps forward one step back"
        sequence of indices (except for the initial and final steps).
        Example indices with 8 sweeps: ``0, 2, 1, 4, 3, 6, 5, 7``.
        Example indices with 9 sweeps: ``0, 2, 1, 4, 3, 6, 5, 8, 7``.
    ``INTERLEAVE_R``
        Like ``INTERLEAVE`` but in reverse.
        Example indices with 8 sweeps: ``7, 5, 6, 3, 4, 1, 2, 0``.
    ``INTERLEAVE_L``
        For a factor ``f == 1`` this is the same as ``INTERLEAVE``, for
        ``f != 1`` it uses the same indices but Equation 2.
    ``INTERLEAVE_LR``
        For a factor ``f == 1`` this is the same as ``INTERLEAVE_R``, for
        ``f != 1`` it uses the same indices but Equation 2.
    ``ALTERNATE``
        Indices are alternatly taken from the sequence ``0, 1, 2, ...`` or from
        ``n-1, n-2, n-3, ...``.
        Example indices for 8 sweeps: ``0, 7, 1, 6, 2, 5, 3, 4``.
        Example indices for 9 sweeps: ``0, 8, 1, 7, 2, 6, 3, 5, 4``.
    ``ALTERNATE_L``
        For a factor ``f == 1`` this is the same as ``ALTERNATE``. For a factor
        ``f != 1`` it uses the indices of ``ALTERNATE`` but with Equation 2.
    ``TOGGLE``
        Indices start at ``0``, then alternately follow ``1, 2, 3, ...`` and
        ``-1, -2, -3, ...``. As a result, values go both up and down from
        ``b``.
        Example indices with 8 sweeps: ``0, 1, -1, 2, -2, 3, -3, 4``
        Example indices with 9 sweeps: ``0, 1, -1, 2, -2, 3, -3, 4, -4``

    The NEXT version of the software introduces a second Toggle mode, but this
    is not yet supported here.

    The v2x versions call the reversed options "decreasing", which is a bit
    confusing as the values do not decrease from the base value ``b``, but
    instead traverse the increasing sequence in reverse.

    For example, an increase with ``b = 2, d = 2, f = 1`` with 4 sweeps results
    in ``2, 4, 6, 8`` while a "decrease" with the same parameters yields
    ``8, 6, 4, 2``.
    """
    INCREASE = 0
    INCREASE_R = 1
    INTERLEAVE = 2
    INTERLEAVE_R = 3
    ALTERNATE = 4
    INCREASE_L = 5
    INCREASE_LR = 6
    INTERLEAVE_L = 7
    INTERLEAVE_LR = 8
    ALTERNATE_L = 9
    TOGGLE_INCREMENT = 10
    TOGGLE_POTENTIAL = 11  # TODO: The value for "toggle potential" is a guess

    def __str__(self):
        if self is SegmentIncrement.INCREASE:
            return 'increase'
        elif self is SegmentIncrement.INCREASE_R:
            return 'increase_rev'
        elif self is SegmentIncrement.INCREASE_L:
            return 'increase_log'
        elif self is SegmentIncrement.INCREASE_LR:
            return 'increase_log_rev'
        elif self is SegmentIncrement.INTERLEAVE:
            return 'interleave'
        elif self is SegmentIncrement.INTERLEAVE_R:
            return 'interleave_rev'
        elif self is SegmentIncrement.INTERLEAVE_L:
            return 'interleave_log'
        elif self is SegmentIncrement.INTERLEAVE_LR:
            return 'interleave_log_rev'
        elif self is SegmentIncrement.ALTERNATE:
            return 'alternate'
        elif self is SegmentIncrement.ALTERNATE_L:
            return 'alternate_log'
        elif self is SegmentIncrement.TOGGLE_INCREMENT:
            return 'toggle_increment'
        elif self is SegmentIncrement.TOGGLE_POTENTIAL:
            return 'toggle_potential'
        else:
            raise NotImplementedError('Unhandled increment type {self}')

    def is_logarithmic(self):
        """
        Returns true if this increment mode uses the "logarithmic" equation.
        """
        return self in (
            SegmentIncrement.INCREASE_L,
            SegmentIncrement.INCREASE_LR,
            SegmentIncrement.INTERLEAVE_L,
            SegmentIncrement.INTERLEAVE_LR,
            SegmentIncrement.ALTERNATE_L)

    def indices(self, n):
        """
        Returns ``n`` indices ``i``, ordered according to this increment.

        Note that these are values to use in a calculation, not array indices.
        In particular, for "toggle" the indices can be negative.
        """
        S = SegmentIncrement
        i = np.arange(n)
        if self in (S.INCREASE, S.INCREASE_L):
            return i
        if self in (S.INCREASE_R, S.INCREASE_LR):
            return i[::-1]
        elif self in (S.INTERLEAVE, S.INTERLEAVE_L,
                      S.INTERLEAVE_R, S.INTERLEAVE_LR):
            # For 8 sweeps: 0, 2, 1, 4, 3, 6, 5, 7
            # For 9 sweeps: 0, 2, 1, 4, 3, 6, 5, 8, 7
            j = np.arange(n)
            i[1:-1:2] = j[2::2]
            i[2::2] = j[1:-1:2]
            if self in (S.INTERLEAVE_R, S.INTERLEAVE_LR):
                return i[::-1]
            return i
        elif self in (S.ALTERNATE, S.ALTERNATE_L):
            # For 8 sweeps: 0, 7, 1, 6, 2, 5, 3, 4
            # For 9 sweeps: 0, 8, 1, 7, 2, 6, 3, 5, 4
            j = np.arange(n)
            m = (n + 1) // 2
            i[1::2] = j[m:][::-1]
            i[2::2] = j[1:m]
            return i
        elif self is S.TOGGLE_INCREMENT:
            # For 8 sweeps: 0, 1, -1, 2, -2, 3, -3, 4
            # For 9 sweeps: 0, 1, -1, 2, -2, 3, -3, 4, -4
            i[1::2] = np.arange(n // 2) + 1
            i[2::2] = -i[1:-1:2]
            return i
        elif self is S.TOGGLE_POTENTIAL:
            warnings.warn(f'Untested increment mode "{self}".')
            # I think this should work as below, but the manual example looks
            # like it has a sign error.
            # For 4 sweeps: 0, 1, 0, 1
            # For 5 sweeps: 0, 1, 0, 1, 0
            i[1::2] = 1
            i[2::2] = 0
            return i
        else:
            raise NotImplementedError('Unhandled increment type {self}')

    def values(self, n, base, delta, factor):
        """
        Returns ``n`` values or durations taken on by segments in this
        increment mode.

        Arguments:

        ``n``
            The number of sweeps that will be run.
        ``base``
            The base "Voltage" or "Duration" value.
        ``delta``
            The "Increment" value used to update "Voltage" or "Duration"
        ``factor``
            The "Factor" value used to update "Voltage" or "Duration"

        """
        # The NEXT manual says factor must in in [0.01, 10], but in the v2x
        # manuals an example with f=-1 is given (although this example looks
        # to be incorrect for the delta!=0 cases).
        assert factor != 0, 'Unexpected factor = 0'

        # Avoid numpy error on integer factor**-1
        factor = float(factor)

        # Toggle modes only use the increment. Assuming factor must always be 1
        if (self.value > 9) and factor != 1:
            raise NotImplementedError(
                f'Unexpected factor != 1 in increment mode {self}')

        # Get indices
        i = self.indices(n)

        # Non-logarithmic
        if factor == 1 or not self.is_logarithmic():
            return base * factor**i + delta * i

        # Logarithmic, with odd decision about i=0
        v = base + delta * factor**(i - 1)
        v[i == 0] = base
        return v


#
# From AmplTreeFile_v9.txt
# (* RootRecord        = RECORD *)
# RoVersion            =   0; (* INT32 *)
# RoMark               =   4; (* INT32 *)
# RoVersionName        =   8; (* String32Type *)
# RoAmplifierName      =  40; (* String32Type *)
# RoAmplifier          =  72; (* CHAR *)
# RoADBoard            =  73; (* CHAR *)
# RoCreator            =  74; (* CHAR *)
#    RoFiller1         =  75; (* BYTE *)
# RoCRC                =  76; (* CARD32 *)
# RootRecSize          =  80;      (* = 10 * 8 *)
#
class AmplifierFile(TreeNode):
    """
    Represents the "amplifier file" section of a PatchMaster bundle (.amp).
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._version = None
        self._name = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        start = handle.tell()
        handle.seek(start + 8)
        self._version = reader.str(32)
        self._name = reader.str(32)

    def name(self):
        """ Returns an amplifier name. """
        return self._name

    def version(self):
        """ Returns a string representation of this file's format version. """
        return self._version


#
# From AmplTreeFile_v9.txt
# (* SeriesRecord      = RECORD *)
# SeMark               =   0; (* INT32 *)
# SeSeriesCount        =   4; (* INT32 *)
#    SeFiller1         =   8; (* INT32 *)
# SeCRC                =  12; (* CARD32 *)
# SeriesRecSize        =  16;      (* = 2 * 8 *)
#
class AmplifierSeries(TreeNode):
    """
    Represents a Series record in an amplifier file.
    """
    def __init__(self, parent):
        super().__init__(parent)


#
# From AmplTreeFile_v9.txt
# (* AmplStateRecord   = RECORD *)
# AmMark               =   0; (* INT32 *)
# AmStateCount         =   4; (* INT32 *)
# AmStateVersion       =   8; (* CHAR *)
#    AmFiller1         =   9; (* BYTE *)
#    AmFiller2         =  10; (* BYTE *)
#    AmFiller3         =  11; (* BYTE *)
#    AmFiller4         =  12; (* INT32 *)
# AmLockInParams       =  16; (* LockInParamsSize = 96 *)
# AmAmplifierState     = 112; (* AmplifierStateSize = 400 *)
# AmIntSol             = 512; (* INT32 *)
# AmExtSol             = 516; (* INT32 *)
#    AmFiller5         = 520; (* spares: 36 bytes *)
# AmCRC                = 556; (* CARD32 *)
# StateRecSize         = 560;      (* = 70 * 8 *)
#
class AmplifierStateRecord(TreeNode):
    """
    Represents an AmplifierState record in an amplifier file.

    Each AmplifierStateRecord contains an :class:`AmplifierState`.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self._amplifier_state = None

    def _read_properties(self, handle, reader):
        # See TreeNode._read_properties
        start = handle.tell()
        handle.seek(start + 112)
        self._amplifier_state = AmplifierState(handle, reader)

    def amplifier_state(self):
        """ Returns this record's :class:`AmplifierState`. """
        return self._amplifier_state


# Encoding for text parts of files
_ENC = 'latin-1'

# Time offset since 1990, utc
_tz = datetime.timezone.utc
_ts_1990 = datetime.datetime(1990, 1, 1, tzinfo=_tz).timestamp()

_data_types = (np.int16, np.int32, np.float32, np.float64)
_data_sizes = (2, 4, 4, 8)

