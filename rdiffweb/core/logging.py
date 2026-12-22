# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2026 rdiffweb contributors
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
"""
Per-task logging context for background work.
"""

import contextvars
import copy
import logging
from contextlib import contextmanager

_log_context = contextvars.ContextVar('rdiffweb_log_context', default=None)


def get_log_context():
    """
    Return the current task's log context, if any.
    """
    return _log_context.get()


@contextmanager
def log_context(*, repo=None, repoid=None, user=None, userid=None):
    """
    Temporarily set a user or repository identity for log records.

    Pass a loaded ``repo`` or ``user`` to use its natural name, or pass its ID
    while loading it to identify early logs.
    """
    provided = sum(value is not None for value in (repo, repoid, user, userid))
    if provided != 1:
        raise ValueError('provide exactly one of repo, repoid, user, or userid')
    if repo is not None:
        value = f'{repo.owner}/{repo.name}'
    elif repoid is not None:
        value = f'repoid={repoid}'
    elif user is not None:
        value = user.username
    else:
        value = f'userid={userid}'

    token = _log_context.set(value)
    try:
        yield
    finally:
        _log_context.reset(token)


class ContextFormatter(logging.Formatter):
    """
    Add the current task context to an existing formatted log line when set.
    """

    def __init__(self, formatter):
        super().__init__()
        self.formatter = formatter or logging.Formatter()

    def format(self, record):
        context = get_log_context()
        if not context:
            return self.formatter.format(record)

        # Put the context in the message so every formatter controls its placement
        # through the standard ``%(message)s`` field.
        record = copy.copy(record)
        record.msg = f'[{context}] {record.getMessage()}'
        record.args = ()
        return self.formatter.format(record)


def install_context_formatter():
    """
    Decorate configured log formatters without replacing logging configuration.
    """
    loggers = (logging.getLogger(), logging.getLogger('cherrypy.error'))
    handlers = {handler for logger in loggers for handler in logger.handlers}
    for handler in handlers:
        if not isinstance(handler.formatter, ContextFormatter):
            handler.setFormatter(ContextFormatter(handler.formatter))
