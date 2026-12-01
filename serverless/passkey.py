"""Passkey (WebAuthn) enrollment + approval. Uses the real webauthn library."""
from __future__ import annotations

import base64
import json

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

RP_ID = "localhost"
RP_NAME = "Safe Cell MDP (demo)"
ORIGIN = "http://localhost:8090"

_credentials: dict[str, dict] = {}   # user -> {credential_id, public_key, sign_count}
_challenges: dict[str, bytes] = {}


def enroll_begin(user: str) -> dict:
    opts = generate_registration_options(
        rp_id=RP_ID, rp_name=RP_NAME, user_id=user.encode(), user_name=user,
        user_display_name=user,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )
    _challenges[user] = opts.challenge
    return json.loads(options_to_json(opts))


def enroll_complete(user: str, response: dict) -> dict:
    vo = verify_registration_response(
        credential=response, expected_challenge=_challenges.pop(user, b""),
        expected_origin=ORIGIN, expected_rp_id=RP_ID,
    )
    _credentials[user] = {
        "credential_id": base64.urlsafe_b64encode(vo.credential_id).rstrip(b"=").decode(),
        "public_key": vo.credential_public_key,
        "sign_count": vo.sign_count,
    }
    return {"enrolled": True, "user": user}


def auth_begin(user: str) -> dict:
    cred = _credentials.get(user)
    allow = [PublicKeyCredentialDescriptor(id=base64.urlsafe_b64decode(cred["credential_id"] + "=="))] if cred else []
    opts = generate_authentication_options(rp_id=RP_ID, allow_credentials=allow,
                                          user_verification=UserVerificationRequirement.PREFERRED)
    _challenges[user] = opts.challenge
    return json.loads(options_to_json(opts))


def auth_complete(user: str, response: dict) -> dict:
    cred = _credentials.get(user)
    if not cred:
        raise ValueError("no credential enrolled for user")
    vo = verify_authentication_response(
        credential=response, expected_challenge=_challenges.pop(user, b""),
        expected_origin=ORIGIN, expected_rp_id=RP_ID,
        credential_public_key=cred["public_key"],
        credential_current_sign_count=cred["sign_count"],
    )
    cred["sign_count"] = vo.new_sign_count
    return {"authenticated": True, "user": user}

def is_enrolled(user: str) -> bool:
    return user in _credentials
