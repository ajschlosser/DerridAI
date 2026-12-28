# This file is part of DerridAI, a cELF-compliant research workspace
# Copyright © 2026  Aaron John Schlosser, PhD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Settings environment parsing stays non-fatal and bounded.

Why: config.py parses every integer setting through `_int_env` (malformed
value degrades to the default, non-positive values floor at 1) except
OLLAMA_EMBED_BATCH_SIZE, which used a raw `int()`; a typo in that one
environment variable raised ValueError while the Settings class was being
defined, so the whole API failed at import time over one bad number.
How: reload app.config under malformed and non-positive values and assert
the bounded/default readings; the environment is restored afterwards so
the module is left consistent for other tests.
"""

from __future__ import annotations

import importlib
import os


def test_ollama_embed_batch_size_env_is_bounded_not_import_fatal():
    from app import config

    original = os.environ.get("OLLAMA_EMBED_BATCH_SIZE")
    try:
        os.environ["OLLAMA_EMBED_BATCH_SIZE"] = "not-a-number"
        assert importlib.reload(config).settings.ollama_embed_batch_size == 256

        os.environ["OLLAMA_EMBED_BATCH_SIZE"] = "-5"
        assert importlib.reload(config).settings.ollama_embed_batch_size == 1
    finally:
        if original is None:
            os.environ.pop("OLLAMA_EMBED_BATCH_SIZE", None)
        else:
            os.environ["OLLAMA_EMBED_BATCH_SIZE"] = original
        importlib.reload(config)
