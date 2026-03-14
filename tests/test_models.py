"""
Tests for faff_core models and data structures.
"""
import pytest
from pathlib import Path
from datetime import date

from faff_core.models import Plan


class TestPlanFromFile:
    """Test Plan model file operations."""

    def test_plan_from_toml_file(self):
        """Should parse plan from TOML file."""
        import toml
        test_file = Path("tests/testdata/sample_plan.toml")

        # Load TOML and create Plan from dict
        data = toml.load(test_file)
        plan = Plan.from_dict(data)

        assert plan.source == "local"
        assert plan.valid_from == date(2025, 3, 20)
        assert plan.valid_until == date(2025, 4, 1)

    def test_plan_has_trackers(self):
        """Should load trackers from plan file."""
        import toml
        test_file = Path("tests/testdata/sample_plan.toml")

        # Load TOML and create Plan from dict
        data = toml.load(test_file)
        plan = Plan.from_dict(data)

        # The sample plan has 2 trackers - trackers is a Dict property
        assert len(plan.trackers) >= 2
        assert "work:admin" in plan.trackers or "client:projectx" in plan.trackers
