"""Unit tests for src/extractor/parsers.py"""
import pytest
from src.extractor.parsers import (
    clean_record,
    is_ad_url,
    normalize_location,
    parse_price,
    stable_external_id,
    validate_record,
)


# ── parse_price ───────────────────────────────────────────────────────────────

class TestParsePrice:
    def test_plain_integer(self):
        assert parse_price("3299900") == 3299900.0

    def test_dot_thousands_separator(self):
        assert parse_price("3.299.900") == 3299900.0

    def test_comma_thousands_separator(self):
        assert parse_price("3,299,900") == 3299900.0

    def test_currency_symbol(self):
        assert parse_price("$ 3.299.900") == 3299900.0

    def test_none_input(self):
        assert parse_price(None) is None

    def test_empty_string(self):
        assert parse_price("") is None

    def test_non_numeric(self):
        assert parse_price("precio no disponible") is None

    def test_single_value(self):
        assert parse_price("500000") == 500000.0

    def test_with_spaces(self):
        assert parse_price("  2.500.000  ") == 2500000.0


# ── normalize_location ────────────────────────────────────────────────────────

class TestNormalizeLocation:
    def test_slash_separator(self):
        result = normalize_location("Chapinero/Bogotá")
        assert "Chapinero" in result
        assert "Bogotá" in result
        assert "Colombia" in result

    def test_plain_city(self):
        result = normalize_location("Medellín")
        assert "Medellín" in result
        assert "Colombia" in result

    def test_already_has_colombia(self):
        result = normalize_location("Bogotá, Colombia")
        # Should not duplicate Colombia
        assert result.count("Colombia") == 1

    def test_empty_string(self):
        assert normalize_location("") == ""

    def test_none(self):
        assert normalize_location(None) == ""

    def test_whitespace_only(self):
        assert normalize_location("   ") == ""


# ── is_ad_url ─────────────────────────────────────────────────────────────────

class TestIsAdUrl:
    def test_regular_url_not_ad(self):
        assert not is_ad_url("https://articulo.mercadolibre.com.co/MCO-12345")

    def test_ad_url_click1(self):
        assert is_ad_url("https://click1.mercadolibre.com.co/track?...")

    def test_ad_url_mclics(self):
        assert is_ad_url("https://mclics/clicks/external/redirect")

    def test_none_is_not_ad(self):
        assert not is_ad_url(None)

    def test_empty_is_not_ad(self):
        assert not is_ad_url("")


# ── stable_external_id ────────────────────────────────────────────────────────

class TestStableExternalId:
    def test_url_based_id(self):
        eid = stable_external_id(
            "mercadolibre",
            "https://articulo.mercadolibre.com.co/MCO-12345-title",
            "Title",
            1000.0,
            "Bogotá",
        )
        assert eid.startswith("mercadolibre:")
        # URL is lowercased when building the ID
        assert "mco-12345" in eid.lower()

    def test_hash_fallback_when_no_url(self):
        eid = stable_external_id("mercadolibre", None, "My Title", 999.0, "Cali")
        assert eid.startswith("mercadolibre:hash:")

    def test_deterministic_for_same_inputs(self):
        kwargs = dict(
            source="mercadolibre", url=None,
            title="Bike X", price=1000.0, location_raw="Bogotá"
        )
        assert stable_external_id(**kwargs) == stable_external_id(**kwargs)

    def test_different_titles_give_different_ids(self):
        id1 = stable_external_id("mercadolibre", None, "Bike A", 1000.0, "Bogotá")
        id2 = stable_external_id("mercadolibre", None, "Bike B", 1000.0, "Bogotá")
        assert id1 != id2


# ── validate_record ───────────────────────────────────────────────────────────

class TestValidateRecord:
    def test_valid_record_no_errors(self, sample_scraped_row):
        errors = validate_record(sample_scraped_row)
        assert errors == []

    def test_missing_title(self, sample_scraped_row):
        sample_scraped_row["title"] = None
        errors = validate_record(sample_scraped_row)
        assert any("title" in e for e in errors)

    def test_missing_external_id(self, sample_scraped_row):
        sample_scraped_row["external_id"] = ""
        errors = validate_record(sample_scraped_row)
        assert any("external_id" in e for e in errors)

    def test_negative_price_is_invalid(self, sample_scraped_row):
        sample_scraped_row["price"] = -500.0
        errors = validate_record(sample_scraped_row)
        assert any("price" in e for e in errors)

    def test_none_price_is_valid(self, sample_scraped_row):
        sample_scraped_row["price"] = None
        errors = validate_record(sample_scraped_row)
        assert errors == []


# ── clean_record ──────────────────────────────────────────────────────────────

class TestCleanRecord:
    def test_strips_whitespace_from_title(self):
        record = {"title": "  Bicicleta  ", "source": "mercadolibre", "price": None}
        clean_record(record)
        assert record["title"] == "Bicicleta"

    def test_parses_string_price(self):
        record = {"title": "Bike", "source": "mercadolibre", "price": "2.500.000"}
        clean_record(record)
        assert record["price"] == 2500000.0

    def test_keeps_numeric_price_unchanged(self):
        record = {"title": "Bike", "source": "mercadolibre", "price": 1500000.0}
        clean_record(record)
        assert record["price"] == 1500000.0
