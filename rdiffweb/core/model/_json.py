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

import binascii
import json
import logging
import os

import cherrypy
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

logger = logging.getLogger(__name__)


class EncryptionKeyNotConfigured(RuntimeError):
    def __init__(self):
        super().__init__('Encryption key is not configured.')


def _get_global_encryption_key() -> bytes:
    cfg = cherrypy.tree.apps[''].cfg
    if not cfg.encryption_key:
        raise EncryptionKeyNotConfigured()

    key = bytes.fromhex(cfg.encryption_key)
    if len(key) not in (16, 24, 32):
        raise ValueError(f"encryption_key must decode to 16, 24, or 32 bytes: {len(key)}")
    return key


class JSONString(TypeDecorator):
    """Stores JSON data as a string in the database."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """Convert Python object -> JSON string (when saving to DB)."""
        if value is None:
            return None
        # If already a string, keep-it as-is it's probably a LIKe pattern.
        if isinstance(value, str):
            return value
        return json.dumps(value, default=str)

    def process_result_value(self, value, dialect):
        """Convert JSON string -> Python object (when loading from DB)."""
        if value is None:
            return None
        try:
            return json.loads(value)
        except (TypeError, json.JSONDecodeError) as e:
            logger.warning("failed to deserialize JSON string: %s. Error: %s", value, e)
            return None


class EncryptedJSON(TypeDecorator):
    """
    Stored format: {"iv": "<hex>", "data": "<hex>"}
    where `data` includes the GCM auth tag appended to the ciphertext.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None

        aesgcm = AESGCM(_get_global_encryption_key())
        nonce = os.urandom(12)  # 96-bit nonce is the GCM standard
        plaintext = json.dumps(value).encode("utf-8")
        ciphertext = aesgcm.encrypt(nonce, plaintext, None)

        return json.dumps({"iv": nonce.hex(), "data": ciphertext.hex()})

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        try:
            aesgcm = AESGCM(_get_global_encryption_key())
            data = json.loads(value)
            nonce = bytes.fromhex(data["iv"])
            ciphertext = bytes.fromhex(data["data"])
            plaintext = aesgcm.decrypt(nonce, ciphertext, None)
            return json.loads(plaintext.decode("utf-8"))
        except EncryptionKeyNotConfigured as e:
            logger.warning(str(e))
            return None
        except (TypeError, ValueError, InvalidTag, KeyError, json.JSONDecodeError, binascii.Error):
            logger.warning("failed to deserialize encrypted JSON data")
            return None
