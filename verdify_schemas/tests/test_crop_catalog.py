"""The crop catalog models: ID pattern, required fields and ranges (no database)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from verdify_schemas import (
    CropCatalogCreate,
    CropCatalogEntry,
    CropProfileHour,
)


class TestCropCatalog:
    def test_valid(self):
        c = CropCatalogCreate(
            slug="tomatoes",
            common_name="Tomatoes",
            scientific_name="Solanum lycopersicum",
            category="fruit",
            season="warm",
            cycle_days_min=70,
            cycle_days_max=90,
            default_target_vpd_low=0.8,
            default_target_vpd_high=1.2,
            default_target_dli=25.0,
        )
        assert c.slug == "tomatoes"

    def test_rejects_invalid_category(self):
        with pytest.raises(ValidationError):
            CropCatalogCreate(
                slug="tomatoes",
                common_name="Tomatoes",
                category="alien_fruit",  # type: ignore[arg-type]
                season="warm",
            )

    def test_row_with_id(self):
        e = CropCatalogEntry(
            id=1,
            slug="tomatoes",
            common_name="Tomatoes",
            category="fruit",
            season="warm",
        )
        assert e.id == 1

    def test_vpd_range(self):
        with pytest.raises(ValidationError):
            CropCatalogCreate(
                slug="tomatoes",
                common_name="Tomatoes",
                category="fruit",
                season="warm",
                default_target_vpd_high=25.0,  # > 20 ceiling
            )


class TestCropProfileHour:
    def test_valid(self):
        p = CropProfileHour(
            greenhouse_id="vallery",
            crop_catalog_id=1,
            crop_type="tomatoes",
            growth_stage="vegetative",
            hour_of_day=12,
            season="warm",
            temp_ideal_min=70.0,
            temp_ideal_max=85.0,
            temp_stress_low=60.0,
            temp_stress_high=95.0,
            vpd_ideal_min=0.8,
            vpd_ideal_max=1.2,
            vpd_stress_low=0.4,
            vpd_stress_high=1.8,
        )
        assert p.hour_of_day == 12

    def test_hour_of_day_range(self):
        with pytest.raises(ValidationError):
            CropProfileHour(
                greenhouse_id="vallery",
                crop_type="tomatoes",
                hour_of_day=24,
                temp_ideal_min=70.0,
                temp_ideal_max=85.0,
                temp_stress_low=60.0,
                temp_stress_high=95.0,
                vpd_ideal_min=0.8,
                vpd_ideal_max=1.2,
                vpd_stress_low=0.4,
                vpd_stress_high=1.8,
            )

    def test_catalog_id_nullable_during_backfill(self):
        # Phase 3 imports rows before backfill fills crop_catalog_id — nullable
        p = CropProfileHour(
            greenhouse_id="vallery",
            crop_type="orphan_crop",
            hour_of_day=0,
            temp_ideal_min=60.0,
            temp_ideal_max=80.0,
            temp_stress_low=50.0,
            temp_stress_high=90.0,
            vpd_ideal_min=0.5,
            vpd_ideal_max=1.5,
            vpd_stress_low=0.2,
            vpd_stress_high=2.0,
        )
        assert p.crop_catalog_id is None
