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

import base64
import binascii
import hashlib
import logging
import re
from collections import OrderedDict, namedtuple
from io import open

_logger = logging.getLogger(__name__)

# Pattern used to read a line.
PATTERN_LINE = re.compile(
    r'^(?:(.+) )?(ssh-dss|ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521)\s+([^ \r\n\t]+)\s?(.*)$'
)
# Patterns for options parsing.
PATTERN_OPTION1 = re.compile(r'^[ \t]*,[ \t]*')
PATTERN_OPTION_NAME = re.compile(r'^[-a-zA-Z0-9_]+')
# Patterns to split string
PATTERN_SPACES = re.compile(r'\s+')


class AuthorizedKey(namedtuple('AuthorizedKey', 'options keytype key comment')):
    """
    The `key`field contains the ssh key. e.g.: ssh-rsa ...
    The `options` contains a dict() of options.

    See http://man.he.net/man5/authorized_keys
    """

    def __new__(cls, *args, **kwargs):
        """
        This constructor support two usages. Either a string to be parsed  or options, keytype, key, comment.
        """
        # Initialise values as None
        options, keytype, key, comment = None, None, None, None

        # Parse the line if provided
        if len(args) == 1:
            options, keytype, key, comment = _parse_line(args[0])

        # Override the line with keyword arguments,
        options = kwargs.get('options', options)
        keytype = kwargs.get('keytype', keytype)
        key = kwargs.get('key', key)
        comment = kwargs.get('comment', comment)

        # Parse the options as dict
        if isinstance(options, str):
            options = parse_options(options)

        return tuple.__new__(cls, (options, keytype, key, comment))

    @property
    def fingerprint(self):
        """
        Generate a fingerprint from ssh key.
        """
        key = base64.b64decode(self.key.strip())
        fp_plain = hashlib.md5(key).hexdigest()
        return ':'.join(a + b for a, b in zip(fp_plain[::2], fp_plain[1::2]))

    def getvalue(self):
        buf = ''
        if self.options:
            for key, value in list(self.options.items()):
                if len(buf) > 0:
                    buf += ','
                buf += key
                if isinstance(value, str):
                    buf += '="'
                    buf += _escape_option_value(value)
                    buf += '"'
            buf += ' '
        buf += self.keytype
        buf += ' '
        buf += self.key
        if self.comment:
            buf += ' '
            buf += self.comment
        return buf

    def __bool__(self):
        return any(self)

    __nonzero__ = __bool__


def add(fn, key):
    """
    Add a key to an `authorized_keys` file.
    """
    # Support file obj or filename
    if hasattr(fn, 'read'):
        fh = fn
        fh.seek(0, 2)
        close_fh = False
    else:
        fh = open(fn, mode='a+', encoding='utf-8')
        close_fh = True
    try:
        # Add key to file.
        fh.write(key.getvalue())
        fh.write('\n')
    finally:
        if close_fh:
            fh.close()


def check_publickey(data):
    """
    Validate the given key. Check if the `data` is a valid SSH key.
    """
    assert isinstance(data, str)

    # Remove any extra space.
    data = data.strip()
    data = PATTERN_SPACES.sub(' ', data)
    # Try to parse the data
    m = PATTERN_LINE.match(data)
    if m:
        key = AuthorizedKey(options=False, keytype=m.group(2), key=m.group(3), comment=m.group(4))
        try:
            key.fingerprint
            return key
        except binascii.Error:
            # If finger print cannot be generated, it's not a valid base64
            pass
    raise ValueError('invalid public key')


def _parse_line(line):
    """
    Return None if the line is not a valid ssh key.
    Otherwise return the Key object.
    """
    # Skip comments
    if len(line.strip()) == 0 or line.strip().startswith('#'):
        return None, None, None, None
    # Try to parse the line using regex.
    m = PATTERN_LINE.match(line)
    # Print warning if a line is invalid.
    if not m:
        _logger.warning("invalid authorized_key line: %s", line)
        return None, None, None, None
    return (m.group(1), m.group(2), m.group(3), m.group(4))


def _escape_option_value(value):
    """
    Escape a value used within a double-quoted option.

    Follow sshd(8) behavior: within a double-quoted option value, `\"`
    represent a double quote and any other backslash is kept as is. So only
    double quotes need to be escaped.
    """
    return value.replace('"', '\\"')


def parse_options(value):
    """
    Parse the options part of an authorized_keys line. Return a dict().

    The implementation follows sshd(8) behavior: options are comma-separated;
    an option is either a flag or a `key="value"` pair. Within a quoted value,
    `\"` represent a double quote and any other backslash is kept verbatim.
    The value ends at the first unescaped double quote.
    """
    if not value:
        return None
    i = 0
    options = OrderedDict()
    while i < len(value):
        # Check if the string match a comma.
        m = PATTERN_OPTION1.match(value[i:])
        if m:
            i += len(m.group(0))
            continue

        # Match the option name.
        m = PATTERN_OPTION_NAME.match(value[i:])
        if not m:
            _logger.warning("invalid options: %s", value[i:])
            break
        name = m.group(0)
        i += len(name)

        # Flag option without value.
        if i >= len(value) or value[i] != '=':
            options[name] = False
            continue
        i += 1

        # A value option must be double quoted. Parse it like sshd(8) does.
        if i >= len(value) or value[i] != '"':
            _logger.warning("invalid options: %s", value[i - 1 :])
            break
        i += 1
        chars = []
        while i < len(value) and value[i] != '"':
            if value[i] == '\\' and i + 1 < len(value) and value[i + 1] == '"':
                # `\"` represent a double quote.
                i += 1
            chars.append(value[i])
            i += 1
        if i >= len(value):
            _logger.warning("invalid options (missing end quote): %s", value)
            break
        i += 1  # Skip the closing quote.
        options[name] = ''.join(chars)

    return options
