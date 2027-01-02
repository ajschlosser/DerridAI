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

"""Dedicated cross-cutting secret-leak regression for PRD-NFR-003.

PRD-NFR-003 requires that credentials, passwords, API keys, and equivalent
secrets are never exposed through shareable URL state, ordinary diagnostic
traces, or public scholarly provenance objects, and its verification record
notes that a dedicated cross-cutting test was still missing. The deep trace
behaviour is already pinned in test_r34_capacity_and_trace_safety.py; this
module adds the surfaces that test leaves open and ties the whole flow
together with a single sentinel that must never survive:

- Database / diagnostic row redaction (database_backend.redact_row and
  redact_columns), which had no direct coverage before.
- The scholarly-model boundary (DocumentManifestModel, extra="forbid") that
  keeps credential keys out of a Record and therefore out of a public
  provenance object.
- A single-sentinel cross-cutting assertion across the diagnostic surfaces.

Two surfaces are documented here rather than pinned, because their defence
lives somewhere this backend test cannot honestly assert:

- Public provenance serialisation (corpus_publication.serialize_public_record)
  strips a named workflow deny-list but does not re-check credential patterns.
  A credential-pattern scrub at that layer would risk deleting legitimate
  scholarly fields (token, tokens, tokenizer), so the defence against
  credentials in provenance objects is the model boundary above, not the
  serializer. Serializer-level defence-in-depth is an open design question.
- Shareable URL state is a frontend concern: web/src/domain/urlStateCodec.ts
  serialises an explicit allow-list of view-state keys, and credentials are
  not among them. That surface is covered by the frontend suite.
"""

import pytest
from app.corpus.corpus_models import DocumentManifestModel
from app.database_backend import _SECRET_COLUMNS, redact_columns, redact_row
from app.pipelines.trace_safety import sanitize_trace_text, sanitize_trace_value
from pydantic import ValidationError

# A value that must never survive a diagnostic surface.
_SENTINEL = "SENTINEL_cred_9f3a7b"

# Representative credential names for the flow and boundary tests; the
# exhaustive DB tests below iterate the real _SECRET_COLUMNS instead, so they
# cannot drift if the backend's secret vocabulary grows.
_SAMPLE_CREDENTIALS = ("api_key", "access_token", "password", "client_secret", "token")


def test_db_row_redaction_hides_every_secret_column() -> None:
    """Every column the backend treats as secret is redacted in a stored row,
    so a credential never survives a diagnostic row dump; ordinary columns
    pass through untouched."""
    row = {column: _SENTINEL for column in _SECRET_COLUMNS}
    row["record_id"] = "rec_1"

    redacted = redact_row(row)

    for column in _SECRET_COLUMNS:
        assert redacted[column] == "[redacted]", f"{column} was not redacted"
    assert _SENTINEL not in str(redacted)
    assert redacted["record_id"] == "rec_1"


def test_db_column_sensitivity_flags_every_secret_column() -> None:
    """Column metadata marks every secret column sensitive so downstream
    diagnostics can refuse to display it; ordinary columns stay non-sensitive."""
    columns = [{"name": column} for column in _SECRET_COLUMNS]
    columns.append({"name": "title"})

    flagged = {c["name"]: c["sensitive"] for c in redact_columns(columns)}

    for column in _SECRET_COLUMNS:
        assert flagged[column] is True, f"{column} not flagged sensitive"
    assert flagged["title"] is False


def test_single_sentinel_never_survives_a_diagnostic_surface() -> None:
    """The cross-cutting guarantee PRD-NFR-003 asks for: one credential
    sentinel, flowed through each diagnostic surface, is redacted or rejected
    everywhere. The redactions are targeted, not a blanket filter — the same
    sentinel survives an ordinary non-secret value."""
    text_out = sanitize_trace_text(
        f"provider rejected api_key={_SENTINEL} (password: {_SENTINEL})"
    )
    assert _SENTINEL not in text_out
    assert "[redacted]" in text_out

    assert sanitize_trace_value(_SENTINEL, key="api_key") == "[redacted]"
    nested = sanitize_trace_value({"refresh_token": _SENTINEL, "count": 2})
    assert _SENTINEL not in str(nested)
    assert nested["refresh_token"] == "[redacted]"
    assert nested["count"] == 2

    row_out = redact_row({"api_key": _SENTINEL, "id": 1})
    assert _SENTINEL not in str(row_out)

    # Targeted, not blanket: an ordinary key keeps the value.
    assert sanitize_trace_value(_SENTINEL, key="model") == _SENTINEL


def test_scholarly_model_boundary_rejects_credential_keys() -> None:
    """Provenance-surface defence: a scholarly Record model forbids extra
    keys, so a credential key cannot enter a Record and ride along into a
    public provenance object. This pins the boundary that
    serialize_public_record relies on (it does not re-check credential
    patterns itself). A valid manifest still constructs, so the guard is a
    targeted rejection, not a blanket one."""
    for key in _SAMPLE_CREDENTIALS:
        with pytest.raises(ValidationError):
            DocumentManifestModel(**{key: _SENTINEL})
    assert DocumentManifestModel(title="DerridAI").title == "DerridAI"