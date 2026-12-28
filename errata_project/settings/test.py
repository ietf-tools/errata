# Copyright The IETF Trust 2025-2026, All Rights Reserved
from .base import *  # noqa
from .base import STORAGES, STORAGE_BUCKETS
import botocore.config
import os

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "errata",
        "USER": "django",
        "PASSWORD": "dev-not-a-secret",
        "HOST": "db",
    }
}

ALLOWED_HOSTS = ["*"]

# OIDC configuration (see also base.py)
OIDC_RP_CLIENT_ID = os.environ["ERRATA_OIDC_RP_CLIENT_ID"]
OIDC_RP_CLIENT_SECRET = os.environ["ERRATA_OIDC_RP_CLIENT_SECRET"]
OIDC_OP_ISSUER_ID = "http://localhost:8000/api/openid"
OIDC_OP_JWKS_ENDPOINT = "http://host.docker.internal:8000/api/openid/jwks/"
OIDC_OP_AUTHORIZATION_ENDPOINT = (
    "http://localhost:8000/api/openid/authorize/"  # URL for user agent
)
OIDC_OP_TOKEN_ENDPOINT = "http://host.docker.internal:8000/api/openid/token/"
OIDC_OP_USER_ENDPOINT = "http://host.docker.internal:8000/api/openid/userinfo/"
OIDC_OP_END_SESSION_ENDPOINT = "http://localhost:8000/api/openid/end-session/"

# NOTE WELL: Testing in development mode. If any runtime guards are added for
# production mode, this needs to be re-evaluated.
DEPLOYMENT_MODE = "development"

BASE_URL = "http://localhost:8808"

# email
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"

# datatracker
DATATRACKER_BASE = "http://localhost:8000"
DATATRACKER_RPC_API_BASE = "http://host.docker.internal:8000"
DATATRACKER_RPC_API_TOKEN = "redtoken"  # not a real secret

APP_API_TOKENS = {
    "errata.views.api_rfc_metadata_update": ["not a real secret"],
}

for _bucket in STORAGE_BUCKETS:
    STORAGES[f"{_bucket}_bucket"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": _bucket,
            "endpoint_url": "http://blobstore:9000",
            "access_key": "errata-dev",
            "secret_key": "errata-dev-not-a-secret",
            "security_token": None,
            # match prod client config (R2-compatible checksum behavior)
            "client_config": botocore.config.Config(
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                signature_version="s3v4",
                s3={"addressing_style": "path"},
            ),
            "verify": False,
        },
    }

# Tests never call Jev, whatever the environment has.
JEV_API_KEY = ""

# Suppress log output during tests. assertLogs / assertNoLogs install their own
# handlers on demand and are unaffected by this configuration.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "null": {"class": "logging.NullHandler"},
    },
    "root": {
        "handlers": ["null"],
    },
}
