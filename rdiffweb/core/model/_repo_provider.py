# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2026 Patrik Dufresne <patrik@ikus-soft.com>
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


import cherrypy
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from sqlalchemy import Column, ForeignKey, Integer, String, event
from sqlalchemy.orm import relationship, validates

from rdiffweb.core.model.provider._imap import IMAPProvider

from ._json import EncryptedJSON, JSONString
from ._message import AUDIT_IGNORE
from ._update import column_add, column_exists
from .provider._gdrive import GoogleDriveProvider
from .provider._gmail import GmailProvider
from .provider._onedrive import OneDriveProvider
from .provider._outlook import OutlookProvider

Base = cherrypy.db.base

CREDENTIALS_ACCOUNT = 'account'


def missing_dependencies_message(missing):
    """
    Message displayed when a provider cannot be used because dependencies are missing.
    """
    return _('Some dependencies are missing for this integration: %s') % ', '.join(missing)


class RepoProvider(Base):
    PROVIDERS = {
        'gdrive': GoogleDriveProvider,
        'imap': IMAPProvider,
        'gmail': GmailProvider,
        'outlook': OutlookProvider,
        'onedrive': OneDriveProvider,
    }
    DEFAULT_SCHEDULE = 24
    SCHEDULES = (1, 6, 12, 24)

    __tablename__ = 'repo_providers'

    repoid = Column('RepoID', Integer, ForeignKey("repos.RepoID", ondelete="CASCADE"), nullable=False, primary_key=True)
    repo = relationship('RepoObject', back_populates='provider', lazy=True)
    provider = Column('Provider', String, nullable=False)
    config = Column('Config', JSONString, nullable=True)
    credentials = Column('Credentials', EncryptedJSON, nullable=True, info={AUDIT_IGNORE: True})
    schedule = Column(
        'Schedule', Integer, nullable=False, default=DEFAULT_SCHEDULE, server_default=str(DEFAULT_SCHEDULE)
    )

    @validates('schedule')
    def validate_schedule(self, key, value):
        value = int(value)
        if value not in self.SCHEDULES:
            raise ValueError('invalid backup schedule: %s' % value)
        return value

    @validates('provider')
    def validate_provider(self, key, value):
        if value not in self.PROVIDERS:
            raise ValueError('invalid provider: %s' % value)
        return value

    @classmethod
    def list_providers(cls):
        """
        Return all providers with their availability on this system.
        """
        providers = []
        for name, provider_cls in cls.PROVIDERS.items():
            missing = provider_cls.missing_dependencies()
            providers.append(
                {
                    'name': name,
                    'display_name': provider_cls.display_name,
                    'description': provider_cls.__doc__ or provider_cls.display_name,
                    'icon': provider_cls.icon or 'bi-cloud-arrow-down',
                    'available': not missing,
                    'missing': missing,
                }
            )
        return providers

    def get_provider_class(self):
        return self.PROVIDERS.get(self.provider)

    def get_provider(self):
        provider_class = self.get_provider_class()
        if not provider_class:
            return None
        return provider_class()

    @property
    def is_credentials_configured(self):
        """
        True if the provider is configured
        """
        provider_cls = self.get_provider_class()
        return bool(provider_cls and provider_cls.is_credentials_configured(self))

    @property
    def missing_dependencies(self):
        """
        Return the dependencies missing on this system for this provider.
        """
        provider_cls = self.get_provider_class()
        return provider_cls.missing_dependencies() if provider_cls else []

    @property
    def missing_dependencies_message(self):
        """
        Return the message to display when dependencies are missing, None otherwise.
        """
        missing = self.missing_dependencies
        return missing_dependencies_message(missing) if missing else None

    @property
    def credentials_account(self):
        """
        Return friendly name for this connection.
        """
        return self.credentials and self.credentials.get(CREDENTIALS_ACCOUNT)

    @property
    def provider_display_name(self):
        """
        Return friendly provider name.
        """
        provider_cls = self.get_provider_class()
        if not provider_cls:
            return None
        return getattr(provider_cls, 'display_name', None)

    @property
    def provider_icon(self):
        """
        Return provider icon.
        """
        provider_cls = self.get_provider_class()
        if not provider_cls:
            return None
        return getattr(provider_cls, 'icon', None)


@event.listens_for(Base.metadata, 'after_create')
def update_repo_provider_schema(target, conn, **kw):
    if not column_exists(conn, RepoProvider.schedule):
        column_add(conn, RepoProvider.schedule)
