"""Unit tests for the scorer module (file-based scoring)."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from src.enricher.scorer import score_file, score_rows


class TestScoreFile:
    def test_score_file_creates_output(self, tmp_path, sample_rows):
        # Add required fields
        for row in sample_rows:
            row["rainfall_mm"] = 5.0
            row["city"] = "Bogotá"

        input_path = tmp_path / "input.jsonl"
        output_path = tmp_path / "output.jsonl"
        with open(input_path, "w") as f:
            for row in sample_rows:
                f.write(json.dumps(row) + "\n")

        n = score_file(str(input_path), str(output_path))

        assert n == len(sample_rows)
        assert output_path.exists()

        with open(output_path) as f:
            lines = [json.loads(l) for l in f if l.strip()]
        assert len(lines) == len(sample_rows)
        assert all("competitiveness_score" in r for r in lines)
        assert all("opportunity_flag" in r for r in lines)

    def test_score_file_skips_empty_lines(self, tmp_path, sample_rows):
        input_path = tmp_path / "input_blanks.jsonl"
        output_path = tmp_path / "output_blanks.jsonl"
        with open(input_path, "w") as f:
            for row in sample_rows:
                f.write(json.dumps(row) + "\n")
                f.write("\n")  # blank lines

        n = score_file(str(input_path), str(output_path))
        assert n == len(sample_rows)

    def test_opportunity_flag_true_when_conditions_met(self):
        # Need enough items so cheapest gets competitiveness_score >= 70
        # With 4 items, cheapest has percentile_rank=1/4=0.25, comp=(1-0.25)*100=75
        rows = [
            {"external_id": f"x{i}", "source": "ml", "title": f"t{i}",
             "price": float(1000000 * (i + 1)), "rainfall_mm": 3.0, "city": "Bogotá"}
            for i in range(4)
        ]
        scored = score_rows(rows)
        cheapest = min(scored, key=lambda r: r["price"])
        assert cheapest["competitiveness_score"] >= 70
        assert cheapest["opportunity_flag"] is True

    def test_opportunity_flag_false_when_high_rain(self):
        rows = [
            {
                "external_id": "a", "source": "ml", "title": "t",
                "price": 1000.0, "rainfall_mm": 50.0, "city": "Bogotá",
            }
        ]
        scored = score_rows(rows)
        assert scored[0]["opportunity_flag"] is False

    def test_opportunity_flag_false_when_no_city(self):
        rows = [
            {
                "external_id": "a", "source": "ml", "title": "t",
                "price": 1000.0, "rainfall_mm": 2.0, "city": None,
            }
        ]
        scored = score_rows(rows)
        assert scored[0]["opportunity_flag"] is False

    def test_scorer_main_creates_default_output(self, tmp_path, sample_rows, monkeypatch):
        input_path = tmp_path / "enriched.jsonl"
        with open(input_path, "w") as f:
            for row in sample_rows:
                f.write(json.dumps(row) + "\n")

        import sys
        monkeypatch.setattr(sys, "argv", ["scorer", "--input", str(input_path)])

        with patch("src.enricher.scorer.score_file") as mock_sf:
            mock_sf.return_value = len(sample_rows)
            from src.enricher.scorer import main
            main()
            mock_sf.assert_called_once()
