"""The vendors on offer and the user's credentials for them.

The credential store can wait for the user to unlock it, and a test for the vendor, so every
route is a plain function, which FastAPI runs in a thread. No response holds a secret, and no
error repeats anything from a request, where a secret may be where a field's name should be.
"""

from collections.abc import Iterable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr, ValidationError, ValidatorFunctionWrapHandler
from pydantic.functional_validators import WrapValidator

from scribe.core.providers import ConnectionResult, UnknownVendor, VendorStatus
from scribe.core.registry import CredentialField, ProviderKind, VendorDeclaration
from scribe.server.errors import ERROR_RESPONSES, ApiError, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]


class FieldInfo(BaseModel):
    id: str
    label: str
    secret: bool
    required: bool


class VendorInfo(BaseModel):
    id: str
    name: str
    capabilities: list[str]
    auth: Literal["fields", "sign_in"]
    """How the vendor is set up. `fields`: one set of credentials, the `fields`, saved with
    `PUT /providers/{id}/credentials`. `sign_in`: accounts sign in through the system browser
    (`POST /calendar/sign-ins`) with the app registration values in `registration`; `fields` is
    then empty, the credential routes answer `unknown-vendor`, and `configured` says whether an
    account is connected."""
    fields: list[FieldInfo]
    registration: list[FieldInfo]
    """For `sign_in`: the app registration values the user gives. Empty for `fields`."""
    configured: bool
    values: dict[str, str]
    """The saved values that are not secret."""
    masked: dict[str, str | None]
    """The stored secrets as they may be shown. None for one that cannot be read just now."""
    test: ConnectionResult | None


class KindInfo(BaseModel):
    kind: ProviderKind
    vendors: list[VendorInfo]


class ProviderList(BaseModel):
    kinds: list[KindInfo]


class CredentialStore(BaseModel):
    usable: bool
    problem: str | None
    """Why secrets cannot be stored, safe to show. None when `usable`."""


def _hide_keys(value: object, check: ValidatorFunctionWrapHandler) -> object:
    # Where a value is wrong, the error would name its key.
    try:
        return check(value)
    except ValidationError:
        raise ValueError("must map field ids to text") from None


hide_keys = WrapValidator(_hide_keys)
"""For a mapping of field ids to secret values: an error names no key."""


class Credentials(BaseModel):
    values: Annotated[dict[str, SecretStr], hide_keys]
    """By field id. A blank value is no value."""


def field_infos(fields: Iterable[CredentialField]) -> list[FieldInfo]:
    return [FieldInfo(id=f.id, label=f.label, secret=f.secret, required=f.required) for f in fields]


def _vendor(
    vendor: VendorDeclaration, status: VendorStatus, connected: frozenset[str]
) -> VendorInfo:
    signs_in = vendor.sign_in is not None
    return VendorInfo(
        id=vendor.id,
        name=vendor.name,
        capabilities=list(vendor.capabilities),
        auth="sign_in" if signs_in else "fields",
        fields=field_infos(vendor.fields),
        registration=field_infos(vendor.sign_in.registration) if vendor.sign_in else [],
        configured=vendor.id in connected if signs_in else status.configured,
        values=status.values,
        masked=status.masked,
        test=status.test,
    )


def _connected(services: Services) -> frozenset[str]:
    """The vendors with a connected account (none until the app has an account service)."""
    if services.calendar_accounts is None:
        return frozenset()
    views = services.calendar_accounts.accounts()
    return frozenset(view.vendor_id for view in views if not view.removing)


@router.get("/providers", operation_id="providers")
def list_providers(services: Running) -> ProviderList:
    statuses = services.providers.statuses()
    connected = _connected(services)
    return ProviderList(
        kinds=[
            KindInfo(
                kind=kind,
                vendors=[
                    _vendor(v, statuses[v.id], connected) for v in services.registry.vendors(kind)
                ],
            )
            for kind in ProviderKind
        ]
    )


_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": ApiError}}


@router.put(
    "/providers/{vendor_id}/credentials",
    operation_id="saveCredentials",
    status_code=204,
    response_model=None,
    responses={**_NOT_FOUND, 422: {"model": ApiError}},
)
def save_credentials(
    vendor_id: str, credentials: Credentials, services: Running
) -> JSONResponse | None:
    vendor = services.registry.get(vendor_id)
    if vendor is None or vendor.sign_in is not None:  # accounts sign in: no credentials
        raise UnknownVendor
    if credentials.values.keys() - {field.id for field in vendor.fields}:
        error = ApiError(
            code="unknown-fields", detail="A value was sent that this vendor does not ask for."
        )
        return JSONResponse(error.model_dump(), status_code=422)
    values = {name: value.get_secret_value() for name, value in credentials.values.items()}
    services.providers.save(vendor_id, values)
    return None


@router.delete(
    "/providers/{vendor_id}/credentials",
    operation_id="removeCredentials",
    status_code=204,
    responses=_NOT_FOUND,
)
def remove_credentials(vendor_id: str, services: Running) -> None:
    services.providers.remove(vendor_id)


@router.post("/providers/{vendor_id}/test", operation_id="testConnection", responses=_NOT_FOUND)
def test_connection(vendor_id: str, services: Running) -> ConnectionResult:
    return services.providers.test(vendor_id)


@router.get("/credential-store", operation_id="credentialStore")
def credential_store(services: Running) -> CredentialStore:
    problem = services.vault.problem()
    return CredentialStore(usable=problem is None, problem=problem)
