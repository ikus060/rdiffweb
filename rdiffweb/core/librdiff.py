# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2012-2025 rdiffweb contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
import bisect
import encodings
import fcntl
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from subprocess import CalledProcessError

import cherrypy
import psutil
from cached_property import cached_property
from cherrypy_foundation.tools.i18n import gettext_lazy as _

import rdiffweb.core.dircache  # noqa
from rdiffweb.core.jail import LANG, child_env
from rdiffweb.core.restore import pipe_restore

# Cached os.listdir
listdir = cherrypy.dircache.listdir

# Define the logger
logger = logging.getLogger(__name__)

# Constant for the rdiff-backup-data folder name.
RDIFF_BACKUP_DATA = b"rdiff-backup-data"

# Increment folder name.
INCREMENTS = b"increments"


def _is_child_of(child, parent):
    """
    Return True if the child is relative to parent path or False.
    Resolve symlinks before checking the path boundary.
    """
    child = os.path.realpath(child)
    parent = os.path.realpath(parent)
    try:
        relative_path = os.path.relpath(child, parent)
    except ValueError:
        # Paths on different drives cannot share a parent.
        return False
    parent_path = os.pardir.encode()
    return relative_path != parent_path and not relative_path.startswith(parent_path + os.sep.encode())


def rdiff_backup_version():
    """
    Get rdiff-backup version
    """
    try:
        output = subprocess.check_output([find_rdiff_backup(), '--version'], env=child_env(LANG=LANG))
        m = re.search(b'([0-9]+).([0-9]+).([0-9]+)', output)
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except Exception:
        return (0, 0, 0)


def find_rdiff_backup():
    """
    Lookup for `rdiff-backup` executable. Raise an exception if not found.
    """
    # Add current executable dirname to search path
    path = os.environ.get('PATH', os.defpath)
    path = os.path.dirname(sys.executable) + os.pathsep + path
    cmd = shutil.which('rdiff-backup', path=path)
    if not cmd:
        raise FileNotFoundError("can't find `rdiff-backup` executable in PATH: %s" % os.environ['PATH'])
    return cmd


def find_rdiff_backup_delete():
    """
    Lookup for `rdiff-backup-delete` executable. Raise an exception if not found.
    """
    # Add current executable dirname to search path
    path = os.environ.get('PATH', os.defpath)
    path = os.path.dirname(sys.executable) + os.pathsep + path
    cmd = shutil.which('rdiff-backup-delete', path=path)
    if not cmd:
        raise FileNotFoundError(
            "can't find `rdiff-backup-delete` executable in PATH: %s, make sure you have rdiff-backup >= 2.0.1 installed"
            % os.environ['PATH']
        )
    return os.fsencode(cmd)


def _unquote(name):
    """Remove quote from the given name."""

    # This function just gives back the original text if it can decode it
    def unquoted_char(match):
        """For each ;000 return the corresponding byte."""
        if len(match.group()) != 4:
            return match.group
        try:
            return bytes([int(match.group()[1:])])
        except ValueError:
            return match.group

    # Remove quote using regex
    return re.sub(pattern=b";[0-9]{3}", repl=unquoted_char, string=name, flags=re.S)


class AccessDeniedError(Exception):
    pass


class DoesNotExistError(Exception):
    pass


class RdiffTime(datetime):
    """
    Faster implementation of datetime optimized for parsing date from string.
    """

    def __new__(cls, *args, **kwargs):
        """
        Construct a new RdiffTime instance. Accepts multiple input types:
        - No args: defaults to current time (UTC)
        - int: Unix epoch timestamp
        - str: ISO 8601 formatted string e.g. "2024-01-15T10:30:00Z"
        - datetime: wraps an existing datetime object
        - Multiple args: passed directly to the datetime constructor
        Always returns a timezone-aware instance (defaults to UTC).
        """
        dt = None
        epoch = None

        if len(args) == 1 and isinstance(args[0], str):
            # Parse from ISO 8601 string e.g. "2024-01-15T10:30:00Z"
            return cls._from_str(args[0])

        elif len(args) == 0:
            # No argument: default to current time as epoch
            epoch = int(time.time())

        elif len(args) == 1 and isinstance(args[0], int):
            # Single integer argument treated as Unix epoch timestamp
            epoch = args[0]

        elif len(args) == 1 and isinstance(args[0], datetime):
            # Wrap an existing datetime object
            dt = args[0]

        if epoch is not None:
            # Convert epoch to UTC datetime
            dt = datetime.fromtimestamp(epoch, tz=timezone.utc)

        if dt is not None:
            # Build RdiffTime from resolved datetime, always forcing UTC
            return super().__new__(
                cls,
                dt.year,
                dt.month,
                dt.day,
                dt.hour,
                dt.minute,
                dt.second,
                tzinfo=timezone.utc,
            )

        # Fallback: pass all arguments as-is to datetime constructor
        # e.g. RdiffTime(2024, 1, 15, 10, 30, 0, tzinfo=...)
        return super().__new__(
            cls,
            *args,
            **kwargs,
        )

    @classmethod
    def _from_str(cls, value):
        if len(value) < 19:
            raise ValueError('date too short: ' + value)
        if value[10] != 'T':
            raise ValueError('missing date time separator (T): ' + value)
        if value[19] not in ['-', '+', 'Z']:
            raise ValueError('missing timezone info (-, + or Z): ' + value)
        if value[4] != '-' or value[7] != '-':
            raise ValueError('missing date separator (-): ' + value)
        if not (value[13] in [':', '-'] and value[16] in [':', '-']):
            raise ValueError('missing date separator (-): ' + value)
        try:
            year = int(value[0:4])
            if not (1900 < year < 2200):
                raise ValueError('unexpected year value between 1900 and 2200: ' + str(year))
            month = int(value[5:7])
            if not (1 <= month <= 12):
                raise ValueError('unexpected month value between 1 and 12: ' + str(month))
            day = int(value[8:10])
            if not (1 <= day <= 31):
                raise ValueError('unexpected day value between 1 and 31: ' + str(day))
            hour = int(value[11:13])
            if not (0 <= hour <= 23):
                raise ValueError('unexpected hour value between 1 and 23: ' + str(hour))
            minute = int(value[14:16])
            if not (0 <= minute <= 60):
                raise ValueError('unexpected minute value between 1 and 60: ' + str(minute))
            second = int(value[17:19])
            if not (0 <= second <= 61):  # leap seconds
                raise ValueError('unexpected second value between 1 and 61: ' + str(second))
            tzd = value[19:]
            if tzd == "Z":
                offset = 0
            else:
                assert len(tzd) == 6  # only accept forms like +08:00 or +08-00 for now
                assert (tzd[0] == "-" or tzd[0] == "+") and tzd[3] in [":", '-']
                if tzd[0] == "+":
                    plus_minus = 1
                else:
                    plus_minus = -1
                offset = plus_minus * 60 * (60 * int(tzd[1:3]) + int(tzd[4:]))
            return super().__new__(
                cls,
                year,
                month,
                day,
                hour,
                minute,
                second,
                tzinfo=timezone(offset=timedelta(seconds=offset)),
            )
        except (TypeError, ValueError, AssertionError):
            raise ValueError(value)

    @property
    def epoch(self):
        if self.tzinfo is None:
            return int(self.replace(tzinfo=timezone.utc).timestamp())
        else:
            return int(self.timestamp())

    def __int__(self):
        """Return this date as seconds since epoch."""
        return self.epoch

    def __str__(self):
        """return utf-8 string"""
        tz_str = self.strftime("%z")  # '+0000' for UTC
        if tz_str == "+0000":
            tz_formatted = "Z"
        else:
            tz_formatted = f"{tz_str[:3]}:{tz_str[3:]}"  # '+04:00'
        return self.strftime("%Y-%m-%dT%H:%M:%S") + tz_formatted

    def __repr__(self):
        """return second since epoch"""
        return "RdiffTime('" + str(self) + "')"

    def __url_for__(self):
        return self.epoch


class RdiffDirEntry(object):
    """
    Includes name, isdir, file_size, exists, and dict (change_dates) of sorted
    local dates when backed up.
    """

    def __init__(self, repo, path, exists, increments):
        assert isinstance(repo, RdiffRepo)
        assert isinstance(path, bytes)
        # Keep reference to the path and repo object.
        self._repo = repo
        self.path = path
        # Absolute path to the directory
        if self.isroot:
            self.full_path = self._repo.full_path
        else:
            self.full_path = os.path.join(self._repo.full_path, self.path)
        # May need to compute our own state if not provided.
        self.exists = exists
        # Store the increments sorted by date.
        # See self.last_change_date()
        self._increments = sorted(increments, key=lambda x: x.date)

    @property
    def display_name(self):
        """Return the most human readable filename. Without quote."""
        return self._repo.get_display_name(self.path)

    @property
    def isroot(self):
        """
        Check if the directory entry represent the root of the repository.
        Return True when path is empty.
        """
        return self.path == b''

    @cached_property
    def isdir(self):
        """Lazy check if entry is a directory"""
        if self.exists:
            # If the entry exists, check if it's a directory
            return os.path.isdir(self.full_path)
        # Check if increments is a directory
        for increment in self._increments:
            if increment.is_missing:
                # Ignore missing increment...
                continue
            return increment.isdir
        return False

    @cached_property
    def file_size(self):
        """
        Return the current file size in bytes.
        Return negative value (-1) for folder and deleted files.
        """
        if self.isdir or not self.exists:
            return -1
        else:
            try:
                return os.lstat(self.full_path).st_size
            except Exception:
                logger.warning("cannot lstat on file [%s]", self.full_path, exc_info=1)
                return 0

    def get_file_size(self, date=None):
        # A viable place to get the filesize of a deleted entry
        # it to get it from file_statistics
        try:
            stats = self._repo.file_statistics[date]
            # File stats uses unquoted name.
            unquote_path = self._repo.unquote_path(self.path)
            return stats.get_source_size(unquote_path)
        except Exception:
            logger.warning("cannot find file statistic [%s]", self.last_change_date, exc_info=1)
        return -1

    @cached_property
    def change_dates(self):
        """
        Return a list of dates when this item has changes. Represent the
        previous revision. From old to new.
        """
        # Exception for root path, use backups dates.
        if self.isroot:
            return self._repo.backup_dates

        # Compute the dates
        change_dates = set()
        for increment in self._increments:
            # Get date of the increment as reference
            change_date = increment.date
            # If the increment is a "missing" increment, need to get the date
            # before the folder was removed.
            if increment.is_missing:
                continue

            if change_date:
                change_dates.add(change_date)

        # If the directory exists, add the last known backup date.
        if self.exists and self._repo.last_backup_date:
            change_dates.add(self._repo.last_backup_date)

        # Return the list of dates.
        return sorted(change_dates)

    @cached_property
    def last_change_date(self):
        """Return last change date or False."""
        return self.change_dates and self.change_dates[-1]


class AbstractEntry:
    SUFFIXES = None

    @classmethod
    def _extract_date(cls, filename, onerror=None):
        """
        Extract date from rdiff-backup filenames.
        """
        # Extract suffix
        suffix = None
        for s in cls.SUFFIXES:
            if filename.endswith(s):
                suffix = s
                break
        if not suffix:
            raise ValueError(filename)
        # Parse date
        filename_without_suffix = filename[: -len(suffix)]
        parts = filename_without_suffix.rsplit(b'.', 1)
        if len(parts) != 2:
            return onerror(ValueError(''))
        # For dates, unquote all the time.
        date_string = _unquote(parts[1]).decode('ascii')
        try:
            return RdiffTime(date_string)
        except Exception as e:
            if onerror is None:
                raise
            return onerror(e)


class MetadataEntry(AbstractEntry):
    PREFIX = None
    SUFFIXES = None
    on_date_error = None

    def __init__(self, repo, name):
        assert isinstance(repo, RdiffRepo)
        assert isinstance(name, bytes)
        assert name.startswith(self.PREFIX)
        assert any(name.endswith(s) for s in self.SUFFIXES), 'name %s should ends with: %s' % (name, self.SUFFIXES)
        self.repo = repo
        self.name = name
        self.path = os.path.join(self.repo._data_path, self.name)
        self.date = self._extract_date(name, onerror=self.on_date_error)

    def _open(self):
        """
        Should be used to open the increment file. This method handle
        compressed vs not-compressed file.
        """
        if self._is_compressed:
            process = subprocess.Popen(['zcat', self.path], stdout=subprocess.PIPE, env=child_env(LANG=LANG))
            return process.stdout
        return open(self.path, 'rb')

    @property
    def _is_compressed(self):
        return self.name.endswith(b".gz")


class MirrorMetadataEntry(MetadataEntry):
    PREFIX = b'mirror_metadata.'
    SUFFIXES = [
        b'.diff',
        b'.diff.gz',
        b".snapshot.gz",
        b".snapshot",
    ]


class IncrementEntry(AbstractEntry):
    """Instance of the class represent one increment at a specific date for one
    repository. The base repository is provided in the default constructor
    and the date is provided using an error_log.* file"""

    SUFFIXES = [
        b".missing",
        b".snapshot.gz",
        b".snapshot",
        b".diff",
        b".diff.gz",
        b".dir",
    ]

    def __init__(self, name):
        """Create an increment entry from its rdiff-backup filename."""
        self.name, self.date, self.suffix = IncrementEntry._split(name)

    @property
    def isdir(self):
        return self.suffix == b".dir"

    @property
    def is_missing(self):
        """Check if the curent entry is a missing increment."""
        return self.suffix == b".missing"

    @classmethod
    def _split(cls, filename):
        """Return tuple with filename, date, suffix"""
        assert isinstance(filename, bytes)
        # Extract suffix
        suffix = None
        for s in cls.SUFFIXES:
            if filename.endswith(s):
                suffix = s
                break
        if not suffix:
            raise ValueError(filename)
        # Parse date and raise error on failure
        filename_without_suffix = filename[: -len(suffix)]
        name, date_string = filename_without_suffix.rsplit(b'.', 1)
        date_string = _unquote(date_string).decode('ascii')
        date = RdiffTime(date_string)
        return (name, date, suffix)

    def __gt__(self, other):
        return self.date.__gt__(other.date)

    def __lt__(self, other):
        return self.date.__lt__(other.date)


FileStatisticLine = namedtuple('FileStatisticLine', 'path,changed,source_size,mirror_size,increment_size')


class FileStatisticsEntry(MetadataEntry):
    """
    Represent a single file_statistics.

    Snapshot Changes contains different information related to each file of
    the backup. This class provide a simple and easy way to access this
    data.
    """

    PREFIX = b'file_statistics.'
    SUFFIXES = [b'.data', b'.data.gz']

    def get_mirror_size(self, path):
        """Return the value of MirrorSize for the given file.
        path is the relative path from repo root."""
        try:
            return int(self._search(path)["mirror_size"])
        except ValueError:
            logger.warning("mirror size not found for [%r]", path, exc_info=1)
            return 0

    def get_source_size(self, path):
        """Return the value of SourceSize for the given file.
        path is the relative path from repo root."""
        try:
            return int(self._search(path)["source_size"])
        except ValueError:
            logger.warning("source size not found for [%r]", path, exc_info=1)
            return 0

    def _search(self, path):
        """
        This function search for a file entry in the file_statistics compress
        file. Since python gzip.open() seams to be 2 time slower, we directly use
        zlib library on python2.
        """
        logger.debug("read file_statistics [%r]", self.name)

        path += b' '

        with self._open() as f:
            for line in f:
                if not line.startswith(path):
                    continue
                break

        # Split the line into array
        data = line.rstrip(b'\r\n').rsplit(b' ', 4)
        # From array create an entry
        return {'changed': data[1], 'source_size': data[2], 'mirror_size': data[3], 'increment_size': data[4]}

    def readlines(self):
        """
        Read content of the file line by line and return a named tuple for each entry.
        """
        with self._open() as f:
            for line in f:
                if line.startswith(b'#'):
                    # Skip comments.
                    continue
                data = self.repo._decode(line).rstrip('\r\n').rsplit(' ', 4)
                yield FileStatisticLine(*data)


class SessionStatisticsEntry(MetadataEntry):
    """Represent a single session_statistics."""

    PREFIX = b'session_statistics.'
    SUFFIXES = [b'.data', b'.data.gz']

    ATTRS = [
        'starttime',
        'endtime',
        'elapsedtime',
        'sourcefiles',
        'sourcefilesize',
        'mirrorfiles',
        'mirrorfilesize',
        'newfiles',
        'newfilesize',
        'deletedfiles',
        'deletedfilesize',
        'changedfiles',
        'changedsourcesize',
        'changedmirrorsize',
        'incrementfiles',
        'incrementfilesize',
        'totaldestinationsizechange',
        'errors',
    ]

    def _load(self):
        """This method is used to read the session_statistics and create the
        appropriate structure to quickly get the data.

        Snapshot Changes contains different information related to each file of
        the backup. This class provide a simple and easy way to access this
        data."""
        with self._open() as f:
            for line in f.readlines():
                # Read the line into array
                line = line.rstrip(b'\r\n')
                data_line = line.split(b" ", 2)
                # Read line into tuple
                key, value = tuple(data_line)[0:2]
                if b'.' in value:
                    value = float(value)
                else:
                    value = int(value)
                setattr(self, key.lower().decode('ascii'), value)

    def __getattr__(self, name):
        """
        Intercept attribute getter to load the file.
        """
        if name in self.ATTRS:
            self._load()
        return self.__dict__[name]


class CurrentMirrorEntry(MetadataEntry):
    PID_RE = re.compile(b"^PID\\s*([0-9]+)", re.I | re.M)

    PREFIX = b'current_mirror.'
    SUFFIXES = [b'.data']

    def extract_pid(self):
        """
        Return process ID from a current mirror marker, if any
        """
        with open(self.path, 'rb') as f:
            match = self.PID_RE.search(f.read())
        if not match:
            return None
        return int(match.group(1))


class LogEntry(MetadataEntry):
    PREFIX = b'error_log.'
    SUFFIXES = [b'.data', b'.data.gz']

    @cached_property
    def is_empty(self):
        """
        Check if the increment entry is empty.
        """
        return os.path.getsize(self.path) == 0

    def read(self):
        """Read the error file and return it's content. Raise exception if the
        file can't be read."""
        # To avoid opening empty file, check the file size first.
        if self.is_empty:
            return ""
        encoding = self.repo._encoding.name
        if self._is_compressed:
            return subprocess.check_output(
                ['zcat', self.path],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding=encoding,
                errors='replace',
                env=child_env(LANG=LANG),
            )
        with open(self.path, 'r', encoding=encoding, errors='replace') as f:
            return f.read()

    def tail(self, num=2000):
        """
        Tail content of the file. This is used for logs.
        """
        # To avoid opening empty file, check the file size first.
        if self.is_empty:
            return b''
        encoding = self.repo._encoding.name
        if self._is_compressed:
            zcat = subprocess.Popen([b'zcat', self.path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            return subprocess.check_output(
                ['tail', '-n', str(num)],
                stdin=zcat.stdout,
                stderr=subprocess.STDOUT,
                encoding=encoding,
                errors='replace',
                env=child_env(LANG=LANG),
            )
        return subprocess.check_output(
            ['tail', '-n', str(num), self.path],
            stderr=subprocess.STDOUT,
            encoding=encoding,
            errors='replace',
            env=child_env(LANG=LANG),
        )


class RestoreLogEntry(LogEntry):
    PREFIX = b'restore.'
    SUFFIXES = [b'.log']

    @staticmethod
    def on_date_error(e):
        return None


class BackupLogEntry(LogEntry):
    PREFIX = b'backup.'
    SUFFIXES = [b'.log']

    @staticmethod
    def on_date_error(e):
        return None


class ProviderLogEntry(LogEntry):
    PREFIX = b'provider.'
    SUFFIXES = [b'.log']

    @staticmethod
    def on_date_error(e):
        return None


class MetadataKeys:
    """
    Provide a view on metadata dict keys. See MetadataDict#keys()
    """

    def __init__(self, pairs):
        self._pairs = pairs

    def __iter__(self):
        return (pair[0] for pair in self._pairs)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [pair[0] for pair in self._pairs[i]]
        else:
            return self._pairs[i][0]

    def __len__(self):
        return len(self._pairs)


class MetadataDict(object):
    """
    This is used to access repository metadata quickly in a pythonic way. It
    make an abstraction to access a range of increment entries using index and
    date while also supporting slice to get a range of entries.
    """

    def __init__(self, repo, cls):
        assert isinstance(repo, RdiffRepo)
        assert hasattr(cls, '__call__')
        self._repo = repo
        assert cls.PREFIX
        self._prefix = cls.PREFIX
        self._cls = cls

    @cached_property
    def _pairs(self):
        """
        List of (date, filename) tuples, sorted by *date* (not by name),
        computed once and cached. This avoids the assumption that
        filename lexicographic order == chronological order, which
        breaks across timezone-offset changes.
        """
        pairs = []
        for e in self._repo._entries:
            if not e.startswith(self._prefix):
                continue
            date = self._cls._extract_date(e, onerror=lambda ex: None)
            if date is None:
                # Skip entries whose date cannot be parsed
                continue
            pairs.append((date, e))
        pairs.sort(key=lambda t: t[0])
        return pairs

    def __getitem__(self, key):
        if isinstance(key, (RdiffTime, datetime)):
            idx = bisect.bisect_left(self.keys(), key)
            if idx < len(self._pairs):
                item = self._cls(self._repo, self._pairs[idx][1])
                if item.date == key:
                    return item
            raise KeyError(key)
        elif isinstance(key, slice):
            if isinstance(key.start, (RdiffTime, datetime)):
                idx = bisect.bisect_left(self.keys(), key.start)
                key = slice(idx, key.stop, key.step)
            if isinstance(key.stop, (RdiffTime, datetime)):
                idx = bisect.bisect_right(self.keys(), key.stop)
                key = slice(key.start, idx, key.step)
            return [self._cls(self._repo, pair[1]) for pair in self._pairs[key]]
        elif isinstance(key, int):
            try:
                return self._cls(self._repo, self._pairs[key][1])
            except IndexError:
                raise KeyError(key)
        else:
            raise KeyError(key)

    def __iter__(self):
        for _key, e in self._pairs:
            yield self._cls(self._repo, e)

    def __len__(self):
        return len(self._pairs)

    def keys(self):
        return MetadataKeys(self._pairs)


class RdiffRepo(object):
    """Represent one rdiff-backup repository."""

    def __init__(self, full_path, encoding):
        assert encoding, 'encoding is required'
        self._encoding = encodings.search_function(encoding)
        assert self._encoding, 'encoding must be a valid charset'

        # Validate and sanitize the full_path
        assert full_path, 'full path is required'
        self.full_path = os.fsencode(full_path) if isinstance(full_path, str) else full_path
        assert os.path.isabs(self.full_path), 'full_path must be absolute path'
        self.full_path = os.path.normpath(self.full_path)

        # The location of rdiff-backup-data directory.
        self._data_path = os.path.join(self.full_path, RDIFF_BACKUP_DATA)
        assert isinstance(self._data_path, bytes)
        self._increment_path = os.path.join(self._data_path, INCREMENTS)
        self.current_mirror = MetadataDict(self, CurrentMirrorEntry)
        self.error_log = MetadataDict(self, LogEntry)
        self.mirror_metadata = MetadataDict(self, MirrorMetadataEntry)
        self.file_statistics = MetadataDict(self, FileStatisticsEntry)
        self.session_statistics = MetadataDict(self, SessionStatisticsEntry)

    @property
    def backup_dates(self):
        """Return a list of dates when backup was executed. This list is
        sorted from old to new (ascending order). To identify dates,
        'mirror_metadata' file located in rdiff-backup-data are used."""
        return self.mirror_metadata.keys()

    @property
    def backup_log(self):
        """
        Return the location of the backup log.
        """
        return BackupLogEntry(self, b'backup.log')

    @property
    def provider_log(self):
        """
        Return the location of the provider log.
        """
        return ProviderLogEntry(self, b'provider.log')

    def delete_path(self, path):
        """
        Delete this entry from the repository history using rdiff-backup-delete.
        """
        path_obj = self.fstat(path)
        if path_obj.isroot:
            raise ValueError('path is root, call delete_repo instead')

        rdiff_backup_delete = find_rdiff_backup_delete()
        cmdline = [rdiff_backup_delete, path_obj.full_path]
        logger.info('executing: %r' % cmdline)
        process = subprocess.Popen(cmdline, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_env(LANG=LANG))
        for line in process.stdout:
            line = line.rstrip(b'\n').decode('utf-8', errors='replace')
            logger.info('rdiff-backup-delete: %s' % line)
        retcode = process.wait()
        if retcode:
            raise CalledProcessError(retcode, cmdline)

    def delete_repo(self):
        """Delete the repository permanently."""

        # Try to change the permissions of the file or directory to delete
        # them.
        def handle_error(func, path, exc_info):
            if exc_info[0] == PermissionError:
                # Parent directory must allow rwx
                if not os.access(os.path.dirname(path), os.W_OK | os.R_OK | os.X_OK):
                    os.chmod(os.path.dirname(path), 0o0700)
                if not os.access(path, os.W_OK | os.R_OK):
                    os.chmod(path, 0o0600)
                if os.path.isdir(path):
                    return shutil.rmtree(path, onerror=handle_error)
                else:
                    return os.unlink(path)
            raise

        try:
            shutil.rmtree(self.full_path, onerror=handle_error)
        except Exception:
            logger.warning('fail to delete repo', exc_info=1)

    @property
    def display_name(self):
        """Return the most human representation of the repository name."""
        return self.get_display_name(b'')

    def _decode(self, value, errors='replace'):
        """Used to decode a repository path into unicode."""
        assert isinstance(value, bytes)
        return self._encoding.decode(value, errors)[0]

    @cached_property
    def quoting_enabled(self):
        """Whether rdiff-backup filename quoting is enabled for this repository."""
        try:
            with open(os.path.join(self._data_path, b'chars_to_quote'), 'rb') as f:
                return bool(f.read())
        except FileNotFoundError:
            # Older/invalid repositories without this file are unquoted.
            return False

    def unquote_path(self, path):
        """
        Decode an rdiff-backup path only when chars_to_quote is not empty.
        """
        assert isinstance(path, bytes)
        if not self.quoting_enabled:
            return path
        return _unquote(path)

    @cached_property
    def _entries(self):
        """
        List content of rdiff-backup-data.
        """
        try:
            return listdir(self._data_path)
        except FileNotFoundError:
            logger.warning(f'folder not found {self._data_path}')
            self._entries_status = ('broken', _('The repository cannot be found or is badly damaged.'), _('Broken'))
        except PermissionError:
            logger.warning(f'permissions error listing {self._data_path}')
            self._entries_status = (
                'broken',
                _("Permissions denied. Contact administrator to check repository's permissions."),
                _('Broken'),
            )
        except OSError as e:
            logger.warning(f'error listing folder {self._data_path}')
            self._entries_status = ('broken', _("%s. Contact administrator if problem persist.") % e, _('Broken'))
        return []

    def clear_cache(self):
        """
        Clear the cache to refresh metadata.
        """
        cached_properties = [
            (self, '_entries'),
            (self, 'status'),
            (self.current_mirror, '_pairs'),
            (self.error_log, '_pairs'),
            (self.mirror_metadata, '_pairs'),
            (self.file_statistics, '_pairs'),
            (self.session_statistics, '_pairs'),
            (self.session_statistics, '_pairs'),
        ]
        for obj, attr in cached_properties:
            if attr in obj.__dict__:
                del obj.__dict__[attr]

    def listdir(self, path):
        """
        Return a list of RdiffDirEntry each representing a file or a folder in the given path.
        """
        # Compute increment directory location.
        full_path = os.path.realpath(os.path.join(self.full_path, path.strip(b'/')))
        relative_path = os.path.relpath(full_path, self.full_path)
        if relative_path.startswith(RDIFF_BACKUP_DATA):
            raise DoesNotExistError(path)
        increment_path = os.path.normpath(os.path.join(self._increment_path, relative_path))
        if not _is_child_of(full_path, self.full_path) or not _is_child_of(increment_path, self.full_path):
            raise AccessDeniedError('%s make reference outside the repository' % self._decode(path))

        # Get list of all increments and existing file and folder
        try:
            existing_items = os.listdir(full_path)
            if relative_path == b'.':
                existing_items.remove(RDIFF_BACKUP_DATA)
        except (NotADirectoryError, FileNotFoundError):
            existing_items = None
        except OSError:
            raise AccessDeniedError(path)
        try:
            increment_items = os.listdir(increment_path)
        except (NotADirectoryError, FileNotFoundError):
            increment_items = None
        except OSError:
            raise AccessDeniedError(path)
        # Raise error if nothing is found
        if existing_items is None and increment_items is None:
            raise DoesNotExistError(path)

        # Merge information from both location
        # Regroup all information into RdiffDirEntry
        entries = {}
        for name in existing_items or []:
            entries[name] = RdiffDirEntry(
                self,
                os.path.normpath(os.path.join(relative_path, name)),
                exists=True,
                increments=[],
            )
        for item in increment_items or []:
            try:
                increment = IncrementEntry(item)
            except ValueError:
                # Ignore any increment that cannot be parsed
                continue
            entry = entries.get(increment.name, None)
            if not entry:
                # Create a new Direntry
                entry = entries[increment.name] = RdiffDirEntry(
                    self,
                    os.path.normpath(os.path.join(relative_path, increment.name)),
                    exists=False,
                    increments=[increment] if increment else [],
                )
            else:
                # Add increment to dir entry
                bisect.insort_left(entry._increments, increment)
        return sorted(list(entries.values()), key=lambda e: e.path)

    def fstat(self, path):
        """Return a new instance of DirEntry to represent the given path."""
        # Compute increment directory location.
        assert isinstance(path, bytes)
        full_path = os.path.normpath(os.path.join(self.full_path, path.strip(b'/')))
        increment_path = os.path.normpath(os.path.dirname(os.path.join(self._increment_path, path.strip(b'/'))))
        if not _is_child_of(full_path, self.full_path) or not _is_child_of(increment_path, self.full_path):
            raise AccessDeniedError('%s make reference outside the repository' % self._decode(path))
        relative_path = os.path.relpath(full_path, self.full_path)
        if relative_path.startswith(RDIFF_BACKUP_DATA):
            raise DoesNotExistError(path)
        # Get if the path request is the root path.
        if relative_path == b'.':
            return RdiffDirEntry(self, b'', True, [])

        # Check if path exists
        try:
            os.lstat(full_path)
            exists = True
        except (OSError, ValueError):
            exists = False

        # Create dir entry
        prefix = os.path.basename(full_path)
        entry = RdiffDirEntry(self, relative_path, exists, [])

        # Get incremement data
        try:
            for item in os.listdir(increment_path):
                if not item.startswith(prefix):
                    # Ignore increment not matching our path
                    continue
                try:
                    increment = IncrementEntry(item)
                except ValueError:
                    # Ignore any increment that cannot be parsed
                    continue
                if increment.name != prefix:
                    # Ignore increment not matching our path
                    continue
                # Add increment to dir entry
                bisect.insort_left(entry._increments, increment)
        except FileNotFoundError:
            # Nothing to do when path doesn't has increments.
            # This happen for symlink.
            pass

        # Check if path exists or has increment. If not raise an exception.
        if not exists and not entry._increments:
            logger.error("path [%r] doesn't exists", path)
            raise DoesNotExistError(path)

        # Create a directory entry.
        return entry

    @property
    def last_backup_date(self):
        """Return the last known backup dates."""
        try:
            if len(self.current_mirror) > 0:
                return self.current_mirror[-1].date
            return None
        except (PermissionError, FileNotFoundError):
            return None

    def get_display_name(self, path):
        """
        Return proper display name of the given path according to repository encoding and quoted characters.
        """
        assert isinstance(path, bytes)
        path = path.strip(b'/')
        if path in [b'.', b'']:
            # The repository root itself is not a mapped filename.
            return self._decode(os.path.basename(self.full_path))
        else:
            # For path, we use the dir name
            return self._decode(self.unquote_path(os.path.basename(path)))

    def get_logical_path(self, path):
        """
        Return proper logical path (unquoted as unicode).
        """
        assert isinstance(path, bytes)
        path = path.strip(b'/')
        if path in [b'.', b'']:
            # The repository root itself is not a mapped filename.
            return self._decode(self.full_path)
        else:
            # For path, we use the dir name
            return self._decode(self.unquote_path(path))

    def remove_older(self, remove_older_than):
        """
        Remove older history from repository.
        """
        assert type(remove_older_than) is int, 'invalid remove_older_than, expect an integer: ' + remove_older_than
        logger.info(
            "execute rdiff-backup remove increments --older-than=%sD %r",
            remove_older_than,
            self.full_path.decode(sys.getfilesystemencoding(), 'replace'),
        )
        cmdline = [
            find_rdiff_backup(),
            b'--force',
            b'remove',
            b'increments',
            b'--older-than=' + str(remove_older_than).encode(encoding='latin1') + b'D',
            self.full_path,
        ]
        process = subprocess.Popen(cmdline, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_env(LANG=LANG))
        for line in process.stdout:
            line = line.rstrip(b'\n').decode('utf-8', errors='replace')
            logger.info('remove-older: %s' % line)
        retcode = process.wait()
        self.clear_cache()
        # 0 return for success
        # 2 return when nothing was removed
        if retcode not in [0, 2]:
            raise CalledProcessError(retcode, cmdline)

    def restore(self, path, restore_as_of, kind=None):
        """
        Restore the current directory entry into a fileobj containing the
        file content of the directory compressed into an archive.

        `kind` must be one of the supported archive type or none to use `zip` for folder and `raw` for file.

        Return a filename and a fileobj.
        """
        assert isinstance(path, bytes)
        assert restore_as_of, "restore_as_of must be defined"
        assert kind in ['tar', 'tar.bz2', 'tar.gz', 'tbz2', 'tgz', 'zip', 'raw', None]

        # A symlink is a filesystem reference, not a downloadable file. Reject
        # both valid and broken symlinks before checking whether it is a directory.
        path_obj = self.fstat(path)
        if os.path.islink(path_obj.full_path):
            raise ValueError('cannot restore a symbolic link')

        # Define proper kind according to path type.
        if path_obj.isdir:
            if kind == 'raw':
                raise ValueError('raw type not supported for directory')
            kind = kind or 'zip'
        else:
            kind = kind or 'raw'

        # Define proper filename according to the path
        if kind == 'raw':
            filename = path_obj.display_name
        else:
            filename = "%s.%s" % (path_obj.display_name, kind)

        # Search full path location of rdiff-backup.
        rdiff_backup = find_rdiff_backup()

        # Validate the exact path passed to rdiff-backup after applying the
        # repository's filename mapping. This must happen after unquoting,
        # because a mapped component such as ';046;046' decodes to '../'.
        restore_path = os.path.join(self.full_path, self.unquote_path(path_obj.path))
        if not _is_child_of(restore_path, self.full_path):
            raise AccessDeniedError('%s make reference outside the repository' % self._decode(path))

        # Execute the restore process and pipe the result.
        fileobj = pipe_restore(
            rdiff_backup,
            path=restore_path,
            restore_as_of=restore_as_of,
            kind=kind,
            encoding=self._encoding.name,
            env=child_env(LANG=LANG),
        )

        return filename, fileobj

    @property
    def restore_log(self):
        """
        Return the location of the restore log.
        """
        return RestoreLogEntry(self, b'restore.log')

    def _lock_state(self):
        """
        Return True if the lock file (API version 201) is held, False if it's free,
        or None if the lock file doesn't exist.
        """
        lockfile = os.path.join(self._data_path, b'lock.yml')
        try:
            with open(lockfile, 'rb') as lockfd:
                try:
                    fcntl.flock(lockfd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
                return False
        except FileNotFoundError:
            return None

    @cached_property
    def status(self):
        """
        Check if a backup is in progress for the current repo.
        """

        # Fall back to current_mirror PID detection for repositories created with older API versions.
        for current_mirror in self.current_mirror:
            try:
                pid = current_mirror.extract_pid()
            except PermissionError:
                logger.warning('permissions error trying to read current_mirror', exc_info=1)
                return (
                    'broken',
                    _("Permissions denied. Contact administrator to check repository's permissions."),
                    _("Permissions denied"),
                )
            try:
                process = psutil.Process(pid)
                if any('rdiff-backup' in command for command in process.cmdline()):
                    return (
                        'in_progress',
                        _('A backup is currently in progress to this repository.'),
                        _('In Progress'),
                    )
            except psutil.NoSuchProcess:
                logger.debug('pid [%s] does not exists', pid)

        # If entries status is defined return this status.
        if getattr(self, '_entries_status', False):
            return self._entries_status

        locked = self._lock_state()

        # If current_mirror files doesn't exists.
        count = len(self.current_mirror)
        if count == 0:
            # Without a current_mirror, a held lock means the initial backup is running.
            if locked is None or locked is True:
                return ('in_progress', _('Initial backup in progress.'), _("In Progress"))
            return ('interrupted', _('The initial backup has not completed.'), _('Interrupted'))
        elif count > 1:
            # If multiple current_mirror file exists and none of them are associated to a PID, this mean the last backup was interrupted.
            return ('interrupted', _('The last backup has been interrupted.'), _("Interrupted"))
        elif locked:
            # Otherwise, it may be another operation, like a restore or a regression.
            return ('in_progress', _('An operation is currently in progress on this repository.'), _('In Progress'))
        return ('ok', _('Healthy'), _('Healthy'))
