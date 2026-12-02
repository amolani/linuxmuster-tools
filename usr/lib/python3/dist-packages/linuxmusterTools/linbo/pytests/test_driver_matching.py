import pytest

import linuxmusterTools.linbo as linbo_package
from linuxmusterTools.linbo.drivers import (
    LinboDriverManager,
    profile_matches,
    suggest_match,
)


def test_matching_helpers_are_exported_from_linbo_package():
    assert linbo_package.profile_matches is profile_matches
    assert linbo_package.suggest_match is suggest_match


# --- profile_matches() ----------------------------------------------------
# Same rules as the client runtime linbo_driverpostsync.


@pytest.mark.parametrize(
    "match, vendor, product, expected",
    [
        ({"vendor": "LENOVO", "product": "21L4"}, "LENOVO", "21L4S00P00", True),
        ({"vendor": "LENOVO", "product": "21L4S00P00"}, "LENOVO", "21L4S00P00", True),
        ({"vendor": "LENOVO", "product": "21L4"}, "LENOVO", "21L5S00P00", False),
        ({"vendor": "LENOVO", "product": "21L4"}, "Dell Inc.", "21L4S00P00", False),
        ({"vendor": "LENOVO", "product": "21L4"}, "Lenovo", "21L4S00P00", False),
        ({"vendor": "Dell Inc.", "product": "latitude"}, "Dell Inc.", "Latitude 5440", False),
        ({"vendor": "*", "product": "OptiPlex"}, "Dell Inc.", "OptiPlex 7010", True),
        ({"vendor": "*", "product": "OptiPlex"}, "Dell Inc.", "Latitude 5440", False),
        ({"vendor": "Dell Inc.", "product": "*"}, "Dell Inc.", "Latitude 5440", True),
        ({"vendor": "Dell Inc.", "product": "*"}, "HP", "EliteBook", False),
        ({"vendor": "Dell Inc.", "product": "Latitude"}, "Dell Inc.", "", False),
        ({"vendor": "Dell Inc.", "product": "Latitude"}, None, None, False),
    ],
)
def test_profile_matches_follows_runtime_rules(match, vendor, product, expected):
    assert profile_matches(match, vendor, product) is expected


def test_profile_matches_trims_client_values_like_runtime():
    match = {"vendor": "LENOVO", "product": "21L4"}

    assert profile_matches(match, " LENOVO \r\n", "\t21L4S00P00 \n")


def test_profile_matches_accepts_stored_profile_match(tmp_path):
    manager = LinboDriverManager(tmp_path / "drivers")
    profile = manager.create_profile("l14", "LENOVO", "21L4")

    assert profile_matches(profile["matchConf"], "LENOVO", "21L4S00P00")


# --- suggest_match() ------------------------------------------------------


def test_suggest_match_takes_vendor_and_product_as_reported():
    dmi = {"vendor": "Dell Inc. ", "product": " OptiPlex 7010", "version": None}

    assert suggest_match(dmi) == {"vendor": "Dell Inc.", "product": "OptiPlex 7010"}


@pytest.mark.parametrize("vendor", ["LENOVO", "Lenovo"])
def test_suggest_match_shortens_lenovo_machine_type_model(vendor):
    dmi = {"vendor": vendor, "product": "21L4S00P00", "version": "ThinkPad L14 Gen 5"}

    assert suggest_match(dmi) == {"vendor": vendor, "product": "21L4"}


@pytest.mark.parametrize("product", ["82H8", "ThinkPad X1", "21l4s00p00", "21L4S00P0"])
def test_suggest_match_keeps_other_lenovo_products(product):
    assert suggest_match({"vendor": "LENOVO", "product": product})["product"] == product


def test_suggest_match_keeps_ten_character_products_of_other_vendors():
    dmi = {"vendor": "Dell Inc.", "product": "ABCDE12345"}

    assert suggest_match(dmi)["product"] == "ABCDE12345"


@pytest.mark.parametrize(
    "dmi",
    [
        None,
        {},
        {"vendor": "LENOVO", "product": None},
        {"vendor": None, "product": "21L4S00P00"},
        {"vendor": " ", "product": "21L4S00P00"},
    ],
)
def test_suggest_match_requires_vendor_and_product(dmi):
    with pytest.raises(ValueError, match="no DMI vendor and product"):
        suggest_match(dmi)


def test_suggest_match_rejects_values_match_conf_cannot_hold():
    with pytest.raises(ValueError, match="product contains unsupported characters"):
        suggest_match({"vendor": "Dell Inc.", "product": "Model|X"})


@pytest.mark.parametrize(
    "dmi",
    [
        {"vendor": "LENOVO", "product": "21L4S00P00"},
        {"vendor": "Dell Inc.", "product": "Latitude 5440"},
        {"vendor": "HP", "product": "HP EliteBook 840 G8 Notebook PC"},
    ],
)
def test_suggested_match_selects_the_client_it_came_from(dmi):
    assert profile_matches(suggest_match(dmi), dmi["vendor"], dmi["product"])
