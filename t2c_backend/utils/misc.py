import functools
import json
import re
import secrets
import string
import unicodedata
from calendar import timegm
from datetime import UTC, datetime, tzinfo
from inspect import isawaitable
from typing import Annotated
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tomlkit
from fastapi import Form, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError
from starlette.datastructures import UploadFile

from t2c_backend.core.db.session import get_session_context
from t2c_backend.schemas.v1.asset_pass import ResolvedRef
from t2c_backend.utils.enums import Gs1Standards, Scheme
from t2c_backend.utils.errors import BadRequestError


def get_frontend_url(request: Request) -> str:
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if value:
            parsed = urlparse(value)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
    return str(request.app.config.FRONTEND_URL)


async def maybe_coroutine(func, *args, **kwargs):
    value = func(*args, **kwargs)
    if isawaitable(value):
        return await value
    else:
        return value


def _is_submodule(parent: str, child: str) -> bool:
    return parent == child or child.startswith(parent + ".")


def get_project_meta(file):
    with open(file) as pyproject:
        file_contents = pyproject.read()

    return tomlkit.parse(file_contents)["project"]


async def json_or_text(response):
    text = await response.text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    return text


# Accepted range for Unix timestamps (seconds) coming from clients: 1900-01-01T00:00:00Z to
# 9998-12-31T23:59:59Z. Anything outside (e.g. milliseconds) is rejected with a 422 instead of
# overflowing datetime; the upper bound leaves room to shift the value into any timezone.
MIN_EPOCH_SECONDS = -2208988800
MAX_EPOCH_SECONDS = 253370764799
EpochSeconds = Annotated[int, Field(ge=MIN_EPOCH_SECONDS, le=MAX_EPOCH_SECONDS)]


def datetime_to_epoch(dt):
    return timegm(dt.utctimetuple())


def aware_utcnow():
    return datetime.now(UTC)


def datetime_from_epoch(ts):
    return datetime.fromtimestamp(ts, tz=UTC)


def parse_timezone(name: str | None) -> tzinfo:
    """Resolve an IANA timezone name (e.g. ``Asia/Kolkata``); ``None`` means UTC."""
    if not name:
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise BadRequestError(f"Invalid timezone '{name}'.") from None


def get_name_from_email(email: str) -> str | None:
    return (match := re.match(r"^[a-zA-Z]+", email.split("@")[0])) and match.group()


# Characters that render as nothing and would otherwise make two identical names look different:
INVISIBLE_CHARACTERS = (
    r"[\u00ad\u034f\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]"
)
_INVISIBLE_CHARACTERS_RE = re.compile(INVISIBLE_CHARACTERS)
_WHITESPACE_RE = re.compile(r"\s+")
_LIKE_WILDCARDS_RE = re.compile(r"([\\%_])")


def normalize_name(name: str) -> str:
    """
    Canonical form of a user supplied name.

    Applies NFKC (so fullwidth/compatibility characters and decomposed accents collapse onto
    their canonical form), drops zero-width characters, squashes every whitespace run into a
    single space and trims the ends. The result is what gets stored and what duplicate checks
    are compared on.
    """
    name = unicodedata.normalize("NFKC", name)
    name = _INVISIBLE_CHARACTERS_RE.sub("", name)
    return _WHITESPACE_RE.sub(" ", name).strip()


def escape_like(value: str) -> str:
    """
    Escape the LIKE/ILIKE pattern metacharacters in a value that should match exactly.

    `%` and `_` are wildcards, so an unescaped "Acme_Corp" would also match "Acme Corp".
    Postgres treats a backslash as the default escape character, which is what callers rely
    on since the repository's `__ilike` filter cannot pass an explicit ESCAPE clause.
    """
    return _LIKE_WILDCARDS_RE.sub(r"\\\1", value)


def r_getattr(obj, attr, *args):
    def _getattr(obj, attr):
        return getattr(obj, attr, *args)

    return functools.reduce(_getattr, [obj] + attr.split("."))


class DictContainer(dict):
    """
    A custom container for services that allows attribute-style access.
    """

    def __init__(self, package_type, session_based=False, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.package_type = package_type
        self.session_based = session_based

    def __getattr__(self, name):
        if self.session_based:
            session_id = get_session_context()
            if session_id not in self:
                raise AttributeError(f"'{session_id}' not found.")
            if name in self[session_id]:
                return self[session_id][name]
            raise AttributeError(f"{self.package_type} '{name}' not found in {session_id} session.")
        if name in self:
            return self[name]
        raise AttributeError(f"{self.package_type} '{name}' not found.")

    def __setattr__(self, name, value) -> None:
        if name == "package_type" or name == "session_based":
            # Avoid overwriting the package_type or session_based as a key in the dictionary
            super().__setattr__(name, value)
        else:
            self[name] = value

    def add_package(self, package_name, package, session_id):
        self[session_id] = {package_name: package, **self.get(session_id, {})}

    def remove_session(self, session_id):
        if self.session_based:
            self.pop(session_id, None)
            return
        raise AttributeError(":remove_session: not supported for this container")


def underscore(word: str) -> str:
    """
    Make an underscored, lowercase form from the expression in the string.

    Example::

        >>> underscore("DeviceType")
        'device_type'

    As a rule of thumb you can think of :func:`underscore` as the inverse of
    :func:`camelize`, though there are cases where that does not hold::

        >>> camelize(underscore("IOError"))
        'IoError'

    """
    word = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", word)
    word = re.sub(r"([a-z\d])([A-Z])", r"\1_\2", word)
    word = word.replace("-", "_")
    return word.lower()


def get_full_name(first_name, last_name):
    return f"{first_name} {last_name}".strip()


def gtin_check_digit(first13: str) -> int:
    """Mod-10, alternating weights 3/1 from the right."""
    total = 0
    for i, ch in enumerate(reversed(first13)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return (10 - (total % 10)) % 10


def is_valid_gtin(gtin: str) -> bool:
    # isascii() too: isdigit() also accepts characters like "²", which int() can't read.
    return (
        len(gtin) == 14
        and gtin.isascii()
        and gtin.isdigit()
        and int(gtin[-1]) == gtin_check_digit(gtin[:13])
    )


def gtin_has_company_prefix(gtin: str, company_prefix: str | None) -> bool:
    # In the 14-digit form the company prefix follows the first digit: GTIN-14 indicator,
    # GTIN-13 padding, or for GTIN-12 the padding "0" that turns the UPC prefix into the GS1
    # one. GTIN-8s ("00000" after the first digit) are assigned singly and have no prefix.
    if not company_prefix or gtin[1:6] == "00000":
        return True
    return gtin[1:].startswith(company_prefix)


# GS1: serial (AI 21) max 20; GIAI (AI 8004) max 30 including a company prefix of up to
# 12 digits, so 30 - 12 = 18.
def generate_pass_id() -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(18))


def parse_pairs(gs1_path: str) -> list[tuple[str, str]]:
    """'/01/x/21/y' -> [('01', 'x'), ('21', 'y')]. Path must be (AI, value) pairs."""
    segs = [s for s in gs1_path.strip("/").split("/") if s]
    if not segs or len(segs) % 2 != 0:
        raise BadRequestError("malformed GS1 Digital Link path")
    return [(segs[i], segs[i + 1]) for i in range(0, len(segs), 2)]


def interpret(gs1_path: str) -> ResolvedRef:
    """Turn a raw path into a scheme + the token to look up."""
    pairs = parse_pairs(gs1_path)
    ai_map = dict(pairs)  # AIs are unique within a valid DL URI
    primary_ai, primary_value = pairs[0]

    if primary_ai == "passport":
        return ResolvedRef(scheme=Scheme.PASSPORT, token=primary_value)

    if primary_ai == str(Gs1Standards.AI_GTIN):
        if not is_valid_gtin(primary_value):
            raise BadRequestError("invalid GTIN (length or check digit)")
        serial = ai_map.get(str(Gs1Standards.AI_SERIAL))
        if not serial:
            raise BadRequestError("GTIN asset requires a serial (AI 21)")
        if len(serial) > 20:
            raise BadRequestError("serial (AI 21) can't be longer than 20 characters")
        return ResolvedRef(scheme=Scheme.GTIN, token=serial, gtin=primary_value)

    if primary_ai == str(Gs1Standards.AI_GIAI):
        # GIAI = company prefix (4-12 digits) + 18-character pass ID, so 22 to 30 characters.
        company_prefix, pass_id = primary_value[:-18], primary_value[-18:]
        if not re.fullmatch(r"[0-9]{4,12}", company_prefix):
            raise BadRequestError("invalid GIAI (4-12 digit company prefix + 18-character pass ID)")
        return ResolvedRef(scheme=Scheme.GIAI, token=pass_id, company_prefix=company_prefix)

    raise BadRequestError(f"unsupported primary identifier '{primary_ai}'")


FORM_JSON_MODELS: dict[str, type[BaseModel]] = {}


def form_json(model: type[BaseModel], **kwargs):
    FORM_JSON_MODELS[model.__name__] = model
    return Form(..., json_schema_extra={"x-form-json": model.__name__}, **kwargs)


def parse_form_model[T: BaseModel](model: type[T], value: str | UploadFile, field: str) -> T:
    if isinstance(value, UploadFile):
        value = value.file.read().decode()
    try:
        return model.model_validate(value)
    except ValidationError as e:
        raise RequestValidationError(
            [
                {**error, "loc": ("body", field, *error["loc"])}
                for error in e.errors(include_url=False, include_input=False)
            ]
        ) from e
