from linx_shared.plan_catalog import (
    DEFAULT_MODALITY,
    DEFAULT_PLAN,
    FEATURE_ALERTS,
    FEATURE_API,
    FEATURE_RULES,
    MODALITY_INFRA,
    MODALITY_SAAS,
    PLAN_LIMITS,
    enabled_features,
    feature_enabled,
    normalize_modality,
    normalize_plan,
    quota_seed_for_plan,
)


def test_normalize_whitelist_and_fallback():
    assert normalize_modality("INFRA") == MODALITY_INFRA
    assert normalize_modality("invalid") == DEFAULT_MODALITY
    assert normalize_plan("PRO") == "pro"
    assert normalize_plan("enterprise") == DEFAULT_PLAN


def test_quota_seed_skips_zero_limits():
    seed = quota_seed_for_plan("free")
    assert seed
    assert all(limit > 0 for limit in seed.values())
    assert "gateways" not in seed
    assert seed["applications"] == PLAN_LIMITS["free"].applications


def test_infra_disables_only_saas_features():
    assert feature_enabled(MODALITY_SAAS, FEATURE_RULES)
    assert not feature_enabled(MODALITY_INFRA, FEATURE_RULES)
    assert not feature_enabled(MODALITY_INFRA, FEATURE_ALERTS)
    assert feature_enabled(MODALITY_INFRA, FEATURE_API)
    assert FEATURE_RULES not in enabled_features(MODALITY_INFRA)
