"""The orchestrator's Unix socket, where the command line starts, reads and cancels runs, and
the service that serves it.

Each connection carries one request and one reply, each a JSON object on one line, as on the
runner's socket (`footfall.runner.server`). A request is at most 64 KiB and names an op and
exactly that op's fields, each of the right type; anything else is refused before anything
runs. The socket's mode is 0600, in a folder of mode 0700 when the orchestrator makes it, so
only the orchestrator's own user can open it; given a group, as 0660 and 0750 in that group,
so that the group's members can too. The kernel also says which user is calling.
The orchestrator answers only users it knows, refuses any other before it reads the request,
and lets each ask only for its own ops.

    {"op": "start", "run_id": "r_...", "source": "...", "mode": "full", "personas": [...],
     "brief": "default", "focus": null, "model": "...", "cost_ceiling_usd": 12}
    {"op": "start_from_github", "by": 583231, "repository": "owner/name", "ref": "",
     "mode": "quick", "brief": "default", "focus": null, "personas": [], "model": null,
     "request_key": null, "token": null, "client": null, "allowance": null, "within": null}
    {"op": "status", "run_id": "r_..."}
    {"op": "results", "run_id": "r_..."}
    {"op": "cancel", "run_id": "r_..."}
    {"op": "runs"}
    {"op": "runs_for", "by": 583231}
    {"op": "run_page", "by": 583231, "run_id": "r_...", "within": null}
    {"op": "stop", "by": 583231, "run_id": "r_...", "within": ["owner/name"]}
    {"op": "approve", "by": 583231, "run_id": "r_...", "within": null, "through": null}
    {"op": "drop", "by": 583231, "run_id": "r_...", "within": null, "through": "desk"}
    {"op": "screenshot", "by": 583231, "run_id": "r_...", "path": "walker/screenshots/03.jpg",
     "within": null}
    {"op": "apps", "by": 583231, "within": null}
    {"op": "personas", "by": 583231}
    {"op": "run_results", "by": 583231, "run_id": "r_...", "within": null}
    {"op": "doctor"}
    {"op": "github"}
    {"op": "create_app", "code": "..."}
    {"op": "install", "installation_id": 12345}
    {"op": "sign_in", "code": "...", "verifier": "...", "redirect_uri": "https://..."}
    {"op": "person", "id": 583231}
    {"op": "oauth_person", "id": 583231}
    {"op": "revoke_client", "by": 583231, "client": "Claude", "returns_to": "claude.ai"}
    {"op": "allowed_clients"}
    {"op": "client_document", "url": "https://claude.ai/oauth/client-metadata"}
    {"op": "audit", "action": "setup_code_used"}
    {"op": "deliver", "event": "...", "delivery": "...", "signature": "sha256=...", "body": "..."}
    {"op": "settings", "by": 583231}
    {"op": "change_settings", "by": 583231, "values": {"queued_runs": "20"}}
    {"op": "set_key", "by": 583231, "key": "..."}
    {"op": "set_person_ceiling", "by": 583231, "person": 12, "usd": "10"}
    {"op": "audit_log", "by": 583231, "before": null}
    {"op": "tokens", "by": 583231}
    {"op": "make_token", "by": 583231, "name": "ci-checks", "scope": "runs",
     "repositories": ["owner/name"], "expires": "30", "allowance": "5", "digest": "..."}
    {"op": "revoke_token", "by": 583231, "token": 7}
    {"op": "agent_token", "digest": "..."}
    {"op": "approve_client", "by": 583231, "client": "Claude", "returns_to": "claude.ai",
     "scope": "runs", "repositories": [], "allowance": ""}

    {"ok": true, "result": ...}
    {"ok": false, "error": "..."}

`start` takes a run whose folder the command line has already copied into its workspace,
`workspaces / run_id`. The personas are checked against the shipped ones and the limit, the
model and the cost ceiling as the command line checks them, and the manifest and the brief
read from the workspace, all before the run's row exists. Then the run waits in the queue.

`runs_for`, `run_page`, `stop` and `screenshot` serve the pages of runs. Each names the person
`by` who asks, and answers only about the runs they may see (see `footfall.orchestrator.visible`);
`status`, `results`, `cancel` and `runs` name nobody, so only the command line may ask for
them. `screenshot` sends one of a run's findings' screenshots in base64, as `{"jpeg": "..."}`,
since the web process cannot open a run's folder of results.

`apps`, `personas` and `run_results` serve the MCP endpoint's tools: the repositories a person can
read with whether each has a manifest, the shipped personas, and a run's results. An agent token
may reach fewer repositories than its person. The operations that name a run, and `apps`, take
`within`: null for no limit, or the list of repositories the token reaches, which may be empty
and then reaches nothing. A run outside `within` is refused as a run that is not there.

The five from `settings` to `audit_log` serve Settings and the audit log. Each names the person
`by` who asks, and is refused unless they are an allowed admin, which is checked in the
transaction of the work.

Four serve agent tokens (see `footfall.agent_tokens`). `tokens`, `make_token` and
`revoke_token` serve the Tokens page. Each names the person `by` who asks, is refused unless
they are allowed, and touches only their own tokens. `agent_token` finds whom a token speaks
for. Each carries a token's SHA-256 digest and never its value, and no digest is logged.

The last two serve the OAuth server in the web process (see `footfall.client_approvals`).
`approve_client` checks and records what a person approved for a client on the consent page,
and answers what it accepted. `oauth_person` answers as `person` does, with when the person
was last refused, and the hosts Settings lists as allowed clients, and records that a client
used their access. `allowed_clients` answers those hosts alone, for the consent page and the
permission check before a first fetch. Neither carries a token, a code, or a verifier.

`revoke_client` records that a person revoked an OAuth client, before the web process deletes
its tokens, codes, and approval.

`client_document` fetches the metadata document of an OAuth client from its address (see
`footfall.orchestrator.client_documents`) and answers the client's name, its redirect
addresses, and how many seconds the web process may keep them. It refuses, with one message
whatever the reason, a document it will not use.
"""

import asyncio
import base64
import binascii
import contextlib
import functools
import json
import logging
import os
import re
import shutil
import socket
import stat
import threading
import traceback
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for_futures
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import Any, BinaryIO, Final, cast

from asgiref.sync import sync_to_async
from django.db import Error as DatabaseError
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

# Importing footfall.db configures Django, which the models need before they are imported.
from footfall import agent_tokens, anthropic_key, audit, client_approvals, db
from footfall.access import InstallationGone
from footfall.accounts import Accounts, AccountsError
from footfall.agent_tokens import TokenRefused, drop_expired
from footfall.audit import prune
from footfall.github import REPOSITORY_PATTERN, GitHub, GitHubError
from footfall.hosts import Resolver
from footfall.keyfiles import KeyFileError
from footfall.manifest import Brief, Manifest, ManifestError, load_brief, load_manifest
from footfall.orchestrator import approval, client_documents
from footfall.orchestrator.checks import CheckLoop, Deliveries
from footfall.orchestrator.doctor import Check, sandbox_checks
from footfall.orchestrator.from_github import (
    CANNOT_READ,
    GONE,
    NOT_INSTALLED,
    NOT_SENT,
    SHORT_OF_DISK,
    Resolved,
    SourceRefused,
    source_for,
)
from footfall.orchestrator.instance_settings import (
    NAMES,
    NOT_AN_ADMIN,
    PERSON_DAY_CEILING_USD,
    Effective,
    SettingsRefused,
    allowed_clients,
    change,
    load,
    person_ceiling,
)
from footfall.orchestrator.queue import (
    Queue,
    QueueFull,
    fail_queued,
    recover,
    remove_workspace,
    sweep,
)
from footfall.orchestrator.records import end_persona_rows, results_of, when
from footfall.orchestrator.run import (
    CANCELLED,
    FAILED_FIRST,
    RESULTS,
    DatabaseOpenError,
    FetchFailed,
    Runner,
    execute,
    log_failure,
)
from footfall.orchestrator.run_page import (
    NO_SUCH_SCREENSHOT,
    SCREENSHOT_PATH_MOST,
    NoSuchScreenshot,
    check_listed,
    describe,
    is_screenshot_path,
    page_of,
    read_screenshot,
)
from footfall.orchestrator.settings import Limits, load_limits
from footfall.orchestrator.visible import (
    NO_ACCESS,
    NO_SUCH_RUN,
    NOT_YOURS,
    NotAllowed,
    may_stop,
    viewer,
    visible_run,
    visible_runs,
)
from footfall.peers import WEB_UID, peer_uid
from footfall.personas import PersonaError, load_devices, load_personas, select
from footfall.runs.models import (
    RUN_ID_PATTERN,
    AuditEvent,
    Charge,
    Finding,
    Instance,
    MonthSpend,
    Person,
    Readable,
    Run,
    RunPersona,
    new_run_id,
)
from footfall.spend import MOST_DOLLARS, DaySpend, allowance_of, is_cost_ceiling
from footfall.tarball import UNREADABLE, TarballError, extract
from footfall.tester.loop import Budget
from footfall.tester.model import REQUESTABLE, ModelSpecError, model_from_spec
from footfall.token_value import DIGEST_PATTERN
from footfall.webhook import BODY_MOST, DELIVERY, ENCODED_MOST, EVENT, SIGNATURE

__all__ = [
    "BUSY_DOCUMENT",
    "MAX_REQUEST",
    "OPERATIONS",
    "UNUSABLE_DOCUMENT",
    "WEB_OPERATIONS",
    "Busy",
    "Orchestrator",
    "PersonSpends",
    "Refused",
    "day_spend",
    "default_callers",
    "listening",
    "run_service",
    "serve",
    "spent_by",
    "spent_this_month",
]

LOG = logging.getLogger(__name__)

MAX_REQUEST: Final = 64 * 1024
MAX_CONNECTIONS: Final = 64
RUNS_LISTED: Final = 50
APPS_LISTED: Final = 100  # the most repositories `apps` lists
APPS_AT_ONCE: Final = 8  # the most manifests asked for at once
APPS_WAIT = 20.0  # seconds `apps` waits for GitHub's answers; read when used
MANIFEST_KEPT: Final = 600  # seconds an answer about a manifest is kept
SWEEP_EVERY = 3600.0  # seconds between sweeps; read when used, so that a test can shorten it
NO_KEY: Final = (
    "the orchestrator has no Anthropic API key; an admin can add one in Settings, "
    "or start a quick run or one with a fake: model"
)

_READ_TIMEOUT: Final = 30.0
# The most downloads of a run's files at once. Each holds a thread of asyncio's default
# executor for up to some minutes, and that executor has few threads (eight on a 4 vCPU
# host), which every other `to_thread` call shares.
MOST_DOWNLOADS: Final = 2
# The fetches of clients' metadata documents that run at once, which is also the threads of the
# executor their lookups use. A client may name a host whose DNS never answers. The fetch's
# deadline abandons the wait and not the thread, so the lookups have an executor of their own,
# and a fetch past the bound is refused at once. Fetches are rare, made when a client is first
# seen and about once a day for each client, so 4 serves a burst of clients and holds the
# threads a stuck lookup can keep to 4. A host also has at most one lookup at a time, counting
# one whose fetch has timed out and whose thread still runs, so that one host that never
# answers cannot take the other slots.
DOCUMENTS_AT_ONCE: Final = 4
# What the orchestrator says of a client document it will not use, whatever the reason.
UNUSABLE_DOCUMENT: Final = "Footfall could not use that client's metadata document."
BUSY_DOCUMENT: Final = client_documents.BUSY_DOCUMENT
# Free bytes the workspaces' disk keeps beyond the room that the downloads under way may take.
DISK_RESERVE: Final = 2 * 1024**3
_DISCARD_LIMIT: Final = 1024 * 1024
_MAX_ERROR: Final = 4000
_CODE_PATTERN: Final = re.compile(r"[A-Za-z0-9_-]{1,100}")
_VERIFIER_PATTERN: Final = re.compile(r"[A-Za-z0-9._~-]{43,128}")  # RFC 7636
_CALLBACK_MOST: Final = 2000
_REF_MOST: Final = 255
_REQUEST_KEY_PATTERN: Final = re.compile(r"[A-Za-z0-9._-]{1,64}")
_HELD_BY_ANOTHER: Final = "That request key belongs to another run. Use a new one."
_KEY_ASKED_OTHERWISE: Final = (
    "That request key started run {run_id} with other arguments. Use a new key for a new run."
)
_KEY_OVERTAKEN: Final = (
    "{ref} is now at {now}. That request key started run {run_id} at {then}. "
    "Use a new key to test {now}."
)
_TOKEN_OR_CLIENT: Final = "A run is started with a token or through a client, not both."  # noqa: S105
_BRIEF_PATTERN: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")  # as `footfall.manifest` names it
_GITHUB_DOWN: Final = "GitHub did not answer. Try again in a minute."
# The events the web process may add to the audit log: the two the first-run page records.
WEB_ACTIONS: Final = frozenset({"setup_code_used", "setup_code_wrong"})
_VALUE_MOST: Final = 2000
_KEY_MOST: Final = 300
_AUDIT_PAGE: Final = 50
_REPOSITORIES_MOST: Final = 100  # the most repositories a request may name
_SOCKET_MODE: Final = 0o600
_FOLDER_MODE: Final = 0o700
_SHARED_SOCKET_MODE: Final = 0o660
_SHARED_FOLDER_MODE: Final = 0o750


def _is_run_id(value: object) -> bool:
    return isinstance(value, str) and RUN_ID_PATTERN.fullmatch(value) is not None


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_absolute_path(value: object) -> bool:
    return isinstance(value, str) and "\0" not in value and Path(value).is_absolute()


def _is_optional_text(value: object) -> bool:
    return value is None or isinstance(value, str)


def _is_mode(value: object) -> bool:
    return value in (Run.Mode.FULL, Run.Mode.QUICK) and isinstance(value, str)


def _is_persona_ids(value: object) -> bool:
    """A list of persona ids; an empty one means the instance's default personas."""
    return isinstance(value, list) and all(isinstance(i, str) for i in value)


def _is_optional_cost_ceiling(value: object) -> bool:
    return value is None or is_cost_ceiling(value)


def _is_code(value: object) -> bool:
    return isinstance(value, str) and _CODE_PATTERN.fullmatch(value) is not None


def _is_installation_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 2**63 - 1


def _is_verifier(value: object) -> bool:
    return isinstance(value, str) and _VERIFIER_PATTERN.fullmatch(value) is not None


def _is_callback(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) < _CALLBACK_MOST
        and value.startswith("https://")
        and re.search(r"\s", value) is None
    )


def _is_event(value: object) -> bool:
    return isinstance(value, str) and EVENT.fullmatch(value) is not None


def _is_delivery(value: object) -> bool:
    return isinstance(value, str) and DELIVERY.fullmatch(value) is not None


def _is_signature(value: object) -> bool:
    return isinstance(value, str) and SIGNATURE.fullmatch(value) is not None


def _is_body(value: object) -> bool:
    if not isinstance(value, str) or len(value) > ENCODED_MOST:
        return False
    try:
        return len(base64.b64decode(value, validate=True)) <= BODY_MOST
    except (binascii.Error, ValueError):
        return False


def _is_optional_id(value: object) -> bool:
    return value is None or _is_installation_id(value)


def _is_settings_values(value: object) -> bool:
    return (
        isinstance(value, dict)
        and all(name in NAMES for name in value)
        and all(isinstance(text, str) and len(text) <= _VALUE_MOST for text in value.values())
    )


def _is_key(value: object) -> bool:
    return isinstance(value, str) and len(value) <= _KEY_MOST


def _is_repository(value: object) -> bool:
    return isinstance(value, str) and REPOSITORY_PATTERN.fullmatch(value) is not None


def _is_repositories(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= _REPOSITORIES_MOST
        and all(_is_repository(one) for one in value)
    )


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and DIGEST_PATTERN.fullmatch(value) is not None


def _is_brief_name(value: object) -> bool:
    return isinstance(value, str) and _BRIEF_PATTERN.fullmatch(value) is not None


def _is_ref(value: object) -> bool:
    return isinstance(value, str) and len(value) <= _REF_MOST


def _is_optional_model(value: object) -> bool:
    return value is None or value in REQUESTABLE


def _is_optional_request_key(value: object) -> bool:
    return value is None or (
        isinstance(value, str) and _REQUEST_KEY_PATTERN.fullmatch(value) is not None
    )


def _is_optional_token_name(value: object) -> bool:
    return value is None or (
        isinstance(value, str) and agent_tokens.NAME_PATTERN.fullmatch(value) is not None
    )


def _is_optional_allowance(value: object) -> bool:
    return value is None or (
        isinstance(value, str) and allowance_of(value, Decimal(MOST_DOLLARS)) is not None
    )


def _is_optional_client_name(value: object) -> bool:
    return value is None or (
        isinstance(value, str) and 1 <= len(value) <= 64 and value.isprintable()
    )


def _is_client(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 64 and value.isprintable()


def _is_document_url(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 255


def _is_returns_to(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 253 and value.isprintable()


def _is_within(value: object) -> bool:
    return value is None or _is_repositories(value)


def _is_web_action(value: object) -> bool:
    return isinstance(value, str) and value in WEB_ACTIONS


_RUN = (_is_run_id, "must be a run id, r_ and 26 of the letters a to z and digits 2 to 7")
_TEXT = (_is_text, "must be a string")
_ABSOLUTE = (_is_absolute_path, "must be the tested folder's absolute path")
_OPTIONAL_TEXT = (_is_optional_text, "must be a string or null")
_MODE = (_is_mode, "must be full or quick")
_PERSONA_IDS = (_is_persona_ids, "must be a list of persona ids")
_CODE = (_is_code, "must be letters, digits, - and _, up to 100 of them")
_ID = (_is_installation_id, "must be a whole number from 1 to 9223372036854775807")
_VERIFIER = (_is_verifier, "must be 43 to 128 letters, digits, - . _ and ~")
_CALLBACK = (
    _is_callback,
    "must be an https address of under 2,000 characters, without spaces",
)
_EVENT = (_is_event, "must be a GitHub event's name, up to 64 lower-case letters and _")
_DELIVERY = (_is_delivery, "must be a delivery's id, up to 64 letters, digits and -")
_SIGNATURE = (_is_signature, "must be sha256= and 64 lower-case hexadecimal digits")
_BODY = (_is_body, "must be a delivery's body in base64, of at most 40 KiB")
_BEFORE = (
    _is_optional_id,
    "must be a whole number from 1 to 9223372036854775807, or null",
)
_VALUES = (
    _is_settings_values,
    f"must be an object of Settings' names, each with a string of at most {_VALUE_MOST:,} "
    "characters",
)
_KEY = (_is_key, f"must be a string of at most {_KEY_MOST} characters")
_REPOSITORY = (_is_repository, "must be a repository's owner and name, as owner/name")
_REPOSITORIES = (
    _is_repositories,
    f"must be a list of at most {_REPOSITORIES_MOST} repositories, each as owner/name",
)
_DIGEST = (_is_digest, "must be a SHA-256 digest, 64 lower-case hexadecimal digits")
_BRIEF = (_is_brief_name, "must be lower-case letters, digits and -, up to 64 of them")
_REF = (_is_ref, f"must be a string of at most {_REF_MOST} characters")
_MODEL = (_is_optional_model, f"must be {', '.join(REQUESTABLE)}, or null")
_REQUEST_KEY = (
    _is_optional_request_key,
    "must be 1 to 64 letters, digits, dots, hyphens, and underscores, or null",
)
_TOKEN_NAME = (
    _is_optional_token_name,
    "must be 1 to 64 letters, digits, dots, hyphens, and underscores, or null",
)
_ALLOWANCE = (
    _is_optional_allowance,
    f"must be dollars from 0 to {MOST_DOLLARS} with at most two decimal places, or null",
)
_THROUGH = (
    _is_optional_client_name,
    "must be 1 to 64 characters naming the client that answered, or null",
)
_CLIENT = (_is_client, "must be 1 to 64 printable characters naming the client")
_RETURNS_TO = (
    _is_returns_to,
    "must be 1 to 253 printable characters naming where the client returns",
)
_CLIENT_OR_NULL = (
    _is_optional_client_name,
    "must be 1 to 64 characters naming the client that started the run, or null",
)
_DOCUMENT_URL = (
    _is_document_url,
    "must be 1 to 255 characters naming a client's metadata document",
)
_WITHIN = (_is_within, "must be a list of up to 100 repositories, or null")
_WEB_ACTION = (_is_web_action, f"must be one of {', '.join(sorted(WEB_ACTIONS))}")
_SCREENSHOT = (
    is_screenshot_path,
    "must be a path to a .jpg in the run's folder, of letters, digits, - . _ and /, "
    f"up to {SCREENSHOT_PATH_MOST} of them",
)

_OPTIONAL_CEILING = (
    _is_optional_cost_ceiling,
    f"must be a number of dollars from 0.01 to {MOST_DOLLARS}, with at most two decimal "
    "places, or null",
)

_OPS: Final[Mapping[str, Mapping[str, tuple[Callable[[object], bool], str]]]] = {
    "start": {
        "run_id": _RUN,
        "source": _ABSOLUTE,
        "mode": _MODE,
        "personas": _PERSONA_IDS,
        "brief": _TEXT,
        "focus": _OPTIONAL_TEXT,
        "model": _OPTIONAL_TEXT,
        "cost_ceiling_usd": _OPTIONAL_CEILING,
    },
    "start_from_github": {
        "by": _ID,
        "repository": _REPOSITORY,
        "ref": _REF,
        "mode": _MODE,
        "brief": _BRIEF,
        "focus": _OPTIONAL_TEXT,
        "personas": _PERSONA_IDS,
        "model": _MODEL,
        "request_key": _REQUEST_KEY,
        "token": _TOKEN_NAME,
        "client": _CLIENT_OR_NULL,
        "allowance": _ALLOWANCE,
        "within": _WITHIN,
    },
    "status": {"run_id": _RUN},
    "results": {"run_id": _RUN},
    "cancel": {"run_id": _RUN},
    "runs": {},
    "runs_for": {"by": _ID},
    "kept_days": {"by": _ID},
    "run_page": {"by": _ID, "run_id": _RUN, "within": _WITHIN},
    "stop": {"by": _ID, "run_id": _RUN, "within": _WITHIN},
    "approve": {"by": _ID, "run_id": _RUN, "within": _WITHIN, "through": _THROUGH},
    "drop": {"by": _ID, "run_id": _RUN, "within": _WITHIN, "through": _THROUGH},
    "screenshot": {"by": _ID, "run_id": _RUN, "path": _SCREENSHOT, "within": _WITHIN},
    "apps": {"by": _ID, "within": _WITHIN},
    "personas": {"by": _ID},
    "run_results": {"by": _ID, "run_id": _RUN, "within": _WITHIN},
    "doctor": {},
    "github": {},
    "create_app": {"code": _CODE},
    "install": {"installation_id": _ID},
    "sign_in": {"code": _CODE, "verifier": _VERIFIER, "redirect_uri": _CALLBACK},
    "person": {"id": _ID},
    "audit": {"action": _WEB_ACTION},
    "deliver": {"event": _EVENT, "delivery": _DELIVERY, "signature": _SIGNATURE, "body": _BODY},
    "settings": {"by": _ID},
    "change_settings": {"by": _ID, "values": _VALUES},
    "set_key": {"by": _ID, "key": _KEY},
    "set_person_ceiling": {"by": _ID, "person": _ID, "usd": _TEXT},
    "audit_log": {"by": _ID, "before": _BEFORE},
    "tokens": {"by": _ID},
    "make_token": {
        "by": _ID,
        "name": _TEXT,
        "scope": _TEXT,
        "repositories": _REPOSITORIES,
        "expires": _TEXT,
        "allowance": _TEXT,
        "digest": _DIGEST,
    },
    "revoke_token": {"by": _ID, "token": _ID},
    "agent_token": {"digest": _DIGEST},
    "oauth_person": {"id": _ID},
    "allowed_clients": {},
    "revoke_client": {"by": _ID, "client": _CLIENT, "returns_to": _RETURNS_TO},
    "client_document": {"url": _DOCUMENT_URL},
    "approve_client": {
        "by": _ID,
        "client": _CLIENT,
        "returns_to": _RETURNS_TO,
        "scope": _TEXT,
        "repositories": _REPOSITORIES,
        "allowance": _TEXT,
    },
}

OPERATIONS: Final = frozenset(_OPS)
WEB_OPERATIONS: Final = frozenset(
    {
        "start_from_github",
        "runs_for",
        "kept_days",
        "run_page",
        "stop",
        "approve",
        "drop",
        "screenshot",
        "github",
        "create_app",
        "install",
        "sign_in",
        "person",
        "audit",
        "deliver",
        "settings",
        "change_settings",
        "set_key",
        "set_person_ceiling",
        "audit_log",
        "tokens",
        "make_token",
        "revoke_token",
        "agent_token",
        "apps",
        "personas",
        "run_results",
        "oauth_person",
        "approve_client",
        "allowed_clients",
        "client_document",
        "revoke_client",
    }
)


def default_callers() -> dict[int, frozenset[str]]:
    """Who may ask for what: the orchestrator's own user for every operation, and the web
    process's user for those that start runs of GitHub repositories, list, show and stop the
    runs a person may see and send their screenshots, list the repositories and the personas
    they may start runs of and read a run's results for the endpoint's tools, set up the
    GitHub App, sign people in, add the web process's own audit events, pass on GitHub's
    deliveries, serve Settings and the audit log to admins, and make, list, revoke, and look up
    agent tokens."""
    # The orchestrator's own user comes last, so that it keeps every operation even if it
    # shares the web user's id.
    return {WEB_UID: WEB_OPERATIONS, os.geteuid(): OPERATIONS}


class Refused(Exception):
    """A request the orchestrator will not carry out. Its message says why."""


class Busy(Refused):
    """A document fetch refused for want of capacity. It is no verdict on the client or its
    document, so nothing is recorded against either."""


class _KeyTaken(Exception):
    """The person already has a run with the request key."""


def _show(value: object) -> str:
    text = repr(value)
    return text if len(text) <= 40 else f"{text[:37]}..."


def _parse(line: bytes, uid: int, allowed: frozenset[str]) -> tuple[str, dict[str, Any]]:
    """Return a request's op and fields, or raise Refused saying what is wrong with it,
    including an op that user `uid`, who may ask only for `allowed`, may not ask for."""
    try:
        request = json.loads(line)
    except (ValueError, RecursionError) as error:
        raise Refused("request is not valid JSON") from error
    if not isinstance(request, dict):
        raise Refused("request must be a JSON object")
    op = request.pop("op", None)
    if not isinstance(op, str) or op not in _OPS:
        raise Refused(f"unknown op: {_show(op)}")
    if op not in allowed:
        LOG.warning("refused user %d the operation %s", uid, op)
        raise Refused(f"user {uid} may not ask for {op}")
    fields = _OPS[op]
    for name in request:
        if name not in fields:
            raise Refused(f"unexpected field: {name[:40]}")
    for name, (check, rule) in fields.items():
        if name not in request:
            raise Refused(f"missing field: {name}")
        if not check(request[name]):
            raise Refused(f"{name} {rule}")
    return op, request


# ---------------------------------------------------------------- the operations


type Execute = Callable[[str, asyncio.Event], Awaitable[None]]


@dataclass(frozen=True)
class _Checked:
    """What `start` read while it checked a request: the app's name, the brief's, and each
    persona's device, in the run's order."""

    app_name: str
    brief: str
    devices: dict[str, str]


WEBHOOK_CHECK: Final = "The orchestrator has the GitHub App's webhook secret"


async def _no_doctor() -> list[Check]:
    raise Refused("this orchestrator has no sandbox checks to run")


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def _key_in_environment() -> bool:
    """Whether this process's environment holds an Anthropic API key. The default of an
    Orchestrator made without the service, which knows no key folder; the service gives its
    own, which reads the key file first."""
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


class _Stopped(Exception):
    """The download was stopped because its run was cancelled."""


class _Stoppable:
    """A stream that refuses to be read once `stop` is set, so that a thread unpacking it
    ends at its next read."""

    def __init__(self, stream: Any, stop: threading.Event) -> None:
        self._stream = stream
        self._stop = stop

    def read(self, size: int = -1) -> bytes:
        if self._stop.is_set():
            raise _Stopped
        data: bytes = self._stream.read(size)
        return data


class Orchestrator:
    """The six operations, on the queue of runs and the run database.

    `execute` runs one run, given its id and the event that cancels it; the service gives it
    `footfall.orchestrator.run.execute` with the runner and the day's spend. Each run it has
    started has its event until the run ends. `limits` are the environment's and the defaults;
    each `start` reads Settings over them, and gives the queue and `day`, the day's spend, the
    values it finds. `keys` is the folder of the Anthropic key, which Settings may replace, and
    `environ` is where its key is when the folder has none. `disk_budget` is the most bytes that
    the files of a run of a repository on GitHub may come to, as downloaded and as unpacked, and
    `disk_free` says how many bytes are free where a folder is. `results` is the folder of the
    runs' results, which `execute` writes into and `screenshot` reads from.
    """

    def __init__(
        self,
        limits: Limits,
        *,
        workspaces: Path,
        execute: Execute,
        day: DaySpend | None = None,
        has_key: Callable[[], bool] = _key_in_environment,
        doctor: Callable[[], Awaitable[list[Check]]] = _no_doctor,
        accounts: Accounts | None = None,
        deliveries: Deliveries | None = None,
        keys: Path | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
        people: "PersonSpends | None" = None,
        disk_budget: int = 8 * 1024**3,
        disk_free: Callable[[Path], int] = _free_bytes,
        results: Path = RESULTS,
        monotonic: Callable[[], float] = monotonic,
        resolver: Resolver | None = None,
        exchange: client_documents.Exchange = client_documents.exchange,
    ) -> None:
        self._base = limits
        self._lookups = ThreadPoolExecutor(
            max_workers=DOCUMENTS_AT_ONCE, thread_name_prefix="document"
        )
        # The hosts a lookup thread is still running for.
        self._looking: set[str] = set()
        # The document fetches under way, by address.
        self._fetching: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._resolver = self._look_up if resolver is None else resolver
        self._documents = asyncio.Semaphore(DOCUMENTS_AT_ONCE)
        self._exchange = exchange
        self._monotonic = monotonic
        # Whether each repository has a manifest, as GitHub last said, and when. Keyed by the
        # lower-cased name. An answer GitHub did not give is not kept.
        self._manifests: dict[str, tuple[bool, float]] = {}
        self._results = results
        self._disk_budget = disk_budget
        self._disk_free = disk_free
        self._downloading = 0
        self._keys = keys
        self._environ = os.environ if environ is None else environ
        self._clock = clock or _now
        self._day = day
        # `run_service` passes the `PersonSpends` that `execute` charges. It must be that one:
        # a person's spend is read from the database once and then added to in memory, so a
        # separate object here would go stale as their runs spend. A bare one is for tests.
        self._people = PersonSpends(clock=self._clock) if people is None else people
        self._deliveries = deliveries
        self._doctor = doctor
        self._accounts = accounts
        self._doctoring = False
        self._has_key = has_key
        self._workspaces = workspaces
        self._execute = execute
        self._cancels: dict[str, asyncio.Event] = {}
        self._downloads = asyncio.Semaphore(MOST_DOWNLOADS)
        self.queue = Queue(limits, self._start, self._refuse_queued)

    def running(self) -> list[str]:
        """The runs that have an event to stop them, in the order it was made: those started
        and not yet ended, and one asked to stop a moment before it starts."""
        return list(self._cancels)

    async def answer(self, op: str, fields: Mapping[str, Any]) -> object:
        """Carry out one checked request and return its result. Raises Refused, or
        Run.DoesNotExist for a run that is not there."""
        match op:
            case "start":
                return await self.start(fields)
            case "start_from_github":
                return await self.start_from_github(fields)
            case "status":
                return await self.status(fields["run_id"])
            case "results":
                return await sync_to_async(results_of)(fields["run_id"])
            case "cancel":
                return await self.cancel(fields["run_id"])
            case "doctor":
                return await self.doctor()
            case "runs":
                return await sync_to_async(_newest)()
            case "runs_for":
                await self.lapse(self._clock())
                return await sync_to_async(_runs_for)(fields["by"])
            case "kept_days":
                return await self.kept_days(fields["by"])
            case "run_page":
                return await self.run_page(fields["by"], fields["run_id"], fields["within"])
            case "stop":
                return await self.stop(fields["by"], fields["run_id"], fields["within"])
            case "approve":
                return await self.approve(fields)
            case "drop":
                return await self.drop(fields)
            case "screenshot":
                return await self.screenshot(
                    fields["by"], fields["run_id"], fields["path"], fields["within"]
                )
            case "apps":
                return await self.apps(fields["by"], fields["within"])
            case "personas":
                return await self.personas(fields["by"])
            case "run_results":
                return await self.run_results(fields["by"], fields["run_id"], fields["within"])
            case "github":
                return await self._github().state()
            case "create_app":
                return await self._github().create_app(fields["code"])
            case "install":
                return await self._github().install(fields["installation_id"])
            case "sign_in":
                return await self._github().sign_in(
                    fields["code"], fields["verifier"], fields["redirect_uri"]
                )
            case "person":
                return await self._github().person(fields["id"])
            case "audit":
                await self._github().audit(fields["action"])
                return None
            case "deliver":
                return await self._deliver(fields)
            case "settings":
                return await sync_to_async(self._settings)(fields["by"])
            case "change_settings":
                changed = await sync_to_async(self._change_settings)(fields["by"], fields["values"])
                await self._apply_settings()
                return changed
            case "set_key":
                return await sync_to_async(self._set_key)(fields["by"], fields["key"])
            case "set_person_ceiling":
                return await sync_to_async(self._set_person_ceiling)(
                    fields["by"], fields["person"], fields["usd"]
                )
            case "audit_log":
                return await sync_to_async(_audit_page)(fields["by"], fields["before"])
            case "tokens":
                return await sync_to_async(self._tokens)(fields["by"])
            case "make_token":
                return await sync_to_async(self._make_token)(fields)
            case "revoke_token":
                return await sync_to_async(self._revoke_token)(fields["by"], fields["token"])
            case "agent_token":
                return await sync_to_async(self._agent_token)(fields["digest"])
            case "oauth_person":
                person = await self._github().oauth_person(fields["id"])
                hosts = await sync_to_async(allowed_clients)()
                return {**person, "allowed_clients": list(hosts)}
            case "revoke_client":
                return await sync_to_async(self._revoke_client)(fields)
            case "allowed_clients":
                return {"hosts": list(await sync_to_async(allowed_clients)())}
            case "client_document":
                return await self._client_document(fields["url"])
            case "approve_client":
                return await sync_to_async(self._approve_client)(fields)
            case _:
                raise AssertionError(op)

    async def _look_up(self, host: str, port: int) -> list[str]:
        """Resolve a document's host on the executor of document lookups. A host with a lookup
        still running, one whose fetch timed out included, is not looked up again. Nor is a host
        when as many lookups as the executor has threads are running: it would queue behind
        them, wait out the fetch's deadline, and fail as an ordinary refusal."""
        if host in self._looking or len(self._looking) >= DOCUMENTS_AT_ONCE:
            LOG.info("client document refused: reason=capacity host=%s", host)
            raise client_documents.LookupBusy(host)
        loop = asyncio.get_running_loop()

        def done(_: object) -> None:
            with contextlib.suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(self._looking.discard, host)

        self._looking.add(host)
        work = self._lookups.submit(
            functools.partial(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
        )
        work.add_done_callback(done)
        return [str(info[4][0]) for info in await asyncio.wrap_future(work)]

    async def _client_document(self, url: str) -> dict[str, Any]:
        """The document at `url`. A fetch of an address that another is still fetching waits
        for that fetch's answer, so that two people connecting a new client at once are both
        answered, and neither is refused as busy."""
        running = self._fetching.get(url)
        if running is None:
            running = asyncio.ensure_future(self._fetch_document(url))
            self._fetching[url] = running

            def done(task: "asyncio.Future[dict[str, Any]]") -> None:
                self._fetching.pop(url, None)
                if not task.cancelled():
                    task.exception()  # read, so that a fetch nobody awaits logs nothing

            running.add_done_callback(done)
        # Shielded, so that one caller that gives up does not cancel the fetch for the others.
        return await asyncio.shield(running)

    async def _fetch_document(self, url: str) -> dict[str, Any]:
        if self._documents.locked():
            LOG.info("client document refused: reason=capacity")
            raise Busy(BUSY_DOCUMENT)
        async with self._documents:
            hosts = await sync_to_async(allowed_clients)()
            try:
                document = await client_documents.fetch(
                    url, allowed=hosts, resolver=self._resolver, exchange=self._exchange
                )
            except client_documents.DocumentBusy:
                raise Busy(BUSY_DOCUMENT) from None
            except client_documents.DocumentRefused:
                raise Refused(UNUSABLE_DOCUMENT) from None
        return {
            "name": document.name,
            "redirect_uris": list(document.redirect_uris),
            "max_age": document.max_age,
        }

    async def _deliver(self, fields: Mapping[str, Any]) -> dict[str, bool]:
        if self._deliveries is None:
            raise Refused("this orchestrator has no GitHub settings")
        taken = await self._deliveries.take(
            fields["event"],
            fields["delivery"],
            fields["signature"],
            base64.b64decode(fields["body"], validate=True),
        )
        return {"taken": taken}

    def _settings(self, by: int) -> dict[str, Any]:
        with transaction.atomic():
            _admin(by)
            found = load(self._base)
            now = self._clock().astimezone(UTC)
            today = _start_of_day(now)
            values = {
                name: {
                    "value": _text_of(getattr(found, name), name),
                    "set": _text_of(getattr(found, name), name)
                    if found.sources[name] == "settings"
                    else "",
                    "source": found.sources[name],
                }
                for name in NAMES
            }
            people = [
                {
                    "id": one.github_id,
                    "login": one.login,
                    "ceiling_usd": _text_of(
                        PERSON_DAY_CEILING_USD
                        if one.day_ceiling_usd is None
                        else one.day_ceiling_usd
                    ),
                    "ceiling_set": ""
                    if one.day_ceiling_usd is None
                    else _text_of(one.day_ceiling_usd),
                    "today_usd": _text_of(spent_by(one.github_id, today)),
                    "month_usd": _text_of(spent_this_month(one.github_id, now)),
                }
                for one in Person.objects.filter(allowed=True).order_by("login")
            ]
            organisation = Instance.objects.filter(pk=1).values_list("organisation", flat=True)
            return {
                "values": values,
                "key": self._key(),
                "people": people,
                "personas": list(load_personas(load_devices())),
                "organisation": bool(organisation.first()),
            }

    def _key(self) -> dict[str, str] | None:
        """The key's last four characters and where it comes from, never the key."""
        if self._keys is None:
            text = self._environ.get("ANTHROPIC_API_KEY", "")
            found: tuple[str, str] | None = (text, "environment") if text else None
        else:
            found = anthropic_key.read(self._keys, self._environ)
        return None if found is None else {"last4": found[0][-4:], "source": found[1]}

    def _change_settings(self, by: int, texts: Mapping[str, str]) -> dict[str, list[str]]:
        with transaction.atomic():
            admin = _admin(by)
            try:
                changed = change(by, admin.login, texts, self._base, now=self._clock())
            except SettingsRefused as refused:
                raise Refused(str(refused)) from None
        return {"changed": changed}

    def _set_key(self, by: int, text: str) -> dict[str, str]:
        with transaction.atomic():
            admin = _admin(by)
            if self._keys is None:
                raise Refused("this orchestrator has no folder for a key")
            try:
                last4 = anthropic_key.save(self._keys, text)
            except anthropic_key.KeyRefused as refused:
                raise Refused(str(refused)) from None
            except KeyFileError as error:
                # Its message names a folder or file, never the key.
                LOG.error("the Anthropic key could not be saved: %s", error)
                raise Refused(f"The key could not be saved: {error}.") from None
            try:
                audit.record(
                    AuditEvent.Action.KEY_CHANGED,
                    at=self._clock(),
                    person_id=by,
                    login=admin.login,
                    detail=f"ends in {last4}",
                )
            except DatabaseError as error:
                # The file is written and the entry rolls back, so say so where an operator
                # looks. The class alone: a database's message can quote the row.
                LOG.error(
                    "the Anthropic key ending in %s was saved but its audit entry could not "
                    "be written (%s)",
                    last4,
                    type(error).__name__,
                )
                raise
        return {"last4": last4}

    def _tokens(self, by: int) -> dict[str, Any]:
        with transaction.atomic():
            person = _viewer(by)
            found = load(self._base)
            cap = found.allowance_cap_usd
            return {
                "tokens": agent_tokens.listing(person, self._clock(), cap),
                "allowance_most": _text_of(cap),
                "allowance_default": _text_of(min(found.default_allowance_usd, cap)),
            }

    def _make_token(self, fields: Mapping[str, Any]) -> dict[str, int]:
        with transaction.atomic():
            person = _viewer(fields["by"])
            found = load(self._base)
            try:
                made = agent_tokens.make(
                    person,
                    name=fields["name"],
                    scope=fields["scope"],
                    repositories=fields["repositories"],
                    expires=fields["expires"],
                    allowance=fields["allowance"],
                    digest=fields["digest"],
                    cap=found.allowance_cap_usd,
                    default=found.default_allowance_usd,
                    now=self._clock(),
                )
            except TokenRefused as refused:
                raise Refused(str(refused)) from None
        return {"id": made}

    def _revoke_token(self, by: int, token: int) -> dict[str, Any]:
        with transaction.atomic():
            person = _viewer(by)
            try:
                agent_tokens.revoke(person, token, self._clock())
            except TokenRefused as refused:
                raise Refused(str(refused)) from None
        return {}

    def _approve_client(self, fields: Mapping[str, Any]) -> dict[str, object]:
        with transaction.atomic():
            person = _viewer(fields["by"])
            found = load(self._base)
            try:
                return client_approvals.approve(
                    person,
                    client=fields["client"],
                    returns_to=fields["returns_to"],
                    scope=fields["scope"],
                    repositories=fields["repositories"],
                    allowance=fields["allowance"],
                    cap=found.allowance_cap_usd,
                    default=found.default_allowance_usd,
                    now=self._clock(),
                )
            except TokenRefused as refused:
                raise Refused(str(refused)) from None

    def _revoke_client(self, fields: Mapping[str, Any]) -> dict[str, object]:
        with transaction.atomic():
            client_approvals.revoke(
                _viewer(fields["by"]),
                client=fields["client"],
                returns_to=fields["returns_to"],
                now=self._clock(),
            )
            return {}

    def _agent_token(self, digest: str) -> dict[str, object]:
        with transaction.atomic():
            try:
                return agent_tokens.look_up(digest, self._clock())
            except TokenRefused as refused:
                raise Refused(str(refused)) from None

    def _set_person_ceiling(self, by: int, person_id: int, usd: str) -> dict[str, Any]:
        with transaction.atomic():
            admin = _admin(by)
            # This read takes no row lock. Every sync_to_async call in the orchestrator shares
            # one thread. Two changes to a ceiling cannot interleave. Django's select_for_update
            # has no effect on SQLite anyway.
            person = Person.objects.filter(github_id=person_id, allowed=True).first()
            if person is None:
                raise Refused("That person is not allowed on this instance.")
            try:
                after = person_ceiling(usd)
            except SettingsRefused as refused:
                raise Refused(str(refused)) from None
            if after == person.day_ceiling_usd:
                return {}
            Person.objects.filter(pk=person_id).update(day_ceiling_usd=after)
            audit.record(
                AuditEvent.Action.SETTING_CHANGED,
                at=self._clock(),
                person_id=by,
                login=admin.login,
                detail=(
                    f"ceiling for {person.login}: "
                    f"${_text_of(_effective_ceiling(person.day_ceiling_usd))} to "
                    f"${_text_of(_effective_ceiling(after))}"
                ),
            )
        return {}

    def _github(self) -> Accounts:
        if self._accounts is None:
            raise Refused("this orchestrator has no GitHub settings")
        return self._accounts

    async def doctor(self) -> list[dict[str, Any]]:
        """Run the sandbox's checks and return each as a name, whether it passed, and a detail.
        Refused while a run is running, which the check run would compete with for the
        machine, and while another doctor is. Runs queued meanwhile wait for it to end."""
        if self.running() or self.queue.active():
            raise Refused("a run is under way. Run footfall doctor when it ends.")
        if self._doctoring:
            raise Refused("footfall doctor is already running. Wait for it to end.")
        # Nothing awaits between the check above and the hold, so no run slips in. A run
        # queued meanwhile waits, and starts when the doctor ends.
        self._doctoring = True
        try:
            async with self.queue.held():
                checks = await self._doctor()
                if self._accounts is not None:
                    checks = [*checks, *await self._webhook_check(self._accounts)]
        finally:
            self._doctoring = False
        return [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in checks]

    async def _webhook_check(self, accounts: Accounts) -> list[Check]:
        """The webhook secret's check, or none before the App exists. A failure to read the
        database is a failed check, so the doctor's other checks still reach the operator."""
        try:
            webhook = await accounts.webhook_state()
        except Exception as error:  # noqa: BLE001  # any kind, logged by class and frames
            _log_unexpected("doctor", error)
            detail = f"the orchestrator could not read its database ({type(error).__name__})"
            return [Check(WEBHOOK_CHECK, False, detail)]
        return [] if webhook is None else [Check(WEBHOOK_CHECK, *webhook)]

    async def start(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Make the run's row, and a row for each persona of a full run, and queue it. Every
        check comes first; a queue that refuses the run leaves no row."""
        run_id = fields["run_id"]
        found = await self._apply_settings()
        fields = _filled(fields, found)
        checked = await asyncio.to_thread(self._check, fields)
        await sync_to_async(_make)(fields, checked, found.max_actions)
        quick = fields["mode"] == Run.Mode.QUICK
        try:
            place = self.queue.submit(run_id, 1 if quick else len(fields["personas"]))
        except (QueueFull, ValueError) as refusal:
            await sync_to_async(_unmake)(run_id)
            # A cancel that came while the rows were made has nothing left to cancel.
            self._cancels.pop(run_id, None)
            raise Refused(str(refusal)) from None
        LOG.info("run %s is queued at place %d", run_id, place)
        return {"run_id": run_id, "place": place}

    async def start_from_github(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Queue a run of a repository on GitHub for a person who may read it. The ref is
        resolved and the manifest and the brief are read at the commit it names; the files
        themselves are downloaded when the run leaves the queue, so no workspace exists yet.
        A full run is refused once the day's or the person's ceiling is reached, which a
        local run's `execute` would otherwise find only when it started."""
        by: int = fields["by"]
        repository: str = fields["repository"]
        within: list[str] | None = fields["within"]
        key: str | None = fields["request_key"]
        token: str = fields["token"] or ""
        client: str = fields["client"] or ""
        asked: str | None = fields["allowance"]
        if token and client:
            raise Refused(_TOKEN_OR_CLIENT)
        if within is not None and repository.lower() not in {one.lower() for one in within}:
            raise Refused(CANNOT_READ.format(repository=repository))
        earlier = None if key is None else await self._keyed(by, key, repository)
        found = await self._apply_settings()
        person = await sync_to_async(Person.objects.filter(github_id=by, allowed=True).first)()
        if person is None:
            raise Refused(CANNOT_READ.format(repository=repository))
        if earlier is not None:
            # The key's run, which may spell the repository in another case.
            repository = earlier.repository
        resolved, manifest, brief = await self._read_from_github(
            repository, fields["ref"], fields["brief"], person.login
        )
        if earlier is not None:
            return self._again(earlier, fields, resolved, brief.name)
        run_id = new_run_id()
        made = _filled(
            {
                "run_id": run_id,
                "source": "",
                "mode": fields["mode"],
                "personas": fields["personas"] or list(manifest.test.personas),
                "brief": fields["brief"],
                "focus": fields["focus"],
                "model": fields["model"],
                "cost_ceiling_usd": None,
            },
            found,
        )
        checked = await asyncio.to_thread(self._check, made, found=(manifest, brief))
        quick = made["mode"] == Run.Mode.QUICK
        if not quick:
            await self._refuse_a_reached_ceiling(by)
        limit = _allowance_limit(token or client, asked, found.allowance_cap_usd)
        holds = approval.waits(made["mode"], len(made["personas"]), limit)
        try:
            await sync_to_async(_make)(
                made,
                checked,
                found.max_actions,
                started_by=by,
                repository=repository,
                ref=resolved.ref,
                commit=resolved.commit,
                token_name=token,
                client_name=client,
                request_key=key or "",
                allowance=limit,
                awaiting=holds,
                made_at=self._clock(),
            )
        except _KeyTaken:
            # Another request with the same key made its run while this one read GitHub.
            earlier = await self._keyed(by, key or "", repository)
            if earlier is None:  # pragma: no cover  # the run was swept in that moment
                raise Refused(_HELD_BY_ANOTHER) from None
            return self._again(earlier, fields, resolved, brief.name)
        slots = 1 if quick else len(made["personas"])
        try:
            if holds:
                self.queue.await_approval(run_id, slots)
                place = 0
            else:
                place = self.queue.submit(run_id, slots)
        except (QueueFull, ValueError) as refusal:
            await sync_to_async(_unmake)(run_id)
            self._cancels.pop(run_id, None)
            raise Refused(str(refusal)) from None
        source = f"{repository} at {resolved.commit[:7]}"
        if resolved.ref:
            source += f" ({resolved.ref})"
        await sync_to_async(audit.record)(
            AuditEvent.Action.RUN_STARTED,
            at=self._clock(),
            person_id=by,
            login=person.login,
            detail=_run_detail(
                source, run_id, token, ", awaiting approval" if holds else "", client
            ),
        )
        if holds:
            LOG.info("run %s of %s is awaiting approval", run_id, repository)
        else:
            LOG.info("run %s of %s is queued at place %d", run_id, repository, place)
        return _start_answer(await Run.objects.aget(id=run_id), place, fresh=True)

    async def _keyed(self, by: int, key: str, repository: str) -> Run | None:
        """The run the person `by` started with this request key, or None when they started
        none. A run of another repository than the one asked for, which includes one outside
        `within`, is refused, and not named."""
        run = await Run.objects.filter(started_by=by, request_key=key).afirst()
        if run is not None and run.repository.lower() != repository.lower():
            raise Refused(_HELD_BY_ANOTHER)
        return run

    def _again(
        self, run: Run, fields: Mapping[str, Any], resolved: Resolved, brief: str
    ) -> dict[str, Any]:
        """`run` as a start answers it, when this start with its request key asks for the
        same run of the same commit. Otherwise a `Refused` that says what changed, so that a
        retry never starts a second run and never answers one of code that has moved on."""
        changed = _changed_since(run, fields, resolved, brief)
        if changed is not None:
            raise Refused(changed)
        return _start_answer(run, self.queue.place(run.id) or 0, fresh=False)

    async def apps(self, by: int, within: list[str] | None) -> dict[str, object]:
        """The repositories the person `by` can read and that `within` allows, at most
        `APPS_LISTED` of them in alphabetical order without regard to case, with the count of
        the rest, and for each whether it has a `footfall.toml` on its default branch. That is
        null when GitHub did not say in time, which is not kept. An answer is kept for
        `MANIFEST_KEPT` seconds."""
        names = await sync_to_async(_readable_names)(by, within)
        listed, more = names[:APPS_LISTED], max(0, len(names) - APPS_LISTED)
        now = self._monotonic()
        answers: dict[str, bool | None] = {}
        unknown: list[str] = []
        for name in listed:
            held = self._manifests.get(name.lower())
            if held is not None and now - held[1] < MANIFEST_KEPT:
                answers[name] = held[0]
            else:
                unknown.append(name)
        if unknown:
            asked = await self._manifests_of(unknown)
            for name, answer in asked.items():
                answers[name] = answer
                if answer is not None:
                    self._manifests[name.lower()] = (answer, now)
        return {
            "apps": [{"repository": name, "manifest": answers[name]} for name in listed],
            "more": more,
        }

    async def _manifests_of(self, names: list[str]) -> dict[str, bool | None]:
        """Whether each repository has a manifest, asked with one installation token, eight at
        a time. A repository GitHub gives no answer for in time, or an error, is None. So is
        every one when the App is no longer installed."""
        github = self._github().github

        async def ask(token: str) -> dict[str, bool | None]:
            return await asyncio.to_thread(_probe, github, token, names)

        try:
            return await self._github().with_installation_token(ask)
        except (InstallationGone, AccountsError):
            return dict.fromkeys(names)
        except GitHubError as error:
            LOG.warning("GitHub failed for the manifests of the apps (%s)", type(error).__name__)
            return dict.fromkeys(names)

    async def personas(self, by: int) -> dict[str, object]:
        """The shipped personas, each with its goal and its device as a run's page describes
        it, the most a run may have, and the personas a run has when it names none."""
        await sync_to_async(_viewer)(by)
        found = await self._apply_settings()
        shipped = await asyncio.to_thread(lambda: load_personas(load_devices()))
        return {
            "personas": [
                {"id": persona.id, "goal": persona.goal, "device": describe(persona)}
                for persona in shipped.values()
            ],
            "most": found.personas_per_run,
            "default": list(found.default_personas[: found.personas_per_run]),
        }

    async def run_results(self, by: int, run_id: str, within: list[str] | None) -> dict[str, Any]:
        """The run's results, as `results` gives them, for the person `by` when they may see
        the run and `within` allows it."""
        await sync_to_async(_visible_run)(by, run_id, within)
        try:
            return await sync_to_async(results_of)(run_id)
        except Run.DoesNotExist:  # swept since it was read
            raise Refused(NO_SUCH_RUN.format(run_id=run_id)) from None

    async def _reached(self, person_id: int) -> str | None:
        """Why a full run cannot start: the day's ceiling or the person's has been reached,
        or None."""
        if self._day is not None and self._day.reached():
            return self._day.reason_before_start
        person = await self._people.of_person(person_id)
        if person.reached():
            return person.reason_before_start
        return None

    async def _refuse_a_reached_ceiling(self, person_id: int) -> None:
        """Refuse a full run when the day's ceiling or the person's has been reached."""
        reason = await self._reached(person_id)
        if reason is not None:
            raise Refused(reason)

    async def _read_from_github(
        self, repository: str, ref: str, brief: str, login: str
    ) -> tuple[Resolved, Manifest, Brief]:
        """The commit `ref` names and the manifest and brief at it, read with the
        installation's token in a thread. Every failure is a `Refused` for the person; the
        token is in no message, and a failure of GitHub is logged by its class alone."""
        github = self._github().github

        async def ask(token: str) -> tuple[Resolved, Manifest, Brief]:
            return await asyncio.to_thread(source_for, github, token, repository, ref, brief, login)

        try:
            return await self._github().with_installation_token(ask)
        except SourceRefused as refusal:
            raise Refused(refusal.message) from None
        except ManifestError as error:
            raise Refused(str(error)) from None
        except InstallationGone:
            raise Refused(NOT_INSTALLED.format(repository=repository)) from None
        except AccountsError as error:
            raise Refused(str(error)) from None
        except GitHubError as error:
            LOG.warning("GitHub failed for a run of a repository (%s)", type(error).__name__)
            raise Refused(_GITHUB_DOWN) from None

    async def _fetch(self, run_id: str, workspace: Path) -> None:
        """Download the files of a run of a repository on GitHub into `workspace`, which must
        not exist, as the run leaves the queue, once one of `MOST_DOWNLOADS` places is free. The
        token is one that is good now, not the one from when the run started, because a run may
        wait in the queue for longer than a token lives: the kept token is used while it has
        more than five minutes left, and a new one is made otherwise. Raises
        `FetchFailed` with the reason to show; the token is in no reason, and a failure is
        logged by its class alone. No workspace is left behind on a failure."""
        row = await Run.objects.aget(id=run_id)
        repository, commit = row.repository, row.commit
        sha7 = commit[:7]
        accounts = self._github()

        stop = threading.Event()

        def unpack(token: str) -> None:
            with accounts.github.open_tarball(token, repository, commit) as stream:
                extract(
                    cast(BinaryIO, _Stoppable(stream, stop)),
                    workspace,
                    commit=commit,
                    budget=self._disk_budget,
                )

        async def ask(token: str) -> None:
            work = asyncio.ensure_future(asyncio.to_thread(unpack, token))
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                # The run is cancelled. Its workspace is removed next, and the thread must
                # have ended by then: tarfile makes a folder again as it writes a file.
                stop.set()
                while not work.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait([work])
                if not work.cancelled():
                    work.exception()  # seen, so that asyncio does not report it
                raise

        try:
            # A place is waited for before the token is asked for, and held to the end.
            async with self._downloads:
                # Each download under way may come to `disk_budget`, this one too, and the
                # reserve stays free beyond that. Checked before the token is asked for. The
                # count includes a download still in its own check, which errs towards refusing,
                # and leaves out one that has finished, whose files `disk_free` already sees.
                self._downloading += 1
                try:
                    free = await asyncio.to_thread(self._disk_free, self._workspaces)
                    if free < self._downloading * self._disk_budget + DISK_RESERVE:
                        raise FetchFailed(SHORT_OF_DISK)
                    await accounts.with_installation_token(ask)
                finally:
                    self._downloading -= 1
        except TarballError as error:
            raise FetchFailed(error.reason) from None
        except InstallationGone:
            raise FetchFailed(GONE.format(repository=repository)) from None
        except (GitHubError, AccountsError) as error:
            LOG.warning("the download for run %s failed (%s)", run_id, type(error).__name__)
            raise FetchFailed(NOT_SENT.format(sha7=sha7)) from None
        except OSError as error:
            # Members that clash on disk, such as a file over a folder, or a full disk.
            LOG.warning("the unpacking for run %s failed (%s)", run_id, type(error).__name__)
            raise FetchFailed(UNREADABLE.format(sha7=sha7)) from None

    async def _apply_settings(self) -> Effective:
        """Give the queue and the day the limits Settings holds now, and return all of them.
        The queue reconsiders the runs waiting at once; the day's ceiling covers runs under
        way."""
        found = await sync_to_async(load)(self._base)
        self.queue.limits = found.limits()
        if self._day is not None:
            self._day.ceiling_usd = float(found.day_ceiling_usd)
        return found

    def _check(
        self, fields: Mapping[str, Any], *, found: tuple[Manifest, Brief] | None = None
    ) -> _Checked:
        """Check what a request names, reading the shipped personas, the model's script when
        it is fake, and the manifest and the brief in the run's workspace. A run of a
        repository on GitHub gives them as `found`, and has no workspace to read yet."""
        ids: list[str] = fields["personas"]
        most = self.queue.limits.personas_per_run
        if len(ids) > most:
            raise Refused(f"a run may have at most {most} personas, not {len(ids)}")
        twice = sorted(persona for persona, count in Counter(ids).items() if count > 1)
        if twice:
            raise Refused(f"{twice[0]} is named twice in personas")
        model: str = fields["model"]
        script = model.removeprefix("fake:")
        if model.startswith("fake:") and script and not _is_absolute_path(script):
            raise Refused(
                "model's fake: script must be given as an absolute path, since the orchestrator "
                "does not run in the command line's folder"
            )
        devices = load_devices()
        try:
            chosen = select(load_personas(devices), ids)
            model_from_spec(model)
        except (PersonaError, ModelSpecError) as error:
            raise Refused(str(error)) from None
        if (
            fields["mode"] == Run.Mode.FULL
            and not model.startswith("fake:")
            and not self._has_key()
        ):
            raise Refused(NO_KEY)
        if found is None:
            manifest, brief = self._read_workspace(fields)
        else:
            manifest, brief = found
        return _Checked(
            app_name=manifest.name,
            brief=brief.name,
            devices={persona.id: devices[persona.device].name for persona in chosen},
        )

    def _read_workspace(self, fields: Mapping[str, Any]) -> tuple[Manifest, Brief]:
        workspace = self._workspaces / fields["run_id"]
        try:
            info = workspace.lstat()
        except FileNotFoundError:
            raise Refused(
                f"the workspace for {fields['run_id']} is missing; the command line copies the "
                "folder there before it starts a run"
            ) from None
        if not stat.S_ISDIR(info.st_mode):
            raise Refused(f"the workspace for {fields['run_id']} is not a folder")
        try:
            manifest = load_manifest(workspace)
            return manifest, load_brief(workspace, manifest, fields["brief"])
        except ManifestError as error:
            raise Refused(str(error)) from None

    async def status(self, run_id: str) -> dict[str, Any]:
        """The run's state and why, each persona's status and why, what it has spent, to the
        cent, its place while it is queued, and whether its findings were merged."""
        found = await sync_to_async(_status_of)(run_id)
        if found["state"] == Run.State.QUEUED:
            found["place"] = self.queue.place(run_id)
        return found

    async def cancel(self, run_id: str) -> dict[str, Any]:
        """Take a queued run off the queue and mark it cancelled, or ask a started one to
        stop, which `execute` records. A run that is over is left as it is. Returns the run's
        state as it stands."""
        cancelled, _ = await self._cancel(run_id)
        return cancelled

    async def _cancel(self, run_id: str) -> tuple[dict[str, Any], bool]:
        """`cancel`, and whether this call is the one that stopped the run: it took the run
        off the queue, or asked it to stop when nothing had asked before and before it ended."""
        if self.queue.cancel(run_id):
            await sync_to_async(_cancel_queued)(run_id)
            await asyncio.to_thread(remove_workspace, self._workspaces, run_id)
            LOG.info("run %s was cancelled while it was queued", run_id)
            return {"run_id": run_id, "state": Run.State.CANCELLED}, True
        state = await sync_to_async(_state_of)(run_id)
        asked = False
        if state not in Run.OVER:
            # Started, or taken from the queue a moment ago and about to start, when the
            # event set here is the one the run is given. Nothing is awaited between reading
            # the event and setting it, so of calls at the same moment only one asks.
            made = run_id not in self._cancels
            event = self._cancels.setdefault(run_id, asyncio.Event())
            asked = not event.is_set()
            event.set()
            LOG.info("run %s was asked to stop", run_id)
            if made:
                # The state read may be older than the event: a run that started and ended in
                # between has already forgotten its events, and none is left for this one.
                try:
                    state = await sync_to_async(_state_of)(run_id)
                except Run.DoesNotExist:  # a refused start took its row away
                    state = Run.State.QUEUED
                    asked = False
                    self._cancels.pop(run_id, None)
                if state in Run.OVER:
                    asked = False
                    self._cancels.pop(run_id, None)
        return {"run_id": run_id, "state": state}, asked

    def _stopping(self, run_id: str) -> bool:
        """Whether something has asked the run to stop and it has not yet ended."""
        event = self._cancels.get(run_id)
        return event is not None and event.is_set()

    async def kept_days(self, by: int) -> dict[str, int]:
        """The days Footfall keeps a run, as Settings or else the environment says, for the
        Runs page of the allowed person `by`."""
        await sync_to_async(_viewer)(by)
        found = await sync_to_async(load)(self._base)
        return {"days": found.retention_days}

    async def run_page(self, by: int, run_id: str, within: list[str] | None) -> dict[str, object]:
        """What the run's page shows the person `by`, when they may see the run. Its place in
        the queue, and whether it is stopping, are read first, and count only if the run's row
        then says it is queued, or not over."""
        await self.lapse(self._clock())
        place = self.queue.place(run_id)
        stopping = self._stopping(run_id)
        return await sync_to_async(_run_page)(by, run_id, place, stopping, within, self._clock())

    async def stop(self, by: int, run_id: str, within: list[str] | None) -> dict[str, Any]:
        """Stop a run for the person `by`, as `cancel` does, when they may see it and started
        it or are an admin. The stop is recorded in the audit log when this call took the run
        off the queue or was the first to ask it to stop. One that is over, that ended on its
        own meanwhile, or that something had already asked to stop, records nothing. Returns
        the run's state as it stands."""
        person, run = await sync_to_async(_stoppable)(by, run_id, within)
        try:
            stopped, asked = await self._cancel(run_id)
        except Run.DoesNotExist:  # swept since it was read
            raise Refused(NO_SUCH_RUN.format(run_id=run_id)) from None
        if asked:
            source = _source_of(run)
            await sync_to_async(audit.record)(
                AuditEvent.Action.RUN_STOPPED,
                at=self._clock(),
                person_id=by,
                login=person.login,
                detail=_run_detail(source, run_id),
            )
        return stopped

    async def lapse(self, now: datetime) -> int:
        """Cancel every run awaiting approval that was made a day or more before `now`, with
        the reason that nobody approved it, and return how many. Each is taken from the queue
        first, with one synchronous call, so that an approval or a drop at the same moment and
        this decide it between them: the one that takes the run records its entry, and the
        other finds it gone. A lapse has no person against it."""
        cutoff = now - approval.WAITS
        overdue = await sync_to_async(_overdue)(cutoff)
        lapsed = 0
        for run_id in overdue:
            slots = self.queue.take_awaiting(run_id)
            if slots is None:
                continue
            try:
                await sync_to_async(_cancel_queued)(run_id, approval.UNAPPROVED)
            except DatabaseError as error:
                self._hold_again(run_id, slots, "lapse", error)
                continue
            run = await Run.objects.aget(id=run_id)
            await sync_to_async(audit.record)(
                AuditEvent.Action.RUN_LAPSED,
                at=now,
                person_id=None,
                login="",
                detail=_run_detail(_source_of(run), run_id, run.token_name, client=run.client_name),
            )
            LOG.info("run %s lapsed: nobody approved it", run_id)
            lapsed += 1
        return lapsed

    def _hold_again(self, run_id: str, slots: int, what: str, error: Exception) -> None:
        """Hold a run awaiting approval again after its row could not be updated, so that it can
        still be answered, stopped, and lapsed. The error is logged by its class alone."""
        self.queue.hold_again(run_id, slots)
        LOG.error(
            "could not record the %s of run %s (%s); it is held again",
            what,
            run_id,
            type(error).__name__,
        )

    async def _answerable(self, fields: Mapping[str, Any]) -> tuple[Person, Run]:
        """The person and the run an approval or a drop is for, after the overdue runs lapse,
        or Refused: no such run, not theirs to answer, or not awaiting approval."""
        await self.lapse(self._clock())
        return await sync_to_async(_answerer)(
            fields["by"], fields["run_id"], fields["within"], fields["through"]
        )

    async def approve(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Approve a run awaiting approval, for the person who started it. The approval is
        recorded either way. A run whose person's or instance's daily ceiling has been reached
        since fails at once with that ceiling's reason, and never enters the queue. Otherwise it
        joins the back of the queue."""
        person, run = await self._answerable(fields)
        run_id = run.id
        reason = await self._reached(person.github_id)
        slots = self.queue.take_awaiting(run_id)
        if slots is None:
            raise Refused(approval.NOT_AWAITING)
        # Only the row's update is awaited between the take and the requeue. A stop in that
        # moment finds the run off the queue and asks it to stop, and it ends as stopped.
        try:
            if reason is None:
                await sync_to_async(_set_state)(run_id, Run.State.QUEUED, "")
            else:
                await sync_to_async(fail_queued)(run_id, reason)
        except DatabaseError as error:
            self._hold_again(run_id, slots, "approval", error)
            raise
        if reason is None:
            place = self.queue.requeue(run_id, slots)
            state = Run.State.QUEUED
        else:
            place = 0
            state = Run.State.FAILED
        await self._record_answer(AuditEvent.Action.RUN_APPROVED, person, run, fields["through"])
        LOG.info("run %s was approved", run_id)
        return {"run_id": run_id, "state": state.value, "place": place}

    async def drop(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Decline a run awaiting approval, for the person who started it: it is cancelled
        with the reason that it was declined."""
        person, run = await self._answerable(fields)
        slots = self.queue.take_awaiting(run.id)
        if slots is None:
            raise Refused(approval.NOT_AWAITING)
        try:
            await sync_to_async(_cancel_queued)(run.id, approval.DECLINED)
        except DatabaseError as error:
            self._hold_again(run.id, slots, "drop", error)
            raise
        await self._record_answer(AuditEvent.Action.RUN_DECLINED, person, run, fields["through"])
        LOG.info("run %s was declined", run.id)
        return {"run_id": run.id, "state": Run.State.CANCELLED.value}

    async def _record_answer(
        self, action: AuditEvent.Action, person: Person, run: Run, through: str | None
    ) -> None:
        how = ", on its page" if through is None else f", through {through}"
        await sync_to_async(audit.record)(
            action,
            at=self._clock(),
            person_id=person.github_id,
            login=person.login,
            detail=_run_detail(_source_of(run), run.id, run.token_name, how, run.client_name),
        )

    async def screenshot(
        self, by: int, run_id: str, path: str, within: list[str] | None
    ) -> dict[str, str]:
        """The screenshot at `path` of the run, in base64, for the person `by`, or Refused.
        Whether they may see the run and whether a finding lists the path are read on the
        thread every database call shares. The file, up to 4 MiB, is read and encoded in a
        thread of its own, so that it never holds up a run's saves."""
        run = await sync_to_async(_listed_screenshot)(by, run_id, path, within)
        return await asyncio.to_thread(_encoded_screenshot, self._results / run.id, run_id, path)

    async def _start(self, run_id: str) -> None:
        """Run a run the queue has started. `execute` records its own failures; if it raises
        anyway, the run is failed with the error's class alone, and the error raised again,
        so that the queue frees its slots."""
        cancelled = self._cancels.setdefault(run_id, asyncio.Event())
        try:
            await self._execute(run_id, cancelled)
        except Exception as error:
            log_failure(run_id, error)
            await self._fail(run_id, type(error).__name__)
            raise
        finally:
            self._cancels.pop(run_id, None)

    async def _refuse_queued(self, run_id: str, why: str) -> None:
        """Fail a queued run the queue can never start, and delete its workspace."""
        await sync_to_async(fail_queued)(run_id, why)
        await asyncio.to_thread(remove_workspace, self._workspaces, run_id)

    async def _fail(self, run_id: str, why: str) -> None:
        try:
            await sync_to_async(_fail_row)(run_id, why)
        except DatabaseError as error:
            LOG.error("could not record that run %s failed (%s)", run_id, type(error).__name__)
        await asyncio.to_thread(remove_workspace, self._workspaces, run_id)


def _run_detail(source: str, run_id: str, token: str = "", how: str = "", client: str = "") -> str:
    """An audit entry's detail for a run: where its files came from, then its id, so that two
    runs of one commit can be told apart, then the agent token or the OAuth client that started
    it, if one did, then `how`, which says how the entry came about. The id, the token, the
    client, and `how` are never what the log's limit cuts: a source too long to fit with them
    is cut with an ellipsis."""
    named = f", run {run_id}"
    if token:
        named += f", with the token {token}"
    if client:
        named += f", with the client {client}"
    named += how
    room = audit.DETAIL_MOST - len(named)
    if len(source) > room:
        source = source[: room - 3] + "..."
    return source + named


def _admin(by: int) -> Person:
    """The allowed admin `by`, or Refused. Called inside the transaction of the work, so that
    an admin who loses their access meanwhile cannot finish it."""
    admin = Person.objects.filter(github_id=by, allowed=True, admin=True).first()
    if admin is None:
        raise Refused(NOT_AN_ADMIN)
    return admin


def _viewer(by: int) -> Person:
    """The allowed person `by`, or Refused."""
    try:
        return viewer(by)
    except NotAllowed:
        raise Refused(NO_ACCESS) from None


def _visible(by: int, run_id: str, within: list[str] | None = None) -> tuple[Person, Run]:
    """The person `by` and the run, when they may see it, or Refused. A token's `within`
    narrows what a person sees to the repositories it reaches, and a run outside it is
    refused as a run that is not there. An empty `within` reaches nothing, and None is no
    limit."""
    person = _viewer(by)
    try:
        run = visible_run(person, run_id)
    except Run.DoesNotExist:
        raise Refused(NO_SUCH_RUN.format(run_id=run_id)) from None
    if within is not None and run.repository.lower() not in {one.lower() for one in within}:
        raise Refused(NO_SUCH_RUN.format(run_id=run_id))
    return person, run


def _visible_run(by: int, run_id: str, within: list[str] | None) -> None:
    """Refused unless the person `by` may see the run and `within` allows it."""
    with transaction.atomic():
        _visible(by, run_id, within)


def _readable_names(by: int, within: list[str] | None) -> list[str]:
    """The names of the repositories the person `by` can read, limited to `within` when it is
    a list, sorted without regard to case."""
    with transaction.atomic():
        person = _viewer(by)
        names = Readable.objects.filter(person=person).values_list("repository", flat=True)
        allowed = None if within is None else {one.lower() for one in within}
        return sorted(
            (name for name in names if allowed is None or name.lower() in allowed), key=str.lower
        )


def _probe(github: GitHub, token: str, names: list[str]) -> dict[str, bool | None]:
    """Ask GitHub whether each repository has a manifest, eight at a time, and stop waiting
    after `APPS_WAIT` seconds. A repository with no answer by then, or with an error, is None.
    Blocking, for `asyncio.to_thread`."""
    pool = ThreadPoolExecutor(max_workers=APPS_AT_ONCE)
    futures = {name: pool.submit(github.has_file, token, name, "footfall.toml") for name in names}
    wait_for_futures(futures.values(), timeout=APPS_WAIT)
    pool.shutdown(wait=False, cancel_futures=True)
    # A request that never started was cancelled by the shutdown, and one still running is not
    # done. Neither has an answer.
    return {
        name: future.result()
        if future.done() and not future.cancelled() and future.exception() is None
        else None
        for name, future in futures.items()
    }


def _source_of(run: Run) -> str:
    """Where a run's files came from, as an audit entry says it."""
    return f"{run.repository} at {run.commit[:7]}" if run.repository else run.app_name


def _overdue(cutoff: datetime) -> list[str]:
    """The runs awaiting approval that were made at or before `cutoff`, oldest first."""
    return list(
        Run.objects.filter(state=Run.State.AWAITING_APPROVAL, created_at__lte=cutoff)
        .order_by("created_at", "id")
        .values_list("id", flat=True)
    )


def _set_state(run_id: str, state: Run.State, reason: str) -> None:
    """Move a run that still awaits approval to `state`."""
    Run.objects.filter(id=run_id, state=Run.State.AWAITING_APPROVAL).update(
        state=state, reason=reason
    )


def _answerer(
    by: int, run_id: str, within: list[str] | None, through: str | None = None
) -> tuple[Person, Run]:
    """The person `by` and the run, when they may answer it, or Refused: there is no such
    run for them, it is not theirs to answer, a client answers a run that an agent token
    started, which only its page answers, or it is not awaiting approval."""
    with transaction.atomic():
        person, run = _visible(by, run_id, within)
        if run.started_by != person.github_id:
            raise Refused(approval.NOT_YOURS_TO_APPROVE)
        if through is not None and run.token_name:
            raise Refused(approval.ON_ITS_PAGE)
        if run.state != Run.State.AWAITING_APPROVAL:
            raise Refused(approval.NOT_AWAITING)
    return person, run


def _stoppable(by: int, run_id: str, within: list[str] | None) -> tuple[Person, Run]:
    """The person `by` and the run, when they may see it and may stop it, or Refused."""
    with transaction.atomic():
        person, run = _visible(by, run_id, within)
        if not may_stop(person, run):
            raise Refused(NOT_YOURS)
    return person, run


def _listed_screenshot(by: int, run_id: str, path: str, within: list[str] | None) -> Run:
    """The run, when the person `by` may see it and one of its findings lists `path`, or
    Refused. The findings are read after the transaction that finds the run."""
    with transaction.atomic():
        _, run = _visible(by, run_id, within)
    try:
        check_listed(run, path)
    except NoSuchScreenshot:
        raise Refused(NO_SUCH_SCREENSHOT.format(run_id=run_id)) from None
    return run


def _encoded_screenshot(folder: Path, run_id: str, path: str) -> dict[str, str]:
    """The screenshot at `path` in the run's folder, in base64, or Refused. It reads only the
    disk, for `asyncio.to_thread`."""
    try:
        data = read_screenshot(folder, path)
    except NoSuchScreenshot:
        raise Refused(NO_SUCH_SCREENSHOT.format(run_id=run_id)) from None
    return {"jpeg": base64.b64encode(data).decode("ascii")}


def _run_page(
    by: int,
    run_id: str,
    place: int | None,
    stopping: bool,
    within: list[str] | None,
    now: datetime,
) -> dict[str, object]:
    """The run's page for the person `by`, read as one snapshot, or Refused. The personas'
    files are read before the snapshot is opened."""
    personas = load_personas(load_devices())
    with transaction.atomic():
        person, run = _visible(by, run_id, within)
        # Only the person who started a run awaiting approval answers it, and only they are
        # told what they have spent today.
        approves = run.state == Run.State.AWAITING_APPROVAL and run.started_by == person.github_id
        return page_of(
            run,
            place=place,
            may_stop=may_stop(person, run),
            stopping=stopping,
            personas=personas,
            may_approve=approves,
            spent_today=spent_by(person.github_id, _start_of_day(now)) if approves else None,
        )


def _counts(model: type[Finding] | type[RunPersona], runs: list[str]) -> dict[str, int]:
    """How many rows of `model` each of `runs` has, by the run's id. A run with none is
    left out."""
    counted = model.objects.filter(run_id__in=runs).order_by().values("run_id")
    return dict(counted.annotate(rows=Count("id")).values_list("run_id", "rows"))


def _runs_for(by: int) -> list[dict[str, Any]]:
    """The 50 newest runs the person `by` may see, newest first, each with the login of the
    person who started it, or empty for a run nobody started or someone Footfall no longer
    knows, and its counts of findings and testers. The counts ask about only the runs listed,
    so the list costs the same however many runs the person may see."""
    with transaction.atomic():
        person = _viewer(by)
        rows = list(visible_runs(person).order_by("-created_at", "-id")[:RUNS_LISTED])
        listed = [run.id for run in rows]
        findings = _counts(Finding, listed)
        testers = _counts(RunPersona, listed)
        starters = {run.started_by for run in rows if run.started_by is not None}
        logins = dict(
            Person.objects.filter(github_id__in=starters).values_list("github_id", "login")
        )
    return [
        {
            "id": run.id,
            "state": run.state,
            "mode": run.mode,
            "app_name": run.app_name,
            "repository": run.repository,
            "ref": run.ref,
            "commit": run.commit,
            "started_by_login": "" if run.started_by is None else logins.get(run.started_by, ""),
            "created_at": when(run.created_at),
            "finished_at": when(run.finished_at),
            "findings": findings.get(run.id, 0),
            "testers": testers.get(run.id, 0),
            "token_name": run.token_name,
            "client_name": run.client_name,
        }
        for run in rows
    ]


def _text_of(value: object, name: str = "") -> str:
    """A value as Settings shows it: an amount with two decimals, a list with commas, and the
    allowed clients one host on each line."""
    match value:
        case Decimal():
            return f"{value:.2f}"
        case tuple() | list() if name == "allowed_clients":
            return "\n".join(value)
        case tuple() | list():
            return ", ".join(value)
    return str(value)


def _effective_ceiling(own: Decimal | None) -> Decimal:
    return PERSON_DAY_CEILING_USD if own is None else own


def _audit_page(by: int, before: int | None) -> dict[str, Any]:
    """The 50 newest entries of the audit log, or the 50 before the entry `before`."""
    with transaction.atomic():
        _admin(by)
        entries = AuditEvent.objects.order_by("-id")
        if before is not None:
            entries = entries.filter(id__lt=before)
        found = list(entries[: _AUDIT_PAGE + 1])
    return {
        "entries": [
            {
                "id": entry.id,
                "at": entry.at.astimezone(UTC).isoformat(),
                "action": entry.action,
                "login": entry.login,
                "detail": entry.detail,
            }
            for entry in found[:_AUDIT_PAGE]
        ],
        "more": len(found) > _AUDIT_PAGE,
    }


def _filled(fields: Mapping[str, Any], found: Effective) -> dict[str, Any]:
    """The request with what it left to the instance filled in: a null model, a null cost
    ceiling, and no personas, which take the default personas, cut to the most a run may
    have."""
    filled = dict(fields)
    if filled["model"] is None:
        filled["model"] = found.model
    if filled["cost_ceiling_usd"] is None:
        filled["cost_ceiling_usd"] = float(found.run_ceiling_usd)
    if not filled["personas"]:
        filled["personas"] = list(found.default_personas[: found.personas_per_run])
        if not filled["personas"]:
            raise Refused("This instance has no default personas, and the run names none.")
    return filled


def _make(
    fields: Mapping[str, Any],
    checked: _Checked,
    max_actions: int,
    *,
    started_by: int | None = None,
    repository: str = "",
    ref: str = "",
    commit: str = "",
    token_name: str = "",
    client_name: str = "",
    request_key: str = "",
    allowance: Decimal | None = None,
    awaiting: bool = False,
    made_at: datetime | None = None,
) -> None:
    """Make the run's rows. Raises `_KeyTaken` when the person has a run with the request key
    already, which the database's constraint catches however the calls interleave. A run that
    waits for approval is made then, by `made_at`, the orchestrator's clock, which the day it
    may wait runs from."""
    run_id = fields["run_id"]
    try:
        with transaction.atomic():
            if Run.objects.filter(id=run_id).exists():
                raise Refused(f"run {run_id} already exists")
            row = Run.objects.create(
                id=run_id,
                mode=fields["mode"],
                app_name=checked.app_name,
                source=fields["source"],
                brief=checked.brief,
                focus=fields["focus"],
                model=fields["model"],
                persona_ids=list(fields["personas"]),
                cost_ceiling_usd=Decimal(str(fields["cost_ceiling_usd"])),
                max_actions=max_actions,
                started_by=started_by,
                repository=repository,
                ref=ref,
                commit=commit,
                token_name=token_name,
                client_name=client_name,
                request_key=request_key,
                allowance_usd=allowance,
                state=Run.State.AWAITING_APPROVAL if awaiting else Run.State.QUEUED,
            )
            if awaiting and made_at is not None:
                # `created_at` is set as the row is made, so it is set again by the clock.
                Run.objects.filter(id=run_id).update(created_at=made_at)
            if row.mode == Run.Mode.FULL:
                for persona, device in checked.devices.items():
                    RunPersona.objects.create(run=row, persona=persona, device=device)
    except IntegrityError:
        if (
            request_key
            and Run.objects.filter(started_by=started_by, request_key=request_key).exists()
        ):
            raise _KeyTaken from None
        raise  # pragma: no cover  # nothing else here breaks a constraint


def _allowance_limit(starter: str, asked: str | None, cap: Decimal) -> Decimal | None:
    """What a start is judged against: the lower of the allowance it sent and the cap, none
    when no token and no client started it, and nothing when a token or a client sent no
    allowance, so that a fault in the web process makes runs wait and never spend."""
    if not starter:
        return None
    if asked is None:
        return Decimal("0.00")
    amount = allowance_of(asked, Decimal(MOST_DOLLARS))
    return min(cap, amount if amount is not None else Decimal("0.00"))


def _changed_since(
    run: Run, fields: Mapping[str, Any], resolved: Resolved, brief: str
) -> str | None:
    """Why a start with `run`'s request key does not ask for `run` again, or None when it
    does. Personas and a model it leaves to the instance match whatever `run` took; a
    branch or tag that now names another commit is refused with both commits."""
    same = (
        resolved.ref == run.ref
        and (resolved.ref != "" or resolved.commit == run.commit)
        and fields["mode"] == run.mode
        and brief == run.brief
        and (fields["focus"] or None) == (run.focus or None)
        and (not fields["personas"] or list(fields["personas"]) == run.persona_ids)
        and (fields["model"] is None or fields["model"] == run.model)
    )
    if not same:
        return _KEY_ASKED_OTHERWISE.format(run_id=run.id)
    if resolved.commit != run.commit:
        return _KEY_OVERTAKEN.format(
            ref=resolved.ref, now=resolved.commit[:7], run_id=run.id, then=run.commit[:7]
        )
    return None


def _start_answer(run: Run, place: int, *, fresh: bool) -> dict[str, Any]:
    """What a start says of its run: its id, its state, and its place, which is 0 for a run
    that waits for approval (the tool's answer leaves it out). That one says too what it waits
    on and when it lapses. A run just made is queued or awaiting approval, however quickly it
    has since begun. A retried start finds the run as it is now, and says its state, with its
    reason once it has one."""
    waiting = run.state == Run.State.AWAITING_APPROVAL
    state = run.state if not fresh else (run.state if waiting else Run.State.QUEUED)
    answer: dict[str, Any] = {"run_id": run.id, "state": str(state), "place": place}
    if not fresh and run.reason and not waiting:
        answer["reason"] = run.reason
    if waiting:
        answer["estimate_usd"] = f"{approval.estimate(run.mode, len(run.persona_ids)):.2f}"
        answer["allowance_usd"] = f"{run.allowance_usd or Decimal(0):.2f}"
        answer["lapses_at"] = approval.lapses_at(run.created_at).isoformat()
    return answer


def _unmake(run_id: str) -> None:
    Run.objects.filter(id=run_id).delete()  # its personas' rows with it


def _status_of(run_id: str) -> dict[str, Any]:
    with transaction.atomic():
        run = Run.objects.get(id=run_id)
        usd = Charge.objects.filter(run=run).values_list("usd", flat=True)
        spent = sum(usd, Decimal(0))
        personas = [
            {"persona": persona.persona, "status": persona.status, "reason": persona.reason}
            for persona in RunPersona.objects.filter(run=run).order_by("pk")
        ]
    return {
        "run_id": run.id,
        "state": run.state,
        "reason": run.reason,
        "mode": run.mode,
        "place": None,
        "merge_status": run.merge_status,
        "cost_usd": float(spent.quantize(Decimal("0.01"))),
        "personas": personas,
    }


def _state_of(run_id: str) -> str:
    return Run.objects.only("state").get(id=run_id).state


def _newest() -> list[dict[str, Any]]:
    rows = Run.objects.order_by("-created_at", "-id")[:RUNS_LISTED]
    return [
        {
            "id": run.id,
            "state": run.state,
            "mode": run.mode,
            "app_name": run.app_name,
            "created_at": when(run.created_at),
            "finished_at": when(run.finished_at),
        }
        for run in rows
    ]


def _cancel_queued(run_id: str, why: str = CANCELLED) -> None:
    """Cancel a run that was queued or awaiting approval, with `why`, once its slot in the
    queue is taken."""
    with transaction.atomic():
        Run.objects.filter(
            id=run_id, state__in=(Run.State.QUEUED, Run.State.AWAITING_APPROVAL)
        ).update(state=Run.State.CANCELLED, reason=why, finished_at=timezone.now())
        end_persona_rows(run_id, why)


def _fail_row(run_id: str, why: str) -> None:
    with transaction.atomic():
        Run.objects.filter(id=run_id).exclude(state__in=Run.OVER).update(
            state=Run.State.FAILED, reason=why, finished_at=timezone.now()
        )
        end_persona_rows(run_id, FAILED_FIRST)


# ---------------------------------------------------------------- the socket


def _failure(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error[:_MAX_ERROR]}


def _log_unexpected(op: str, error: BaseException) -> None:
    """Log an error no operation expected: its class and the frames it passed through, never
    its message, which can quote what a run saved."""
    LOG.error(
        "the orchestrator failed unexpectedly during %s with %s\n%s",
        op,
        type(error).__name__,
        "".join(traceback.format_tb(error.__traceback__)),
    )


async def _discard_line(reader: asyncio.StreamReader) -> None:
    """Read and drop the rest of an over-long request, so that the client can read the reply."""
    remaining = _DISCARD_LIMIT
    with contextlib.suppress(TimeoutError, OSError):
        async with asyncio.timeout(_READ_TIMEOUT):
            while remaining > 0:
                chunk = await reader.read(min(remaining, MAX_REQUEST))
                if not chunk or b"\n" in chunk:
                    return
                remaining -= len(chunk)


async def _reply(
    orchestrator: Orchestrator, reader: asyncio.StreamReader, uid: int, allowed: frozenset[str]
) -> dict[str, Any]:
    try:
        async with asyncio.timeout(_READ_TIMEOUT):
            line = await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        await _discard_line(reader)
        return _failure("request is larger than 64 KiB")
    except asyncio.IncompleteReadError:
        return _failure("request must end with a newline")
    except TimeoutError:
        return _failure("request did not arrive in time")
    try:
        op, fields = _parse(line, uid, allowed)
    except Refused as refused:
        return _failure(str(refused))
    try:
        result = await orchestrator.answer(op, fields)
    except (Refused, AccountsError) as refused:
        return _failure(str(refused))
    except Run.DoesNotExist:
        return _failure(f"there is no run {fields['run_id']}")
    except DatabaseError as error:
        # The class alone: a database's message can quote the row.
        LOG.error("the run database failed during %s (%s)", op, type(error).__name__)
        return _failure(f"the run database failed ({type(error).__name__})")
    except Exception as error:  # noqa: BLE001  # any kind, logged by class and frames
        _log_unexpected(op, error)
        return _failure("the orchestrator failed unexpectedly")
    return {"ok": True, "result": result}


async def _handle(
    orchestrator: Orchestrator,
    callers: Mapping[int, frozenset[str]],
    gate: asyncio.Semaphore,
    handlers: set[asyncio.Task[Any]],
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    task = asyncio.current_task()
    if task is not None:
        handlers.add(task)
    try:
        # The refusal is made inside the gate, so a flood of refused callers stays bounded.
        async with gate:
            uid = peer_uid(writer.get_extra_info("socket"))
            if uid is None:
                LOG.warning("refused a connection from an unknown user")
                reply = _failure("this socket does not answer an unknown user")
            elif uid not in callers:
                LOG.warning("refused a connection from user %d", uid)
                reply = _failure(f"this socket does not answer user {uid}")
            else:
                reply = await _reply(orchestrator, reader, uid, callers[uid])
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
    except ConnectionError:
        pass  # the client went away; there is nobody to tell
    finally:
        if task is not None:
            handlers.discard(task)
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()


def _bind(path: Path, group: int | None = None) -> socket.socket:
    """Bind a Unix socket at `path` with mode 0600, replacing a stale socket but nothing else,
    in a folder of mode 0700 when the folder has to be made.

    With `group`, the socket is given to that group before it is opened to it, as mode 0660,
    and a folder that had to be made is given to the group as mode 0750."""
    try:
        path.parent.mkdir(mode=_FOLDER_MODE)  # private from the moment it exists
    except FileExistsError:
        pass
    else:
        if group is not None:
            os.chown(path.parent, -1, group, follow_symlinks=False)
            path.parent.chmod(_SHARED_FOLDER_MODE)
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise FileExistsError(f"{path} exists and is not a socket")
        path.unlink()  # left by an orchestrator that did not shut down cleanly
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        # The mask sets the socket's mode from the moment it exists, with no window in between.
        previous = os.umask(0o777 & ~_SOCKET_MODE)
        try:
            sock.bind(str(path))
        finally:
            os.umask(previous)
        if group is not None:
            os.chown(path, -1, group, follow_symlinks=False)
            path.chmod(_SHARED_SOCKET_MODE)
        else:
            path.chmod(_SOCKET_MODE)
    except BaseException:
        sock.close()
        raise
    return sock


@contextlib.asynccontextmanager
async def listening(
    orchestrator: Orchestrator,
    socket_path: Path,
    *,
    callers: Mapping[int, frozenset[str]] | None = None,
    group: int | None = None,
) -> AsyncIterator[asyncio.Server]:
    """Answer requests on `socket_path` while the context lasts. The kernel says who is
    calling. A user not in `callers`, which maps each user to the ops it may ask for, is
    refused before its request is read. `callers` defaults to `default_callers()`. With `group`,
    the socket is shared with that group. On the way out it stops accepting, ends the requests
    still being answered, and removes its socket."""
    allowed = default_callers() if callers is None else dict(callers)
    sock = _bind(socket_path, group)
    inode = socket_path.lstat().st_ino
    gate = asyncio.Semaphore(MAX_CONNECTIONS)
    handlers: set[asyncio.Task[Any]] = set()
    try:
        server = await asyncio.start_unix_server(
            functools.partial(_handle, orchestrator, allowed, gate, handlers),
            sock=sock,
            limit=MAX_REQUEST,
        )
        try:
            yield server
        finally:
            server.close()
            for handler in list(handlers):
                handler.cancel()
            await asyncio.gather(*handlers, return_exceptions=True)
            await server.wait_closed()
    finally:
        sock.close()
        with contextlib.suppress(FileNotFoundError):
            if socket_path.lstat().st_ino == inode:
                socket_path.unlink()


async def serve(
    orchestrator: Orchestrator,
    socket_path: Path,
    *,
    callers: Mapping[int, frozenset[str]] | None = None,
    group: int | None = None,
) -> None:
    """Answer requests on `socket_path` until cancelled."""
    async with listening(orchestrator, socket_path, callers=callers, group=group):
        await asyncio.Event().wait()


# ---------------------------------------------------------------- the service


def _now() -> datetime:
    return datetime.now(UTC)


def _start_of_day(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(UTC).date(), time.min, tzinfo=UTC)


def _spent_on(now: datetime) -> float:
    start = _start_of_day(now)
    charges = Charge.objects.filter(at__gte=start, at__lt=start + timedelta(days=1))
    return float(sum(charges.values_list("usd", flat=True), Decimal(0)))


async def day_spend(ceiling_usd: float, *, clock: Callable[[], datetime] = _now) -> DaySpend:
    """The service's spend for the day, starting from what the run database's charges of the
    clock's UTC date add up to."""
    now = clock()
    spent = await sync_to_async(_spent_on)(now)
    return DaySpend(ceiling_usd, spent, clock=clock)


def spent_by(person_id: int, since: datetime) -> Decimal:
    """What the runs the person started and Footfall still keeps have been charged at or after
    `since`. The sweep keeps every run for at least a day, so this is all of a day's spend."""
    charges = Charge.objects.filter(run__started_by=person_id, at__gte=since)
    return sum(charges.values_list("usd", flat=True), Decimal(0))


def spent_this_month(person_id: int, now: datetime) -> Decimal:
    """What the runs the person started have been charged since the month of `now` began, in
    UTC: the sweep's total for the month plus the charges on the runs still kept."""
    start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    swept = MonthSpend.objects.filter(person=person_id, month=start.date())
    total = swept.values_list("usd", flat=True).first()
    return (total or Decimal(0)) + spent_by(person_id, start)


def _ceiling_of(run_id: str) -> tuple[int | None, Decimal]:
    """Who started the run, and their ceiling for a day: their own, else the instance's."""
    person = Run.objects.values_list("started_by", flat=True).get(id=run_id)
    if person is None:
        return None, PERSON_DAY_CEILING_USD
    return person, _person_ceiling(person)


def _person_ceiling(person_id: int) -> Decimal:
    """The person's ceiling for a day: their own, else the instance's."""
    own = (
        Person.objects.filter(github_id=person_id).values_list("day_ceiling_usd", flat=True).first()
    )
    return PERSON_DAY_CEILING_USD if own is None else own


class PersonSpends:
    """Each person's spend for the day, one `DaySpend` for all the runs they start.

    A person's is made when their first run starts after the orchestrator does, from what
    their runs have been charged today, and it takes their ceiling again as each run starts.
    """

    def __init__(self, *, clock: Callable[[], datetime] = _now) -> None:
        self._clock = clock
        self._spends: dict[int, DaySpend] = {}

    async def of(self, run_id: str) -> DaySpend | None:
        """The spend of whoever started the run, or None for a run nobody started: a run
        from the command line has no person's ceiling."""
        person, ceiling = await sync_to_async(_ceiling_of)(run_id)
        if person is None:
            return None
        return await self._of(person, ceiling)

    async def of_person(self, person_id: int) -> DaySpend:
        """The spend of the person, whether or not they have a run yet."""
        ceiling = await sync_to_async(_person_ceiling)(person_id)
        return await self._of(person_id, ceiling)

    async def _of(self, person: int, ceiling: Decimal) -> DaySpend:
        if person not in self._spends:
            spent = await sync_to_async(spent_by)(person, _start_of_day(self._clock()))
            # Another of their runs may have made it while this one read; keep that one.
            self._spends.setdefault(
                person,
                DaySpend(
                    float(ceiling),
                    float(spent),
                    name="this person's daily ceiling",
                    clock=self._clock,
                ),
            )
        spend = self._spends[person]
        spend.ceiling_usd = float(ceiling)
        return spend


async def _sweep_once(
    limits: Limits, results: Path, *, lapse: Callable[[datetime], Awaitable[int]]
) -> None:
    """Lapse the runs nobody approved, then
    sweep the old runs, keeping them for the days Settings says, else `limits` says, then
    prune the audit entries past their year, then delete the agent tokens past their expiry.
    Each step that fails is logged by its error's class and never stops the others; the next
    sweep tries again."""
    try:
        lapsed = await lapse(timezone.now())
    except DatabaseError as error:
        LOG.warning("the lapse failed (%s); the next one tries again", type(error).__name__)
    else:
        if lapsed:
            LOG.info("the lapse cancelled %d runs nobody approved", lapsed)
    try:
        found = await sync_to_async(load)(limits)
        deleted = await sweep(found.retention_days, results, timezone.now())
    except DatabaseError as error:
        LOG.warning("the sweep failed (%s); the next one tries again", type(error).__name__)
    else:
        if deleted:
            LOG.info("the sweep deleted %d old runs", deleted)
    try:
        pruned = await sync_to_async(prune)(timezone.now())
    except DatabaseError as error:
        LOG.warning("the audit prune failed (%s); the next one tries again", type(error).__name__)
    else:
        if pruned:
            LOG.info("the audit prune deleted %d old entries", pruned)
    try:
        dropped = await sync_to_async(drop_expired)(timezone.now())
    except DatabaseError as error:
        LOG.warning("the token sweep failed (%s); the next one tries again", type(error).__name__)
    else:
        if dropped:
            LOG.info("the token sweep deleted %d expired agent tokens", dropped)


async def _sweep_hourly(
    limits: Limits, results: Path, lapse: Callable[[datetime], Awaitable[int]]
) -> None:
    """Sweep once an hour, for as long as the service runs. A sweep that fails for any reason
    is logged by its class and frames, never its message, and tried again next hour: it must
    not stop the service and the runs under way."""
    while True:
        await asyncio.sleep(SWEEP_EVERY)
        await _sweep_guarded(limits, results, lapse)


async def _sweep_guarded(
    limits: Limits, results: Path, lapse: Callable[[datetime], Awaitable[int]]
) -> None:
    """One sweep that never raises: a failure for any reason is logged by its class and
    frames, never its message."""
    try:
        await _sweep_once(limits, results, lapse=lapse)
    except Exception as error:  # noqa: BLE001  # any kind, logged by class and frames
        LOG.warning(
            "the sweep failed (%s); the next one tries again\n%s",
            type(error).__name__,
            "".join(traceback.format_tb(error.__traceback__)),
        )


async def run_service(
    *,
    socket_path: Path,
    database: Path,
    environ: Mapping[str, str],
    runner: Runner,
    results: Path,
    workspaces: Path,
    proxy_container: str,
    keys: Path,
    github: GitHub | None = None,
    execute: Callable[..., Awaitable[None]] = execute,
    budget: Budget | None = None,
    clock: Callable[[], datetime] = _now,
    callers: Mapping[int, frozenset[str]] | None = None,
    socket_group: int | None = None,
    disk_budget: int = 8 * 1024**3,
) -> None:
    """Serve runs until cancelled.

    In order: open the run database, read the limits, start the day's spend from today's
    charges, fail the runs a restart left in progress, queue the queued ones again and delete
    every other workspace, sweep the old runs, then answer on `socket_path`, start runs as
    the queue allows, sweep once an hour, and check who may sign in a minute after the start,
    once an hour from then, and soon after a change on GitHub (see `footfall.orchestrator.checks`).
    A `socket_group` shares the socket with that group. `disk_budget`, in bytes, caps what a run
    of a repository on GitHub downloads and unpacks. Raises DatabaseOpenError when the
    database cannot be opened, and LimitsError for a limit it cannot use. Cancelled, it stops
    accepting, fails the runs under way, each of which stops its containers as it ends, stops
    the revocations under way and the access check's threads, and removes its socket.
    """
    try:
        await sync_to_async(db.setup)(database, "runs")
    except DatabaseError as error:
        raise DatabaseOpenError("the run database could not be opened") from error
    base = load_limits(environ)
    # Settings may change any of these; each start reads them again, and so does `change_settings`.
    effective_limits = (await sync_to_async(load)(base)).limits()
    day = await day_spend(effective_limits.day_ceiling_usd, clock=clock)

    # Here because `go` calls `execute`. A person's ceiling lowered in Settings applies from
    # their next run's start.
    people = PersonSpends(clock=clock)

    def api_key() -> str | None:
        found = anthropic_key.read(keys, environ)
        return found[0] if found else None

    async def go(run_id: str, cancelled: asyncio.Event) -> None:
        await execute(
            run_id,
            runner=runner,
            day=day,
            people=people.of,
            anthropic_key=api_key,
            cancelled=cancelled,
            results=results,
            workspaces=workspaces,
            budget=budget,
            proxy_container=proxy_container,
            fetch=orchestrator._fetch,
        )

    accounts = Accounts(github or GitHub(), keys)
    checks = CheckLoop(lambda fresh: accounts.check_open_sessions(fresh=fresh))
    deliveries = Deliveries(secret=accounts.webhook_secret, revoke=accounts.revoke, ask=checks.ask)
    orchestrator = Orchestrator(
        base,
        workspaces=workspaces,
        execute=go,
        day=day,
        has_key=lambda: anthropic_key.read(keys, environ) is not None,
        doctor=functools.partial(
            sandbox_checks, runner, workspaces, proxy_container=proxy_container
        ),
        accounts=accounts,
        deliveries=deliveries,
        keys=keys,
        environ=environ,
        clock=clock,
        people=people,
        disk_budget=disk_budget,
        results=results,
    )
    # As Settings has them now, not only the environment's.
    orchestrator.queue.limits = effective_limits
    await recover(orchestrator.queue, runner, workspaces)
    await _sweep_guarded(base, results, orchestrator.lapse)
    async with listening(orchestrator, socket_path, callers=callers, group=socket_group) as server:
        LOG.info("the orchestrator is serving %s", socket_path)
        background = [
            asyncio.create_task(orchestrator.queue.serve()),
            asyncio.create_task(_sweep_hourly(base, results, orchestrator.lapse)),
            asyncio.create_task(checks.run()),
        ]
        try:
            await asyncio.gather(*background)
        finally:
            server.close()  # no new requests, then no more runs
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await deliveries.finish()  # a revocation under way ends before its database closes
            accounts.close()
