import json

import pytest

from syncora_ai.tenants import TenantError, TenantRegistry

GOOD = "x" * 40


def test_single_tenant_from_env():
    reg = TenantRegistry.load({"ASSISTANT_SHARED_SECRET": GOOD, "HMIS_API_BASE_URL": "http://api:5000/"})
    t = reg.resolve(None)
    assert t.id == "default" and t.hmis_base_url == "http://api:5000" and reg.single


def test_short_secret_or_bad_url_rejected():
    with pytest.raises(TenantError):
        TenantRegistry.load({"ASSISTANT_SHARED_SECRET": "short", "HMIS_API_BASE_URL": "http://api"})
    with pytest.raises(TenantError):
        TenantRegistry.load({"ASSISTANT_SHARED_SECRET": GOOD, "HMIS_API_BASE_URL": "api"})


def test_tenants_file_with_secret_from_env(tmp_path):
    f = tmp_path / "tenants.json"
    f.write_text(json.dumps({"tenants": [
        {"id": "shifa-isb", "sharedSecretEnv": "SHIFA_SECRET", "hmisApiBaseUrl": "https://a.test"},
        {"id": "city", "sharedSecret": GOOD, "hmisApiBaseUrl": "https://b.test", "enabled": False},
    ]}))
    reg = TenantRegistry.load({"TENANTS_FILE": str(f), "SHIFA_SECRET": GOOD})
    assert reg.resolve("SHIFA-ISB").documents_collection == "shifa_isb_hospital_documents"
    with pytest.raises(TenantError):
        reg.resolve("city")  # disabled
    with pytest.raises(TenantError):
        reg.resolve(None)  # several tenants -> header required


def test_duplicate_or_invalid_ids_rejected():
    with pytest.raises(TenantError):
        TenantRegistry.load({"TENANTS_FILE": "/nonexistent.json"})
    from syncora_ai.tenants import Tenant

    t = Tenant("a1", "a", GOOD, "http://x", "c")
    with pytest.raises(TenantError):
        TenantRegistry([t, t])
